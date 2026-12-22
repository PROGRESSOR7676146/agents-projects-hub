"""Bounded Antigravity print stream. Only public response deltas can be commentary."""

from __future__ import annotations

import json
import os
import selectors
import signal
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path

from .claude_host_profile import ClaudeHostScopes

MAX_FRAME = 4 * 1024 * 1024
MAX_TEXT = 200_000
Progress = Callable[[str, int, str], None]


class StreamError(RuntimeError):
    pass


class VisibleStream:
    def __init__(self, expected: str | None, progress: Progress | None):
        self.expected = expected
        self.progress = progress
        self.session: str | None = None
        self.result: dict[str, str] | None = None
        self.index = -1
        self.text = ""
        self.done = False
        self.total = 0
        self.first_tool = True

    def accept(self, line: bytes) -> None:
        event = json.loads(line.decode("utf-8"))
        if not isinstance(event, dict) or self.result is not None:
            raise StreamError("invalid event sequence")
        kind = event.get("event")
        if kind == "init":
            session = event.get("conversation_id")
            if (
                self.session
                or not isinstance(session, str)
                or not session.strip()
                or len(session) > 256
                or (self.expected is not None and self.expected != session)
            ):
                raise StreamError("unexpected conversation")
            self.session = session
        elif kind == "step_update":
            self.step(event.get(kind))
        elif kind == "result":
            result = event.get(kind)
            if (
                not self.session
                or not isinstance(result, dict)
                or result.get("conversation_id") != self.session
            ):
                raise StreamError("unbound result")
            response = result.get("response")
            if (
                result.get("status") != "SUCCESS"
                or not isinstance(response, str)
                or not response.strip()
                or len(response) > MAX_TEXT
            ):
                raise StreamError("missing successful result")
            # The CLI concatenates earlier commentary into result.response.
            # Keep only the final completed response, checked against that receipt.
            final = self.text.strip()
            if self.index >= 0 and (
                not self.done or not final or not response.rstrip().endswith(final)
            ):
                raise StreamError("incomplete final response")
            self.result = {"conversation_id": self.session, "response": final or response}

    def step(self, item: object) -> None:
        if (
            not self.session
            or not isinstance(item, dict)
            or item.get("conversation_id") != self.session
        ):
            raise StreamError("unbound update")
        index = item.get("step_index")
        if type(index) is not int or index < 0:
            raise StreamError("invalid step index")
        kind = item.get("step_type")
        if kind == "tool" and index > self.index and (self.first_tool or self.done):
            if self.progress:
                if self.done and self.text.strip():
                    self.progress(self.session, self.index, self.text.strip())
                elif self.first_tool:
                    self.progress(
                        self.session, index, "Hub · Antigravity начал работу с инструментами."
                    )
            self.first_tool = False
            self.text = ""
            self.done = False
        if kind != "agent_response":
            return
        if index < self.index or (index == self.index and self.done):
            raise StreamError("repeated agent step")
        if index != self.index:
            self.index = index
            self.text = ""
        delta = item.get("text_delta", "")
        if not isinstance(delta, str) or item.get("state") not in ("ACTIVE", "DONE"):
            raise StreamError("invalid response delta")
        self.total += len(delta)
        if self.total > MAX_TEXT:
            raise StreamError("response exceeds limit")
        self.text += delta
        self.done = item["state"] == "DONE"


def drain(
    process: subprocess.Popen[bytes],
    stream: VisibleStream,
    deadline: float,
    stopped: threading.Event,
) -> tuple[int, str]:
    assert process.stdout and process.stderr
    data = bytearray()
    errors = bytearray()
    with selectors.DefaultSelector() as selector:
        selector.register(process.stdout, selectors.EVENT_READ)
        selector.register(process.stderr, selectors.EVENT_READ)
        while selector.get_map():
            if stopped.is_set() or time.monotonic() >= deadline:
                raise StreamError("interrupted or timed out")
            for key, _ in selector.select(0.2):
                part = os.read(key.fd, 65536)
                if not part:
                    selector.unregister(key.fd)
                elif key.fileobj is process.stderr:
                    errors.extend(part)
                    del errors[:-65536]
                else:
                    data.extend(part)
                    while (end := data.find(b"\n")) >= 0:
                        if end > MAX_FRAME:
                            raise StreamError("oversized event")
                        line = bytes(data[:end])
                        del data[: end + 1]
                        if line.strip():
                            stream.accept(line)
                    if len(data) > MAX_FRAME:
                        raise StreamError("oversized event")
    if data.strip():
        stream.accept(bytes(data))
    while process.poll() is None:
        if stopped.wait(0.05) or time.monotonic() >= deadline:
            raise StreamError("interrupted or timed out")
    return process.returncode, errors.decode(errors="replace")


class AntigravityProcess:
    """A worker owns one CLI with an embedded server and a separate scope per turn."""

    def __init__(self, scopes: ClaudeHostScopes, stopped: threading.Event):
        self.scopes = scopes
        self.stopped = stopped
        self.lock = threading.Lock()
        self.process: subprocess.Popen[bytes] | None = None
        self.reaped = False

    def interrupt(self) -> bool:
        # Only the draining thread signals and reaps, so the PID cannot be recycled
        # between a stop observation and killpg. The drain polls every 200 ms.
        self.stopped.set()
        with self.lock:
            return self.process is not None

    def confirmed(self) -> bool:
        return self.reaped and self.scopes.last_unit is not None and self.scopes.confirm_ended()

    def run(
        self,
        argv: tuple[str, ...],
        cwd: Path,
        env: dict[str, str],
        timeout: float,
        expected: str | None,
        progress: Progress | None,
        log: Path | None,
    ) -> tuple[subprocess.CompletedProcess[str], str]:
        self.reaped = False
        stream = VisibleStream(expected, progress)
        with tempfile.TemporaryDirectory(prefix="hub-agy-") as tmp:
            path = log or Path(tmp) / "cli.log"
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
            os.fchmod(fd, 0o600)
            os.close(fd)
            error = ""
            code = 1
            with self.scopes.turn(env) as wrap:
                command = wrap((*argv, "--log-file", str(path)))
                with self.lock:
                    if self.stopped.is_set():
                        raise StreamError("stopped before launch")
                    p = subprocess.Popen(
                        command,
                        cwd=cwd,
                        env=env,
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        start_new_session=True,
                    )
                    self.process = p
                try:
                    code, error = drain(p, stream, time.monotonic() + timeout + 5, self.stopped)
                except (ValueError, RecursionError, subprocess.TimeoutExpired, StreamError):
                    code = 1
                finally:
                    with self.lock:
                        self.process = None
                        if p.returncode is None:
                            try:
                                os.killpg(p.pid, signal.SIGKILL)
                            except ProcessLookupError:
                                pass
                        p.wait(timeout=5)
                        self.reaped = True
                        if p.stdout:
                            p.stdout.close()
                        if p.stderr:
                            p.stderr.close()
                    if not self.scopes.confirm_ended():
                        raise StreamError("scope cleanup unverified")
            tail = ""
            if code or stream.result is None:
                try:
                    with path.open("rb") as src:
                        src.seek(max(0, os.fstat(src.fileno()).st_size - 262144))
                        tail = src.read(262144).decode(errors="replace")
                except OSError:
                    pass
            result = subprocess.CompletedProcess(
                argv,
                code or int(stream.result is None),
                json.dumps(stream.result) if stream.result else "",
                error,
            )
            return result, tail
