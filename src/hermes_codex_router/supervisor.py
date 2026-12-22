from __future__ import annotations

import fcntl
import os
import subprocess
import threading
import time
from pathlib import Path
from typing import BinaryIO, Literal

from .codex_appserver import (
    CodexAppServerClient,
    MessageTransport,
    StdioJsonLineTransport,
    UnixWebSocketTransport,
)
from .codex_permissions import validate_permission_profile_id
from .diagnostic_log import survived
from .worker_activity_barrier import WorkerActivityBarrier


class AppServerError(RuntimeError):
    pass


class AppServerRetiringError(AppServerError):
    """This supervisor has permanently closed client admission."""


def _process_start_marker() -> str:
    """Return the Linux process start tick without exposing environment data."""
    try:
        fields = Path("/proc/self/stat").read_text(encoding="utf-8").rsplit(")", 1)[1].split()
        return fields[19]
    except (OSError, IndexError):
        return "unknown"


class CodexAppServerSupervisor:
    def __init__(
        self,
        socket_path: Path,
        *,
        manage_process: bool = True,
        stdio_executable: Path | None = None,
        model_provider: str | None = None,
        permission_profile: str | None = None,
    ) -> None:
        expanded_socket = socket_path.expanduser()
        # A companion may replace its logical symlink when the daemon restarts.
        # Resolve managed ownership targets, but keep the unmanaged link live.
        self.socket_path = (
            expanded_socket.resolve() if manage_process else expanded_socket.absolute()
        )
        self.manage_process = manage_process
        self.stdio_executable = (
            stdio_executable.expanduser().resolve(strict=True) if stdio_executable else None
        )
        self.model_provider = model_provider
        self.permission_profile = validate_permission_profile_id(permission_profile)
        self.process: subprocess.Popen[bytes] | None = None
        self.transport_mode: str | None = None
        self._ownership_file: BinaryIO | None = None
        self._next_idle_socket_probe = 0.0
        # Persistent transport threads must not prevent worker operation drain.
        self._socket_activity = WorkerActivityBarrier()
        self._socket_ineligible = threading.Event()
        if manage_process:
            self._socket_ineligible.set()

    @property
    def socket_threads_drained(self) -> bool | None:
        """Observe only this owner's tracked socket transport threads, without I/O."""
        drained = self._socket_activity.drained
        if self._socket_ineligible.is_set():
            return None
        return drained

    def retire_socket_admission(self) -> None:
        """Owner-only fence; neither closes clients nor stops their peer."""
        self._socket_activity.request_drain()

    def wait_for_socket_threads(self) -> None:
        """Retain the owner until all tracked factories and socket loops exit.

        A prior stdio fallback still makes the public socket-only observation
        ineligible, but cannot excuse abandoning subsequently created sockets.
        The caller must first finish operations and request client closure.
        """
        self.retire_socket_admission()
        while not self._socket_activity.drained:
            time.sleep(0.05)

    def _require_client_admission(self) -> None:
        if self._socket_activity.draining:
            raise AppServerRetiringError("Codex client admission is retired")

    def _socket_transport(
        self, *, timeout: float | None = None, socket_path: Path | None = None
    ) -> UnixWebSocketTransport:
        # One mandatory owner/factory for ordinary, control and idle-probe paths.
        # Trusted instrumentation may select one primary bridge without changing
        # this supervisor's upstream address used by control and recovery.
        self._require_client_admission()
        with self._socket_activity.operation() as admitted:
            if not admitted:
                raise AppServerRetiringError("Codex client admission is retired")
            path = self.socket_path if socket_path is None else socket_path
            if timeout is None:
                return UnixWebSocketTransport(path, thread_factory=self._socket_activity.thread)
            return UnixWebSocketTransport(
                path, timeout=timeout, thread_factory=self._socket_activity.thread
            )

    def _acquire_socket_ownership(self) -> None:
        if self._ownership_file is not None:
            return
        self.socket_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.socket_path.parent.chmod(0o700)
        lock_path = self.socket_path.with_name(f"{self.socket_path.name}.lock")
        flags = os.O_RDWR | os.O_CREAT | os.O_CLOEXEC
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        try:
            descriptor = os.open(lock_path, flags, 0o600)
        except OSError as exc:
            raise AppServerError("cannot open managed Codex socket ownership lock") from exc
        ownership_file = os.fdopen(descriptor, "a+b")
        try:
            os.fchmod(ownership_file.fileno(), 0o600)
            fcntl.flock(ownership_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            ownership_file.seek(0)
            ownership_file.truncate()
            ownership_file.write(
                f"pid={os.getpid()}\nstart={_process_start_marker()}\n".encode("ascii")
            )
            ownership_file.flush()
            os.fsync(ownership_file.fileno())
        except (BlockingIOError, OSError) as exc:
            ownership_file.close()
            raise AppServerError("managed Codex socket ownership lock is already held") from exc
        self._ownership_file = ownership_file

    def _release_socket_ownership(self) -> None:
        ownership_file = self._ownership_file
        self._ownership_file = None
        if ownership_file is None:
            return
        try:
            fcntl.flock(ownership_file.fileno(), fcntl.LOCK_UN)
        finally:
            ownership_file.close()

    def start(self, *, timeout: float = 15.0) -> None:
        self._require_client_admission()
        with self._socket_activity.operation() as admitted:
            if not admitted:
                raise AppServerRetiringError("Codex client admission is retired")
            self._start_admitted(timeout=timeout)

    def _start_admitted(self, *, timeout: float) -> None:
        if not self.manage_process and self._shared_socket_present():
            self.transport_mode = "socket"
            return
        if self.stdio_executable is not None:
            self._socket_ineligible.set()
            self.transport_mode = "stdio-fallback"
            return
        if not self.manage_process:
            if not self._shared_socket_present():
                raise AppServerError("shared Codex app-server socket is unavailable")
            self.transport_mode = "socket"
            return
        self._acquire_socket_ownership()
        if os.path.lexists(self.socket_path):
            self._release_socket_ownership()
            raise AppServerError(
                "managed Codex socket path already exists; verify its owner before removal"
            )
        try:
            self.process = subprocess.Popen(
                ("codex", "app-server", "--listen", f"unix://{self.socket_path}"),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except Exception:
            self._release_socket_ownership()
            raise
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                self.stop()
                raise AppServerError("Codex app-server exited during startup")
            if self.socket_path.exists():
                os.chmod(self.socket_path, 0o600)
                self.transport_mode = "managed-socket"
                return
            time.sleep(0.05)
        self.stop()
        raise AppServerError("Codex app-server socket did not appear")

    def _initialized_client(
        self,
        transport: MessageTransport,
        *,
        transport_mode: Literal["socket", "stdio-fallback"],
        approval_policy: str = "on-request",
        deadline: float | None = None,
        retire_completed_connection: bool = False,
    ) -> CodexAppServerClient:
        client: CodexAppServerClient | None = None
        try:
            client = CodexAppServerClient(
                transport,
                approval_policy="never" if self.permission_profile == "full" else approval_policy,
                model_provider=self.model_provider,
                permission_profile=self.permission_profile,
                retire_completed_connection=retire_completed_connection,
                transport_mode=transport_mode,
            )
            if deadline is None:
                client.initialize()
            else:
                client.initialize(deadline=deadline)
            return client
        except Exception:
            try:
                if client is not None:
                    client.close()
                else:
                    transport.close()
            except Exception as error:
                survived("supervisor.client_close", error)
            raise

    def client(
        self, *, allow_fallback: bool = True, deadline: float | None = None
    ) -> CodexAppServerClient:
        self._require_client_admission()
        with self._socket_activity.operation() as admitted:
            if not admitted:
                raise AppServerRetiringError("Codex client admission is retired")
            return self._client_admitted(allow_fallback=allow_fallback, deadline=deadline)

    def _stdio_client(self, *, deadline: float | None) -> CodexAppServerClient:
        self._require_client_admission()
        self._socket_ineligible.set()
        assert self.stdio_executable is not None
        if "HUB_CODEX_LAUNCH_CONFIG" in os.environ:
            from .codex_switch_guard import binding

            inputs = binding()
            if inputs is None:
                raise AppServerError("unbound Codex fallback")
            from .cli_store import read

            if read(inputs[1])["socket_path"] != str(self.socket_path):
                raise AppServerError("wrong Codex fallback installation")
            transport = StdioJsonLineTransport.start(str(self.stdio_executable), managed=True)
        else:
            transport = StdioJsonLineTransport.start(str(self.stdio_executable))
        return self._initialized_client(
            transport,
            transport_mode="stdio-fallback",
            approval_policy="never",
            deadline=deadline,
        )

    def _client_admitted(
        self, *, allow_fallback: bool, deadline: float | None
    ) -> CodexAppServerClient:
        if self.transport_mode is None:
            if not allow_fallback:
                if self.manage_process or not self._shared_socket_present():
                    raise AppServerError("shared Codex control transport is unavailable")
                self.transport_mode = "socket"
            else:
                self.start()
        if self.transport_mode == "stdio-fallback":
            if not allow_fallback:
                raise AppServerError("shared Codex control transport is unavailable")
            return self._stdio_client(deadline=deadline)
        if self.transport_mode == "managed-socket" and (
            self.process is None or self.process.poll() is not None
        ):
            raise AppServerError("Codex app-server is not started")
        if self.transport_mode == "socket" and not self._shared_socket_present():
            raise AppServerError("shared Codex app-server socket is unavailable")
        try:
            transport = self._socket_transport(
                timeout=None if deadline is None else max(0.001, deadline - time.monotonic())
            )
            return self._initialized_client(
                transport,
                transport_mode="socket",
                deadline=deadline,
                retire_completed_connection=True,
            )
        except AppServerRetiringError:
            raise
        except Exception:
            if (
                not allow_fallback
                or self.stdio_executable is None
                or self.transport_mode == "managed-socket"
                or self._socket_activity.draining
            ):
                raise
            self._socket_ineligible.set()
            self.transport_mode = "stdio-fallback"
            return self._stdio_client(deadline=deadline)

    def _shared_socket_present(self) -> bool:
        try:
            return self.socket_path.is_socket()
        except OSError:
            return False

    def human_approvals_available(self) -> bool:
        """Whether the next turn can reach the shared human approval companion.

        A worker namespace built before the daemon directory existed never sees
        the socket, so report loss before any turn has fallen back to ``never``.
        """
        if self.manage_process:
            return True
        return self.transport_mode != "stdio-fallback" and self._shared_socket_present()

    def restore_socket_at_idle(self) -> bool:
        """Reconsider a headless fallback only between productive turns.

        The caller owns the idle boundary. In particular, a background control
        client must not change the mode used by an active turn's stop handler.
        A socket inode alone is not readiness: initialize before switching.
        """
        self._require_client_admission()
        with self._socket_activity.operation() as admitted:
            if not admitted:
                raise AppServerRetiringError("Codex client admission is retired")
            return self._restore_socket_admitted()

    def _restore_socket_admitted(self) -> bool:
        if self.manage_process or self.transport_mode != "stdio-fallback":
            return False
        if not self._shared_socket_present():
            return False
        now = time.monotonic()
        if now < self._next_idle_socket_probe:
            return False
        self._next_idle_socket_probe = now + 5.0
        try:
            probe = self._initialized_client(
                self._socket_transport(timeout=2.0),
                transport_mode="socket",
                deadline=time.monotonic() + 2.0,
            )
            probe.close()
        except Exception as error:
            survived("supervisor.idle_probe", error)
            return False
        self.transport_mode = "socket"
        return True

    def stop(self) -> None:
        if self.transport_mode == "stdio-fallback":
            return
        if not self.manage_process:
            return
        if self.process is not None and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=5)
        self.process = None
        self.transport_mode = None
        if self._ownership_file is not None and os.path.lexists(self.socket_path):
            self.socket_path.unlink()
        self._release_socket_ownership()
