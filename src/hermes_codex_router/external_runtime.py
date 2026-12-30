from __future__ import annotations

import errno
import json
import os
import pwd
import selectors
import signal
import subprocess
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Iterator, Mapping, MutableMapping
from urllib.parse import urlsplit

if TYPE_CHECKING:
    from .acp_queue import AcpQueue

from .antigravity_model import launch_arguments, request_served
from .antigravity_stream import (
    AntigravityProcess,
    PrintFailure,
    PrintResult,
    Progress,
    StreamError,
    fits_print_argument,
)
from .antigravity_usage import TranscriptBoundary, bounded_usage, read_transcript_usage
from .claude_cli_capabilities import (
    ClaudeCliCapabilities,
    ClaudeCliCapabilityError,
    ClaudeCliCleanupError,
    ClaudeCliUnavailableError,
    ClaudeHelpTimeout,
)
from .claude_corrections import ClaudeCorrectionCallbacks, ClaudeCorrectionInput
from .claude_environment import claude_environment_prompt
from .claude_file_policy import file_tool_argv, file_tool_event_policy, wrap_file_tool_argv
from .claude_file_sandbox import FileToolSandboxConfig, FileToolSandboxError
from .claude_host_profile import (
    ClaudeHostConfig,
    ClaudeHostScopes,
    host_event_policy,
    validate_host_result,
    validate_host_route_settings,
)
from .claude_image_input import (
    MAX_CLAUDE_INPUT_BYTES,
    ClaudeImageInputError,
    VerifiedClaudeImage,
    encode_claude_image_input,
)
from .claude_image_receipt import ClaudeImageReceipt
from .claude_native_settings import text_only_settings
from .claude_permission_wait import PermissionWaitClock, ProductiveDeadline
from .claude_quota_observation import QuotaObservationCallback
from .claude_stream import (
    MAX_CLAUDE_STDERR_BYTES,
    ClaudeStreamError,
    ClaudeStreamReader,
    VisibleAssistantCallback,
    parse_claude_stream,
)
from .claude_usage import UsageSummaryCallback
from .diagnostic_log import survived
from .hub_config import CLAUDE_PROJECT_TOKEN
from .owned_process_exit import peek_exit_code
from .provider_limits import ProviderLimit, parse_antigravity_limit, parse_opencode_limit
from .served_models import LaunchRoute
from .telegram_interaction import claude_system_prompt

Run = Callable[..., subprocess.CompletedProcess[str]]


class ExternalRuntimeError(RuntimeError):
    print_failure: PrintFailure | None = None


class ProviderLimitError(ExternalRuntimeError):
    def __init__(self, limit: ProviderLimit) -> None:
        super().__init__(
            f"{limit.provider} {limit.window} limit exhausted; reset telemetry recorded"
        )
        self.limit = limit


class ProviderUnavailableError(ExternalRuntimeError):
    def __init__(self, code: str, public_message: str) -> None:
        super().__init__(public_message)
        self.code = code
        self.public_message = public_message


class ClaudeLaunchRefused(ProviderUnavailableError):
    """Positive proof from the owned runner, never inferred from CLI output."""

    def __init__(self) -> None:
        super().__init__(
            "claude_launch_temporarily_refused",
            "Временный сбой при подготовке Claude. Задание не запускалось.",
        )


class ExternalTurnInterrupted(ExternalRuntimeError):
    pass


class ClaudeProcessStopped(ExternalTurnInterrupted):
    """The owned local Claude runner completed cleanup for this session.

    This proves local process termination, never successful work or rollback.
    Identity binds the owned invocation, not native conversation materialization.
    Only a matching, covering owner stop for an established session may consume it.
    """

    def __init__(self, session_id: str | None) -> None:
        super().__init__("owned Claude process stopped")
        self.session_id = session_id


@dataclass(frozen=True, slots=True)
class ExternalTurnResult:
    runtime: str
    text: str
    provider_session_id: str | None
    model: str | None
    # Passive per-request usage for this turn; None when not observed.
    usage: dict[str, object] | None = None


_NICE = Path("/usr/bin/nice")
CLAUDE_PROMPT_CACHE_TTL = "CLAUDE_CODE_PROMPT_CACHE_TTL"
DEFAULT_CLAUDE_PROMPT_CACHE_TTL = "1h"


def below_hub_priority(argv: tuple[str, ...]) -> tuple[str, ...]:
    """Run a provider turn and everything it spawns below the Hub control plane.

    Agent work such as a full parallel test suite must not starve the Hub's own
    SQLite writers. ``nice`` execs the provider, so the PID is unchanged and the
    priority is set before the provider creates any thread or child.
    """
    if os.access(_NICE, os.X_OK):
        return (str(_NICE), "-n", "10", *argv)
    return argv


def _json_values(output: str) -> list[dict[str, object]]:
    values: list[dict[str, object]] = []
    stripped = output.strip()
    if not stripped:
        return values
    try:
        value = json.loads(stripped)
    except json.JSONDecodeError:
        for line in stripped.splitlines():
            try:
                value = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(value, dict):
                values.append(value)
    else:
        if isinstance(value, dict):
            values.append(value)
    return values


CLAUDE_AUTH_ROUTES = frozenset({"cpa", "subscription"})
_CLAUDE_CLOUD_SELECTORS = (
    "CLAUDE_CODE_USE_BEDROCK",
    "CLAUDE_CODE_USE_VERTEX",
    "CLAUDE_CODE_USE_FOUNDRY",
)


CLAUDE_SUBSCRIPTION_TOKEN = "CLAUDE_CODE_OAUTH_TOKEN"


def take_claude_subscription_tokens(environment: MutableMapping[str, str]) -> dict[str, str]:
    """Move every subscription token out of a worker's own process environment.

    The adapter then adds them only to Claude launch environments, so no helper
    subprocess can inherit an account token (ADR 0082).
    """
    return {
        key: environment.pop(key)
        for key in tuple(environment)
        if key == CLAUDE_SUBSCRIPTION_TOKEN or key.startswith(CLAUDE_SUBSCRIPTION_TOKEN + "_")
    }


def _pop_claude_project_tokens(environment: dict[str, str]) -> dict[str, str]:
    """Remove the whole per-project token family, whether or not a name is mappable."""
    prefix = CLAUDE_SUBSCRIPTION_TOKEN + "_"
    return {key: environment.pop(key) for key in tuple(environment) if key.startswith(prefix)}


def _claude_route_environment(
    environment: dict[str, str],
    route: str,
    profile: str | None,
    token_by_project: Mapping[str, str],
    project_id: str | None,
) -> None:
    """Refuse an ambiguous route before a productive Claude CLI invocation."""
    # Per-project account tokens never reach the CLI under their own names.
    project_tokens = _pop_claude_project_tokens(environment)
    if route == "subscription":
        # Each project uses one fixed account (ADR 0082); a mapped project
        # without its own token fails instead of falling back to another account.
        if token_by_project:
            if project_id is None:
                environment.pop(CLAUDE_SUBSCRIPTION_TOKEN, None)
            elif project_id in token_by_project:
                environment[CLAUDE_SUBSCRIPTION_TOKEN] = project_tokens.get(
                    token_by_project[project_id], ""
                )
        # An API key, bearer token or proxy outranks the subscription token and
        # would silently change the billing route (ADR 0082). The developer
        # namespace hides private paths, so its Bash must not see the token.
        if (
            not environment.get(CLAUDE_SUBSCRIPTION_TOKEN)
            or profile == "developer"
            or any(
                environment.get(key)
                for key in (
                    "ANTHROPIC_BASE_URL",
                    "ANTHROPIC_AUTH_TOKEN",
                    "ANTHROPIC_API_KEY",
                    *_CLAUDE_CLOUD_SELECTORS,
                )
            )
        ):
            raise ProviderUnavailableError(
                "claude_subscription_route_unverified",
                "Claude requires exactly the configured subscription token.",
            )
        return
    try:
        route_url = urlsplit(environment.get("ANTHROPIC_BASE_URL", ""))
        local_port = route_url.port
    except ValueError as exc:
        raise ProviderUnavailableError(
            "claude_cpa_route_unverified", "Claude requires an explicit local CPA route."
        ) from exc
    if (
        route_url.scheme != "http"
        or route_url.hostname not in {"127.0.0.1", "::1"}
        or local_port is None
        or route_url.username is not None
        or route_url.password is not None
        or route_url.path not in {"", "/"}
        or route_url.query
        or route_url.fragment
    ):
        raise ProviderUnavailableError(
            "claude_cpa_route_unverified", "Claude requires an explicit local CPA route."
        )
    if (
        bool(environment.get("ANTHROPIC_AUTH_TOKEN")) == bool(environment.get("ANTHROPIC_API_KEY"))
        or any(
            environment.get(key) for key in (CLAUDE_SUBSCRIPTION_TOKEN, *_CLAUDE_CLOUD_SELECTORS)
        )
        or any(project_tokens.values())
    ):
        raise ProviderUnavailableError(
            "claude_cpa_credential_ambiguous",
            "Claude CPA credentials or provider selection are ambiguous.",
        )


def _sandbox_argv(
    argv: tuple[str, ...], sandbox: FileToolSandboxConfig | ClaudeHostConfig
) -> tuple[str, ...]:
    if isinstance(sandbox, ClaudeHostConfig):
        return ExternalCliAdapter._host_argv(argv)
    return file_tool_argv(argv, sandbox)


def _sandbox_event_policy(
    sandbox: FileToolSandboxConfig | ClaudeHostConfig | None,
) -> Callable[[dict[str, object]], None] | None:
    if isinstance(sandbox, ClaudeHostConfig):
        return host_event_policy
    return file_tool_event_policy(sandbox.profile) if sandbox is not None else None


class ExternalCliAdapter:
    def __init__(
        self,
        runtime: str,
        *,
        executable: str | None = None,
        runtime_home: Path | None = None,
        opencode_log_path: Path | None = None,
        antigravity_log_path: Path | None = None,
        claude_auth_route: str = "cpa",
        claude_token_by_project: Mapping[str, str] | None = None,
        claude_subscription_tokens: Mapping[str, str] | None = None,
        model_unserved: Callable[[str, str | None], bool] | None = None,
        route_ids: Callable[[], LaunchRoute | None] | None = None,
        run: Run = subprocess.run,
    ) -> None:
        if runtime not in {"gemini", "antigravity", "opencode", "claude"}:
            raise ExternalRuntimeError(f"unsupported external runtime: {runtime}")
        token_by_project = dict(claude_token_by_project or {})
        if (
            claude_auth_route not in CLAUDE_AUTH_ROUTES
            or (runtime != "claude" and claude_auth_route != "cpa")
            or (token_by_project and claude_auth_route != "subscription")
            or not all(CLAUDE_PROJECT_TOKEN.fullmatch(name) for name in token_by_project.values())
        ):
            raise ExternalRuntimeError("unsupported Claude authentication route")
        self.runtime = runtime
        # ADR 0120: a recent route check that excludes the model refuses the
        # launch before start instead of leaving an unknown outcome.
        self.model_unserved = model_unserved
        # ADR 0122: the exact IDs the route serves turn a menu choice into AGY's
        # exact selector; without them AGY's built-in selector is used.
        self.route_ids = route_ids
        self.claude_auth_route = claude_auth_route
        self.claude_token_by_project = token_by_project
        self.claude_subscription_tokens = dict(claude_subscription_tokens or {})
        self.executable = executable or ("agy" if runtime == "antigravity" else runtime)
        self.runtime_home = runtime_home.expanduser().resolve(strict=True) if runtime_home else None
        self.opencode_log_path = (
            opencode_log_path.expanduser().resolve(strict=False)
            if opencode_log_path is not None
            else Path(os.environ.get("XDG_DATA_HOME", str(Path.home() / ".local/share")))
            / "opencode/log/opencode.log"
        )
        self.antigravity_log_path = (
            antigravity_log_path.expanduser().resolve(strict=False)
            if antigravity_log_path is not None
            else None
        )
        self._run = run
        self._uses_default_runner = run is subprocess.run
        self._process_lock = threading.Lock()
        self._active_process: subprocess.Popen[str] | None = None
        self._claude_stop_process: subprocess.Popen[str] | None = None
        # A process whose group cleanup and reap have not completed (ADR 0107).
        self._claude_unreaped: subprocess.Popen[str] | None = None
        self._interrupt_requested = threading.Event()
        self._turn_usage: dict[str, object] | None = None
        self._agy_boundary: TranscriptBoundary | None = None
        self._claude_capabilities = ClaudeCliCapabilities()
        self._host_scopes = ClaudeHostScopes(ProviderUnavailableError)
        self._agy = AntigravityProcess(
            ClaudeHostScopes(
                lambda code, message: ProviderUnavailableError(
                    code.replace("claude_host", "antigravity"),
                    message.replace("Claude host", "Antigravity"),
                ),
                antigravity=True,
            ),
            self._interrupt_requested,
        )

    def confirm_owned_antigravity_exit(self) -> bool:
        return self.runtime == "antigravity" and self._agy.confirmed()

    def interrupt(self) -> bool:
        """Terminate only this adapter's active provider process group."""
        self._interrupt_requested.set()
        if self.runtime == "antigravity":
            return self._agy.interrupt()
        with self._process_lock:
            process = self._active_process
            if process is None:
                return False
            exit_code = peek_exit_code(process) if self.runtime == "claude" else process.poll()
            if exit_code is not None:
                return False
            try:
                # Serialize observation and signal with cleanup/reaping so
                # an emergency stop cannot target a recycled process group.
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                return False
            if self.runtime == "claude":
                self._claude_stop_process = process
            return True

    def prepare_interruptible_turn(self) -> None:
        """Clear a prior interrupt before a worker starts its monitor."""
        with self._process_lock:
            if self._active_process is not None:
                process = self._active_process
                exit_code = peek_exit_code(process) if self.runtime == "claude" else process.poll()
                if exit_code is None:
                    raise ExternalRuntimeError("provider process is already active")
            self._interrupt_requested.clear()
            self._agy.reaped = False
            self._claude_stop_process = None

    def build_argv(
        self,
        *,
        cwd: Path,
        prompt: str,
        session_id: str | None = None,
        model: str | None = None,
        effort: str | None = None,
        new_session_id: str | None = None,
        structured_input: bool = False,
        antigravity_seconds: int = 900,
        acp: AcpQueue | None = None,
    ) -> tuple[str, ...]:
        canonical_cwd = cwd.expanduser().resolve(strict=True)
        if not prompt.strip():
            raise ExternalRuntimeError("prompt is empty")
        if new_session_id is not None and self.runtime != "claude":
            raise ProviderUnavailableError(
                "external_session_identity_unsupported",
                "Caller-chosen session identity is unsupported for this runtime.",
            )
        if self.runtime == "gemini":
            argv = [
                self.executable,
                "--output-format",
                "json",
                "--sandbox",
                "--approval-mode",
                "default",
            ]
            if session_id:
                argv.extend(("--resume", session_id))
            if model:
                argv.extend(("--model", model))
            argv.extend(("--prompt", prompt))
            return tuple(argv)
        if self.runtime == "antigravity":
            argv = [
                self.executable,
                "--print",
                prompt,
                "--output-format",
                "stream-json",
                "--no-server",
                "--sandbox",
                "--mode",
                "accept-edits",
                "--print-timeout",
                f"{antigravity_seconds}s",
            ]
            if session_id:
                argv.extend(("--conversation", session_id))
            # One snapshot judges the refusal and builds the arguments (ADR 0122).
            route = self.route_ids() if self.route_ids is not None else None
            if model and (
                (
                    route is not None
                    and route.fresh
                    and not request_served(model, effort, route.served)
                )
                or (
                    route is None
                    and self.model_unserved is not None
                    and self.model_unserved(model, effort)
                )
            ):
                raise ProviderUnavailableError(
                    "external_model_unserved",
                    "The selected model is not served by the provider route.",
                )
            served = route.served if route is not None else None
            if acp is not None:
                acp.bind_route(model, effort, served)
            argv.extend(launch_arguments(model, effort, served))
            return tuple(argv)
        if self.runtime == "claude":
            if new_session_id is not None and session_id is not None:
                raise ProviderUnavailableError(
                    "claude_identity_ambiguous", "Claude cannot start and resume simultaneously."
                )
            if session_id is not None or new_session_id is not None:
                identity = session_id if session_id is not None else new_session_id
                if not isinstance(identity, str):
                    raise ProviderUnavailableError(
                        "claude_resume_invalid", "Claude session identity is invalid."
                    )
                try:
                    uuid.UUID(identity)
                except ValueError as exc:
                    raise ProviderUnavailableError(
                        "claude_resume_invalid", "Claude session identity is invalid."
                    ) from exc
            # No settings file may add an `env` block or `apiKeyHelper` that
            # changes the credential or billing route (ADR 0082).
            argv = [
                self.executable,
                "--setting-sources",
                "",
                "--print",
                "--output-format",
                "stream-json",
                "--verbose",
                "--append-system-prompt",
                claude_system_prompt(),
                "--restricted",
                "--safe-mode",
                "--settings",
                text_only_settings(),
                "--strict-mcp-config",
                "--disable-slash-commands",
                "--permission-mode",
                "dontAsk",
                "--permission-prompts",
                "none",
                "--tools",
                "",
            ]
            if session_id:
                argv.extend(("--resume", session_id))
            if new_session_id is not None:
                argv.extend(("--session-id", new_session_id))
            if model and model != "unknown":
                argv.extend(("--model", model))
            if effort and effort not in {"none", "minimal"}:
                if effort not in {"low", "medium", "high", "xhigh", "max"}:
                    raise ProviderUnavailableError(
                        "claude_effort_unsupported", "Claude effort is unsupported."
                    )
                argv.extend(("--effort", effort))
            # `--tools` is variadic, so the prompt must not directly follow it.
            if structured_input:
                argv.extend(("--input-format", "stream-json", "--replay-user-messages"))
            else:
                argv.extend(("--", prompt))
            return tuple(argv)
        argv = [
            self.executable,
            "run",
            "--format",
            "json",
            "--dir",
            str(canonical_cwd),
        ]
        if session_id:
            argv.extend(("--session", session_id))
        if model:
            argv.extend(("--model", model))
        if effort and effort != "default":
            argv.extend(("--variant", effort))
        argv.append(prompt)
        return tuple(argv)

    def run_turn(
        self,
        *,
        cwd: Path,
        prompt: str,
        session_id: str | None = None,
        model: str | None = None,
        effort: str | None = None,
        timeout: float = 900,
        on_antigravity_progress: Progress | None = None,
        acp: AcpQueue | None = None,
        interrupt_prepared: bool = False,
        staging_dir: Path | None = None,
        new_session_id: str | None = None,
        on_visible_assistant: VisibleAssistantCallback | None = None,
        on_quota_observation: QuotaObservationCallback | None = None,
        on_claude_process_started: Callable[[], None] | None = None,
        claude_sandbox: FileToolSandboxConfig | ClaudeHostConfig | None = None,
        claude_permission_wait: PermissionWaitClock | None = None,
        claude_images: tuple[VerifiedClaudeImage, ...] = (),
        project_id: str | None = None,
        claude_corrections: ClaudeCorrectionCallbacks | None = None,
    ) -> ExternalTurnResult:
        prompt = self._claude_turn_prompt(prompt, claude_sandbox)
        correction_input = self._prepare_claude_corrections(
            prompt, session_id or new_session_id, claude_corrections, claude_images, claude_sandbox
        )
        argv = self.build_argv(
            cwd=cwd,
            prompt=prompt,
            session_id=session_id,
            model=model,
            effort=effort,
            new_session_id=new_session_id,
            antigravity_seconds=max(1, int(timeout)),
            acp=acp,
            structured_input=bool(claude_images) or correction_input is not None,
        )
        environment = self._turn_environment(claude_sandbox, project_id)
        input_data = self._prepare_claude_input(
            prompt,
            () if correction_input else claude_images,
            session_id or new_session_id,
            claude_sandbox,
        )
        if correction_input is not None:
            input_data = correction_input.initial_data
        if claude_sandbox is not None:
            if self.runtime != "claude" or not self._uses_default_runner:
                raise ProviderUnavailableError(
                    "claude_permission_host_unverified",
                    "Claude file tools require the owned process runner.",
                )
            argv = _sandbox_argv(argv, claude_sandbox)
        if staging_dir is not None:
            environment["HUB_STAGING_DIR"] = str(staging_dir)
            environment["HUB_ARTIFACTS_DIR"] = str(staging_dir)
        if self.runtime == "gemini" and self.runtime_home is not None:
            environment["GEMINI_CLI_HOME"] = str(self.runtime_home)
        if not interrupt_prepared:
            self.prepare_interruptible_turn()
        detected_limit: list[ProviderLimit] = []
        antigravity_log = ""
        owned_claude = self._uses_default_runner and self.runtime == "claude"
        if owned_claude:
            result = self._run_owned_claude_turn(
                argv,
                cwd=cwd,
                environment=environment,
                timeout=timeout,
                expected_session_id=session_id if session_id is not None else new_session_id,
                on_visible_assistant=on_visible_assistant,
                on_quota_observation=on_quota_observation,
                on_process_started=on_claude_process_started,
                sandbox=claude_sandbox,
                permission_wait=claude_permission_wait,
                input_data=input_data,
                correction_input=correction_input,
            )
        elif self._uses_default_runner and self.runtime == "antigravity":
            result, antigravity_log = self._run_antigravity(
                argv, cwd, environment, timeout, session_id, on_antigravity_progress, acp, prompt
            )
        elif self._uses_default_runner:
            log_offset: int | None = None
            if self.runtime == "opencode":
                try:
                    if self.opencode_log_path.is_file() and not self.opencode_log_path.is_symlink():
                        log_offset = self.opencode_log_path.stat().st_size
                except OSError:
                    pass
            try:
                process = subprocess.Popen(
                    argv,
                    cwd=cwd,
                    env=environment,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    start_new_session=True,
                )
            except OSError as exc:
                if self.runtime == "claude":
                    raise ProviderUnavailableError(
                        "claude_cli_unavailable", "Claude CLI could not be started."
                    ) from exc
                raise
            with self._process_lock:
                self._active_process = process
            limit_stop = threading.Event()

            def watch_opencode_limit() -> None:
                if log_offset is None:
                    return
                offset = log_offset
                carry = ""
                while not limit_stop.wait(0.2):
                    try:
                        size = self.opencode_log_path.stat().st_size
                        if size < offset:
                            offset = 0
                        if size == offset:
                            continue
                        with self.opencode_log_path.open("rb") as log:
                            log.seek(offset)
                            appended = log.read(min(size - offset, 131072))
                            offset = log.tell()
                    except OSError:
                        continue
                    sample = (carry + appended.decode("utf-8", errors="replace"))[-135168:]
                    limit = parse_opencode_limit(sample)
                    carry = sample[-4096:]
                    if limit is None:
                        continue
                    detected_limit.append(limit)
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    return

            limit_monitor = threading.Thread(
                target=watch_opencode_limit,
                name="opencode-limit-monitor",
                daemon=True,
            )
            limit_monitor.start()
            try:
                try:
                    stdout, stderr = process.communicate(timeout=timeout)
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid, signal.SIGTERM)
                    try:
                        stdout, stderr = process.communicate(timeout=5)
                    except subprocess.TimeoutExpired:
                        os.killpg(process.pid, signal.SIGKILL)
                        stdout, stderr = process.communicate(timeout=5)
                    raise ExternalRuntimeError(f"{self.runtime} timed out safely")
                result = subprocess.CompletedProcess(argv, process.returncode, stdout, stderr)
            finally:
                limit_stop.set()
                limit_monitor.join(timeout=1)
                with self._process_lock:
                    if self._active_process is process:
                        self._active_process = None
        else:
            result = self._run(
                argv,
                cwd=cwd,
                env=environment,
                check=False,
                capture_output=True,
                text=True,
                timeout=timeout,
            )
            if self.runtime == "claude":
                self._validate_captured_claude_output(
                    result,
                    expected_session_id=session_id if session_id is not None else new_session_id,
                    on_visible_assistant=on_visible_assistant,
                    on_quota_observation=on_quota_observation,
                )
        if self._interrupt_requested.is_set() and not owned_claude:
            interrupted = ExternalTurnInterrupted(f"{self.runtime} turn interrupted by user")
            if isinstance(result, PrintResult):
                interrupted.print_failure = PrintFailure.INTERRUPTED
            raise interrupted
        if detected_limit:
            raise ProviderLimitError(detected_limit[0])
        return self._parse_result(
            result,
            session_id=session_id,
            new_session_id=new_session_id,
            model=model,
            antigravity_log=antigravity_log,
            event_policy=_sandbox_event_policy(claude_sandbox),
        )

    def _validate_captured_claude_output(
        self,
        result: subprocess.CompletedProcess[str],
        *,
        expected_session_id: str | None,
        on_visible_assistant: VisibleAssistantCallback | None,
        on_quota_observation: QuotaObservationCallback | None,
    ) -> None:
        """Validate a supplied runner's completed capture and publish its observations."""
        if len(result.stderr.encode("utf-8")) > MAX_CLAUDE_STDERR_BYTES:
            raise ClaudeStreamError("claude diagnostic output exceeded its limit")
        reader = ClaudeStreamReader(
            expected_session_id=expected_session_id,
            on_visible_assistant=on_visible_assistant,
            on_quota_observation=on_quota_observation,
            on_usage_summary=self._usage_recorder(),
        )
        completed = None
        try:
            reader.feed(result.stdout.encode("utf-8"))
            reader.finish()
            completed = result
        finally:
            reader.publish_quota_observations(completed, self._interrupt_requested.is_set())

    def _run_antigravity(
        self,
        argv: tuple[str, ...],
        cwd: Path,
        environment: dict[str, str],
        timeout: float,
        session_id: str | None,
        progress: Progress | None,
        acp: AcpQueue | None,
        prompt: str,
    ) -> tuple[subprocess.CompletedProcess[str], str]:
        self._agy_boundary = TranscriptBoundary.before(self.runtime_home, session_id)
        try:
            if acp is not None:
                from .acp_runtime import invoke

                command = (
                    str(acp.agent.acp_executable),
                    "acp",
                    "--sandbox",
                    "--disable-telemetry",
                    "--process-per-session",
                )
                return invoke(
                    self._agy,
                    below_hub_priority(command),
                    environment,
                    acp,
                    prompt,
                    session_id,
                    timeout,
                    progress,
                ), ""
            if not fits_print_argument(prompt):
                raise ProviderUnavailableError(
                    "antigravity_print_input",
                    "Antigravity не запущен. Текст запроса слишком длинный или содержит нулевой "
                    "байт. Сократите сообщение или начните новую сессию с кратким контекстом.",
                )
            return self._agy.run(
                below_hub_priority(argv),
                cwd,
                environment,
                timeout,
                session_id,
                progress,
                self.antigravity_log_path,
            )
        except (StreamError, OSError, subprocess.SubprocessError) as exc:
            raise ExternalRuntimeError("Antigravity invocation could not be verified") from exc

    def _turn_environment(
        self, sandbox: FileToolSandboxConfig | ClaudeHostConfig | None, project_id: str | None
    ) -> dict[str, str]:
        environment = os.environ.copy()
        if self.runtime == "claude":
            if isinstance(sandbox, ClaudeHostConfig) and self.claude_auth_route != "cpa":
                raise ProviderUnavailableError(
                    "claude_cpa_route_unverified", "Claude host requires the CPA route."
                )
            environment.update(self.claude_subscription_tokens)
            _claude_route_environment(
                environment,
                self.claude_auth_route,
                sandbox.profile if sandbox else None,
                self.claude_token_by_project,
                project_id,
            )
            # The CLI keeps a 5-minute cache on proxy/API routes. Hub turns often
            # resume after longer pauses, so each would rewrite the whole context.
            # The service environment may still choose another supported value.
            environment.setdefault(CLAUDE_PROMPT_CACHE_TTL, DEFAULT_CLAUDE_PROMPT_CACHE_TTL)
        else:
            # Claude subscription accounts never reach another provider.
            _pop_claude_project_tokens(environment)
            environment.pop(CLAUDE_SUBSCRIPTION_TOKEN, None)
        if isinstance(sandbox, ClaudeHostConfig):
            try:
                environment["HOME"] = pwd.getpwuid(os.geteuid()).pw_dir
            except KeyError:
                raise ProviderUnavailableError(
                    "claude_host_unverified", "The owner home could not be resolved."
                ) from None
            for key in tuple(environment):
                if (
                    key
                    in {
                        "GOOGLE_APPLICATION_CREDENTIALS",
                        "ANTHROPIC_CUSTOM_HEADERS",
                        CLAUDE_SUBSCRIPTION_TOKEN,
                        *_CLAUDE_CLOUD_SELECTORS,
                    }
                    or (key == "ANTHROPIC_API_KEY" and not environment[key])
                    or (key == "ANTHROPIC_AUTH_TOKEN" and not environment[key])
                    or key.startswith(("AWS_", "AZURE_", "GOOGLE_CLOUD_"))
                ):
                    environment.pop(key)
            environment["CLAUDE_CONFIG_DIR"] = str(sandbox.provider_home)
            # A Hub turn ends with its result; background tasks would outlive it.
            environment["CLAUDE_CODE_DISABLE_BACKGROUND_TASKS"] = "1"
            environment.pop("HUB_CLAUDE_PERMISSION_SOCKET", None)
        return environment

    def _claude_turn_prompt(
        self, prompt: str, sandbox: FileToolSandboxConfig | ClaudeHostConfig | None
    ) -> str:
        if (
            self.runtime == "claude"
            and isinstance(sandbox, FileToolSandboxConfig)
            and prompt.strip()
        ):
            return claude_environment_prompt(sandbox) + "\n\n" + prompt
        return prompt

    @staticmethod
    def _host_argv(argv: tuple[str, ...]) -> tuple[str, ...]:
        result = list(argv)
        for flag, count in (
            ("--setting-sources", 2),
            ("--restricted", 1),
            ("--safe-mode", 1),
            ("--settings", 2),
            ("--strict-mcp-config", 1),
            ("--disable-slash-commands", 1),
            ("--permission-prompts", 2),
            ("--tools", 2),
        ):
            index = result.index(flag)
            del result[index : index + count]
        result[result.index("--permission-mode") + 1] = "bypassPermissions"
        return tuple(result)

    def _prepare_claude_corrections(
        self,
        prompt: str,
        session_id: str | None,
        callbacks: ClaudeCorrectionCallbacks | None,
        images: tuple[VerifiedClaudeImage, ...],
        sandbox: FileToolSandboxConfig | ClaudeHostConfig | None,
    ) -> ClaudeCorrectionInput | None:
        if callbacks is None:
            return None
        if (
            self.runtime != "claude"
            or not self._uses_default_runner
            or session_id is None
            # Images share the streamed channel only for the unconfined host
            # profile; confined profiles keep their tools-disabled image path.
            or images
            and not isinstance(sandbox, ClaudeHostConfig)
        ):
            raise ProviderUnavailableError(
                "claude_stream_input_unverified",
                "Claude streamed text requires the owned runner without images.",
            )
        try:
            return ClaudeCorrectionInput(prompt, session_id, callbacks, images)
        except ClaudeStreamError as exc:
            raise ProviderUnavailableError(
                "claude_stream_input_unverified", "Claude text input could not be prepared."
            ) from exc

    def _prepare_claude_input(
        self,
        prompt: str,
        images: tuple[VerifiedClaudeImage, ...],
        session_id: str | None,
        sandbox: FileToolSandboxConfig | ClaudeHostConfig | None,
    ) -> bytes | None:
        if not images:
            return None
        if (
            self.runtime != "claude"
            or not self._uses_default_runner
            or sandbox is not None
            or session_id is None
        ):
            raise ProviderUnavailableError(
                "claude_image_input_unverified",
                "Claude image input requires the owned tools-disabled runner.",
            )
        try:
            return encode_claude_image_input(prompt, images, session_id)
        except ClaudeImageInputError:
            raise ProviderUnavailableError(
                "claude_image_input_unverified",
                "Claude image input failed bounded preparation; the turn was not started.",
            ) from None

    @contextmanager
    def _claude_stop_proof(self, session_id: str | None) -> Iterator[None]:
        """Promote an interrupt only after owned process and mount cleanup."""
        try:
            yield
        except ExternalTurnInterrupted:
            # An unverified host scope cannot establish stopped-process proof.
            if self._host_scopes.pending:
                raise
            raise ClaudeProcessStopped(session_id) from None

    def _run_owned_claude_turn(
        self,
        argv: tuple[str, ...],
        *,
        cwd: Path,
        environment: dict[str, str],
        timeout: float,
        expected_session_id: str | None,
        on_visible_assistant: VisibleAssistantCallback | None,
        on_process_started: Callable[[], None] | None,
        sandbox: FileToolSandboxConfig | ClaudeHostConfig | None,
        permission_wait: PermissionWaitClock | None = None,
        input_data: bytes | None = None,
        correction_input: ClaudeCorrectionInput | None = None,
        on_quota_observation: QuotaObservationCallback | None = None,
    ) -> subprocess.CompletedProcess[str]:
        """Own mount descriptors across every productive invocation exit path."""
        if sandbox is not None and input_data is not None and correction_input is None:
            raise ProviderUnavailableError(
                "claude_image_input_unverified",
                "Claude image input requires the owned tools-disabled runner.",
            )
        if sandbox is None:
            try:
                receipt = (
                    ClaudeImageReceipt(input_data, expected_session_id=expected_session_id)
                    if input_data is not None and correction_input is None
                    else None
                )
            except ClaudeImageInputError:
                raise ProviderUnavailableError(
                    "claude_image_input_unverified",
                    "Claude image input failed bounded preparation.",
                ) from None
            with self._claude_stop_proof(expected_session_id):
                argv = self._verified_claude_argv(
                    argv, cwd=cwd, environment=environment, image_input=input_data is not None
                )
                return self._run_claude_process(
                    argv,
                    cwd=cwd,
                    environment=environment,
                    timeout=timeout,
                    expected_session_id=expected_session_id,
                    on_visible_assistant=on_visible_assistant,
                    on_quota_observation=on_quota_observation,
                    on_process_started=on_process_started,
                    input_data=input_data,
                    image_receipt=receipt,
                    permission_wait=permission_wait,
                    correction_input=correction_input,
                )
        if isinstance(sandbox, ClaudeHostConfig):
            try:
                validate_host_route_settings(cwd, sandbox.provider_home)
            except ValueError:
                raise ProviderUnavailableError(
                    "claude_cpa_route_unverified",
                    "Claude settings could change the CPA route. The turn was not started.",
                ) from None
            if cwd.resolve(strict=True) != sandbox.project_root:
                raise ProviderUnavailableError(
                    "claude_host_unverified", "Claude project root changed."
                )
            with (
                self._claude_stop_proof(expected_session_id),
                self._host_scopes.turn(environment) as scope,
            ):
                argv = self._verified_claude_argv(
                    (str(sandbox.claude_executable), *argv[1:]),
                    cwd=cwd,
                    environment=environment,
                    image_input=input_data is not None,
                    host=True,
                )
                if argv[0] != str(sandbox.claude_executable):
                    raise ProviderUnavailableError(
                        "claude_host_unverified", "Claude executable changed."
                    )
                result = self._run_claude_process(
                    scope(argv),
                    cwd=cwd,
                    environment=environment,
                    timeout=timeout,
                    expected_session_id=expected_session_id,
                    on_visible_assistant=on_visible_assistant,
                    on_quota_observation=on_quota_observation,
                    on_process_started=on_process_started,
                    event_policy=host_event_policy,
                    permission_wait=permission_wait,
                    input_data=input_data,
                    correction_input=correction_input,
                )
                validate_host_result(result, expected_session_id)
                return result
        try:
            argv = (str(sandbox.claude_executable), *argv[1:])
            launch = wrap_file_tool_argv(argv, environment, cwd, sandbox)
        except FileToolSandboxError:
            raise ProviderUnavailableError(
                "claude_permission_host_unverified",
                "Claude file-tool isolation could not be verified. The productive turn was not started.",
            ) from None
        with self._claude_stop_proof(expected_session_id), launch:
            verified = self._verified_claude_argv(
                argv,
                cwd=cwd,
                environment=environment,
                file_tools=True,
                image_input=correction_input is not None,
            )
            if verified[0] != argv[0]:
                raise ProviderUnavailableError(
                    "claude_permission_host_unverified",
                    "Claude executable differs from the validated runtime.",
                )
            return self._run_claude_process(
                launch.argv,
                cwd=Path("/"),
                environment=launch.environment,
                timeout=timeout,
                expected_session_id=expected_session_id,
                on_visible_assistant=on_visible_assistant,
                on_quota_observation=on_quota_observation,
                on_process_started=on_process_started,
                event_policy=file_tool_event_policy(sandbox.profile),
                pass_fds=launch.pass_fds,
                permission_wait=permission_wait,
                input_data=input_data,
                correction_input=correction_input,
            )

    def _verified_claude_argv(
        self,
        argv: tuple[str, ...],
        *,
        cwd: Path,
        environment: dict[str, str],
        file_tools: bool = False,
        image_input: bool = False,
        host: bool = False,
    ) -> tuple[str, ...]:
        """Bind advertised isolation controls to the executable before invocation."""
        if self._interrupt_requested.is_set():
            raise ExternalTurnInterrupted("claude turn interrupted by user")
        try:
            executable = self._claude_capabilities.require(
                argv[0] if file_tools or host else self.executable,
                cwd=cwd,
                environment=environment,
                interrupted=self._interrupt_requested,
                file_tools=file_tools,
                image_input=image_input,
                **({"host": True} if host else {}),
            )
        except ClaudeHelpTimeout as exc:
            if self._interrupt_requested.is_set():
                raise ExternalTurnInterrupted("claude turn interrupted by user") from None
            raise ClaudeLaunchRefused() from exc
        except ClaudeCliUnavailableError:
            raise ProviderUnavailableError(
                "claude_cli_unavailable", "Claude CLI could not be started."
            ) from None
        except ClaudeCliCleanupError:
            # A stop flag cannot turn unconfirmed help-process cleanup into proof.
            raise
        except ClaudeCliCapabilityError:
            if self._interrupt_requested.is_set():
                raise ExternalTurnInterrupted("claude turn interrupted by user") from None
            raise ProviderUnavailableError(
                "claude_cli_capabilities_unverified",
                "Claude CLI isolation controls could not be verified. The productive turn was not started.",
            ) from None
        return (executable, *argv[1:])

    @staticmethod
    def _spawn_claude(
        argv: tuple[str, ...],
        cwd: Path,
        environment: dict[str, str],
        pass_fds: tuple[int, ...],
        *,
        pipe_input: bool,
    ) -> subprocess.Popen[str]:
        command = below_hub_priority(argv)
        try:
            return subprocess.Popen(
                command,
                cwd=cwd,
                env=environment,
                stdin=subprocess.PIPE if pipe_input else subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                start_new_session=True,
                close_fds=True,
                pass_fds=pass_fds,
            )
        except OSError as exc:
            # Only resource refusals at this spawn site. Nothing after a
            # returned process, including a failed first write, can opt in.
            if exc.errno in (errno.EAGAIN, errno.EMFILE, errno.ENFILE):
                raise ClaudeLaunchRefused() from exc
            raise ProviderUnavailableError(
                "claude_cli_unavailable", "Claude CLI could not be started."
            ) from exc

    def _run_claude_process(
        self,
        argv: tuple[str, ...],
        *,
        cwd: Path,
        environment: dict[str, str],
        timeout: float,
        expected_session_id: str | None,
        on_visible_assistant: VisibleAssistantCallback | None,
        on_process_started: Callable[[], None] | None = None,
        event_policy: Callable[[dict[str, object]], None] | None = None,
        pass_fds: tuple[int, ...] = (),
        input_data: bytes | None = None,
        image_receipt: ClaudeImageReceipt | None = None,
        permission_wait: PermissionWaitClock | None = None,
        correction_input: ClaudeCorrectionInput | None = None,
        on_quota_observation: QuotaObservationCallback | None = None,
    ) -> subprocess.CompletedProcess[str]:
        """Drain both pipes without communicate() or an unbounded reader queue."""
        if self._interrupt_requested.is_set():
            raise ExternalTurnInterrupted("claude turn interrupted by user")
        if input_data is not None and (
            not isinstance(input_data, bytes) or len(input_data) > MAX_CLAUDE_INPUT_BYTES
        ):
            raise ProviderUnavailableError(
                "claude_image_input_unverified",
                "Claude input exceeds the bounded native input contract.",
            )
        if image_receipt is not None and input_data is None:
            raise ProviderUnavailableError(
                "claude_image_input_unverified", "Claude image receipt has no bounded input."
            )
        reader = ClaudeStreamReader(
            expected_session_id=expected_session_id,
            on_visible_assistant=on_visible_assistant,
            on_quota_observation=on_quota_observation,
            event_policy=event_policy,
            image_receipt=image_receipt,
            correction_input=correction_input,
            on_usage_summary=self._usage_recorder(),
        )
        process = self._spawn_claude(
            argv, cwd, environment, pass_fds, pipe_input=input_data is not None
        )
        with self._process_lock:
            self._active_process = process
        deadline = ProductiveDeadline(timeout, permission_wait)
        diagnostic_bytes = 0
        input_offset = 0
        next_input_poll = 0.0
        stop_draining = False
        completed = None
        try:
            if on_process_started is not None:
                try:
                    on_process_started()
                except Exception as error:
                    survived("external_runtime.claude_process_observer", error)
            assert process.stdout is not None and process.stderr is not None
            with selectors.DefaultSelector() as selector:
                for pipe in (process.stdout, process.stderr):
                    os.set_blocking(pipe.fileno(), False)
                    selector.register(pipe, selectors.EVENT_READ)
                if process.stdin is not None:
                    if input_data:
                        os.set_blocking(process.stdin.fileno(), False)
                        selector.register(process.stdin, selectors.EVENT_WRITE)
                    else:
                        process.stdin.close()
                while selector.get_map():
                    if self._interrupt_requested.is_set() and not stop_draining:
                        self._terminate_claude_process(process, graceful=False)
                        stop_draining = True
                        deadline.stop_within(5)
                        if process.stdin is not None and not process.stdin.closed:
                            if process.stdin in selector.get_map():
                                selector.unregister(process.stdin)
                            process.stdin.close()
                    remaining = deadline.remaining()
                    if remaining <= 0:
                        raise subprocess.TimeoutExpired(argv, timeout)
                    if (
                        correction_input is not None
                        and not stop_draining
                        and process.stdin is not None
                        and not process.stdin.closed
                        and input_offset == len(input_data or b"")
                    ):
                        if correction_input.complete:
                            process.stdin.close()
                        elif time.monotonic() >= next_input_poll:
                            next_input_poll = time.monotonic() + 0.25
                            pending = correction_input.poll()
                            if pending is not None:
                                input_data, input_offset = pending, 0
                                selector.register(process.stdin, selectors.EVENT_WRITE)
                    for key, _ in selector.select(min(0.1, remaining)):
                        if key.fileobj is process.stdin:
                            assert input_data is not None
                            assert process.stdin is not None
                            try:
                                written = os.write(
                                    key.fd,
                                    memoryview(input_data)[input_offset : input_offset + 65536],
                                )
                            except (BlockingIOError, InterruptedError):
                                continue
                            except BrokenPipeError:
                                if self._interrupt_requested.is_set():
                                    selector.unregister(process.stdin)
                                    process.stdin.close()
                                    continue
                                raise ClaudeStreamError(
                                    "claude input transfer incomplete"
                                ) from None
                            if written <= 0:
                                raise ClaudeStreamError("claude input transfer incomplete")
                            input_offset += written
                            if input_offset == len(input_data):
                                selector.unregister(key.fileobj)
                                if correction_input is None:
                                    process.stdin.close()
                            continue
                        try:
                            chunk = os.read(key.fd, 65536)
                        except (BlockingIOError, InterruptedError):
                            continue
                        if not chunk:
                            selector.unregister(key.fileobj)
                        elif key.fileobj is process.stdout:
                            reader.feed(chunk)
                        else:
                            diagnostic_bytes += len(chunk)
                            if diagnostic_bytes > MAX_CLAUDE_STDERR_BYTES:
                                raise ClaudeStreamError(
                                    "claude diagnostic output exceeded its limit"
                                )
                remaining = deadline.remaining()
                if remaining <= 0:
                    raise subprocess.TimeoutExpired(argv, timeout)
                while (exit_code := peek_exit_code(process)) is None:
                    if self._interrupt_requested.is_set():
                        self._terminate_claude_process(process, graceful=False)
                        exit_code = process.returncode
                        assert exit_code is not None
                        break
                    remaining = deadline.remaining()
                    if remaining <= 0:
                        raise subprocess.TimeoutExpired(argv, timeout)
                    self._interrupt_requested.wait(min(0.05, remaining))
            # A killed stream may end in a partial NDJSON line. A complete
            # terminal or clean process exit must still pass final validation.
            if (
                self._interrupt_requested.is_set()
                and self._claude_stop_process is process
                and exit_code == -signal.SIGKILL
            ):
                reader.validate_interrupted_tail()
                if not reader.terminal_seen:
                    raise ExternalTurnInterrupted("claude turn interrupted by user")
            stdout = reader.finish()
            if deadline.remaining() <= 0:
                raise subprocess.TimeoutExpired(argv, timeout)
            completed = subprocess.CompletedProcess(argv, exit_code, stdout, "")
            return completed
        except subprocess.TimeoutExpired:
            self._terminate_claude_process(process, graceful=True)
            # A deadline does not prove EOF or complete reap/drain. A stop flag
            # must not promote unobserved buffered output into a stopped turn.
            raise ExternalRuntimeError("claude timed out safely") from None
        finally:
            # Kill the owned group even if its leader exited while a descendant
            # retained a pipe. Never leave children after protocol/callback errors.
            try:
                try:
                    self._terminate_claude_process(process, graceful=False)
                finally:
                    for pipe in (process.stdin, process.stdout, process.stderr):
                        if pipe is not None:
                            pipe.close()
            finally:
                with self._process_lock:
                    if self._active_process is process:
                        self._active_process = None
                reader.publish_quota_observations(completed, self._interrupt_requested.is_set())

    def _terminate_claude_process(self, process: subprocess.Popen[str], *, graceful: bool) -> None:
        with self._process_lock:
            if process.returncode is not None:
                if self._claude_unreaped is process:
                    self._claude_unreaped = None
                return
            self._claude_unreaped = process
            running = peek_exit_code(process) is None
            try:
                os.killpg(process.pid, signal.SIGTERM if graceful else signal.SIGKILL)
            except ProcessLookupError:
                pass
            else:
                if not graceful and running and self._interrupt_requested.is_set():
                    self._claude_stop_process = process
            if graceful:
                # Reserve the leader PID until the last group signal. The
                # stop event can shorten this wait without acquiring the lock.
                deadline = time.monotonic() + 5
                while (
                    peek_exit_code(process) is None
                    and time.monotonic() < deadline
                    and not self._interrupt_requested.is_set()
                ):
                    time.sleep(0.01)
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            process.wait(timeout=5)
            self._claude_unreaped = None

    def confirm_owned_claude_exit(self) -> bool:
        """Prove that the last owned Claude turn left no process (ADR 0107).

        Its group was killed and the leader reaped, and the turn's host scope,
        when one was used, is killed again and observed inactive. A false
        result only withholds the owner's Telegram decision.

        Invariant: only ``_terminate_claude_process`` reaps a Claude leader,
        and it signals the whole group before waiting. The run loop observes
        exit with ``WNOWAIT`` and never reaps, so an already reaped leader means
        an earlier group kill and reap completed.
        """
        if self.runtime != "claude":
            return False
        with self._process_lock:
            if self._active_process is not None or self._claude_unreaped is not None:
                return False
        return self._host_scopes.confirm_ended()

    def _usage_recorder(self) -> UsageSummaryCallback:
        """Start a new stream's usage; its reader publishes only after a complete drain."""
        self._turn_usage = None

        def record(summary: dict[str, object]) -> None:
            self._turn_usage = summary

        return record

    def _parse_result(
        self,
        result: subprocess.CompletedProcess[str],
        *,
        session_id: str | None,
        new_session_id: str | None,
        model: str | None,
        antigravity_log: str,
        event_policy: Callable[[dict[str, object]], None] | None = None,
    ) -> ExternalTurnResult:
        """Interpret an exited process separately from its lifecycle and stop."""
        if self.runtime == "claude":
            parsed = parse_claude_stream(
                result.stdout,
                expected_session_id=session_id if session_id is not None else new_session_id,
                requested_model=model,
                returncode=result.returncode,
                event_policy=event_policy,
            )
            usage, self._turn_usage = self._turn_usage, None
            return ExternalTurnResult("claude", parsed.text, parsed.session_id, parsed.model, usage)
        if result.returncode != 0:
            detail = (result.stderr or result.stdout).strip()[:1000]
            if self.runtime == "opencode" and (limit := parse_opencode_limit(detail)):
                raise ProviderLimitError(limit)
            if self.runtime == "antigravity" and (limit := parse_antigravity_limit(detail)):
                raise ProviderLimitError(limit)
            if self.runtime == "antigravity":
                if limit := parse_antigravity_limit(antigravity_log):
                    raise ProviderLimitError(limit)
                if "User location is not supported for the API use" in antigravity_log:
                    raise ProviderUnavailableError(
                        "unsupported_network_location",
                        "Antigravity is unavailable from the computer's current network location.",
                    )
            if self.runtime == "antigravity":
                failure = ExternalRuntimeError("Antigravity returned no verified result")
                if isinstance(result, PrintResult):
                    failure.print_failure = result.failure
                raise failure
            raise ExternalRuntimeError(f"{self.runtime} failed safely: {detail}")
        values = _json_values(result.stdout)
        if not values:
            raise ExternalRuntimeError(f"{self.runtime} returned no structured output")
        provider_session_id: str | None = session_id
        detected_model: str | None = model
        usage: dict[str, object] | None = None
        text_parts: list[str] = []
        for value in values:
            for key in ("session_id", "sessionId", "sessionID", "conversation_id"):
                if isinstance(value.get(key), str):
                    provider_session_id = str(value[key])
            if isinstance(value.get("model"), str):
                detected_model = str(value["model"])
            if self.runtime == "antigravity" and isinstance(result, PrintResult):
                usage = bounded_usage(value.get("usage"))
            for key in ("response", "text", "content"):
                if isinstance(value.get(key), str) and value[key]:
                    text_parts.append(str(value[key]))
            part = value.get("part")
            if isinstance(part, dict) and isinstance(part.get("text"), str):
                text_parts.append(str(part["text"]))
        text = "\n".join(dict.fromkeys(text_parts)).strip()
        if not text:
            raise ExternalRuntimeError(f"{self.runtime} completed without visible text")
        if self.runtime == "antigravity" and usage is None and self._agy_boundary is not None:
            usage = read_transcript_usage(
                self.runtime_home, provider_session_id, self._agy_boundary
            )
        return ExternalTurnResult(self.runtime, text, provider_session_id, detected_model, usage)
