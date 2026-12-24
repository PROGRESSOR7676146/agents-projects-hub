from __future__ import annotations

import json
import re
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from . import artifact_capabilities
from .agent_mail import MailRoute
from .agent_mail_config import AgentMailConfigError, parse_agent_mail
from .claude_catalog import CLAUDE_EFFORTS, parse_claude_catalog
from .claude_permissions_config import ClaudeFilePermissionsConfig, parse_claude_file_permissions
from .codex_permissions import validate_permission_profile_id
from .personal_chats import PersonalChat, parse_chats
from .provider_catalog import ProviderModel
from .worker_identity import MAX_PROVIDER_WORKER_SLOTS

IDENTIFIER = re.compile(r"^[a-z][a-z0-9_-]{0,47}$")
USERNAME = re.compile(r"^[A-Za-z][A-Za-z0-9_]{4,31}$")
SERVICE_UNIT = re.compile(r"^[A-Za-z0-9_.@-]+\.service$")
ACCOUNT_HINT = re.compile(r"^[A-Za-z0-9]{2,8}$")
TELEGRAM_BOT_TOKEN = re.compile(r"^[0-9]{6,12}:[A-Za-z0-9_-]{5,100}$")
# A per-project Claude subscription token variable (ADR 0082).
CLAUDE_PROJECT_TOKEN = re.compile(r"CLAUDE_CODE_OAUTH_TOKEN(?:_[A-Z0-9]{1,16}){1,3}")
SUPPORTED_RUNTIMES = {"codex", "claude", "hermes", "gemini", "antigravity", "opencode", "api"}


class HubConfigError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class ProjectBinding:
    project_id: str
    telegram_chat_id: int | None


@dataclass(frozen=True, slots=True)
class InstallRoute:
    owner_user_id: int
    project_id: str
    telegram_chat_id: int
    telegram_thread_id: int | None


@dataclass(frozen=True, slots=True)
class AgentDefinition:
    agent_id: str
    display_name: str
    telegram_username: str
    runtime: str
    token_file: Path | None
    terminal_enabled: bool
    managed_externally: bool
    default_model: str
    default_effort: str
    executable: str | None = None
    runtime_home: Path | None = None
    service_unit: str | None = None
    model_catalog: tuple[ProviderModel, ...] | None = None
    # Claude only: "cpa" (loopback proxy) or "subscription" (native token, ADR 0082).
    auth_route: str = "cpa"
    # Subscription only: project_id -> environment variable naming that project's
    # fixed account token; other projects use CLAUDE_CODE_OAUTH_TOKEN.
    subscription_token_by_project: tuple[tuple[str, str], ...] = ()
    # Codex/Antigravity: private loopback route file whose model list the menu
    # is checked against (ADR 0120). Absent: the menu is not route-checked.
    catalog_route_environment: Path | None = None
    acp_route_environment: Path | None = None
    acp_executable: Path | None = None
    acp_questions: bool = False


@dataclass(frozen=True, slots=True)
class HubTelegramBot:
    """The optional central Telegram identity, distinct from provider agents."""

    telegram_username: str
    token_file: Path
    # Usernames are display/routing labels.  A remote authority capability
    # additionally needs Telegram's stable numeric bot identity.
    telegram_user_id: int | None = None


@dataclass(frozen=True, slots=True)
class TerminalSettings:
    backend: str
    program: str | None
    wsl_distro: str


@dataclass(frozen=True, slots=True)
class RecoveryPlaneSettings:
    enabled: bool
    hermes_service: str
    tlive_service: str
    hermes_config_path: Path | None
    tlive_config_path: Path | None
    hermes_notify_target: str


@dataclass(frozen=True, slots=True)
class OperationalAlertSettings:
    telegram_chat_id: int | None
    telegram_thread_id: int | None


@dataclass(frozen=True, slots=True)
class AcceptanceActor:
    """A dedicated test user restricted to one forum topic."""

    user_id: int
    telegram_chat_id: int
    telegram_thread_id: int


@dataclass(frozen=True, slots=True)
class ProviderTelemetrySettings:
    quota_cache: Path
    status_state: Path


@dataclass(frozen=True, slots=True)
class ProjectProvisioningSettings:
    enabled: bool
    api_id: int | None
    api_hash_file: Path | None
    session_path: Path | None
    expected_user_id: int | None
    group_about: str


@dataclass(frozen=True, slots=True)
class HubConfig:
    schema_version: int
    owner_user_ids: tuple[int, ...]
    registry_path: Path
    state_path: Path
    codex_socket_path: Path
    manage_codex_server: bool
    terminal: TerminalSettings
    projects: tuple[ProjectBinding, ...]
    agents: tuple[AgentDefinition, ...]
    hub_bot: HubTelegramBot | None = None
    # Kept deliberately small for the compatibility rollout.  The default
    # preserves the synchronous controller used by existing deployments.
    dispatch_mode: str = "inline"
    # Queue execution stays embedded unless an explicitly started provider
    # worker owns it.  This keeps rollback to the established runtime trivial.
    queue_runtime: str = "embedded"
    # Keep the stage-5 controller delivery path unless the standalone sender is
    # explicitly deployed alongside external workers.
    outbox_runtime: str = "controller"
    # External workers are deliberately selected per provider.  This avoids a
    # global runtime switch accidentally stranding providers without a worker.
    external_worker_agent_ids: tuple[str, ...] = ()
    # Global Hub-owned productive capacity across independent canonical roots.
    # One preserves the serialized rollout and remains the safe default.
    max_parallel_roots: int = 1
    topic_worktree_projects: tuple[str, ...] = ()
    # Independent Codex queue processes, each with its own client and state connection.
    codex_worker_count: int = 1
    claude_worker_count: int = 1
    antigravity_worker_count: int = 1
    antigravity_turn_seconds: int = 900
    claude_file_permissions: ClaudeFilePermissionsConfig | None = None
    claude_image_input: bool = False
    claude_stream_input: bool = False
    # Default-off read-only topic status panel (ADR 0110); validated at load.
    topic_panel: bool = False
    attended_install: InstallRoute | None = None
    # Default-off agent mail routes (ADR 0112); empty keeps mail off.
    agent_mail: tuple[MailRoute, ...] = ()
    # Default-off one-tap new session with the previous answer (ADR 0114).
    session_handoff: bool = False
    # The owner may switch tlive off where nothing asks a human through it (ADR 0116).
    tlive_enabled: bool = True
    # The file this configuration was loaded from, for local hand-off commands.
    source_path: Path | None = None
    # Consecutive productive messages with identical routing are collected
    # into one provider turn.  Zero keeps legacy one-message/one-turn behavior.
    message_batch_quiet_ms: int = 0
    message_batch_max_ms: int = 8000
    task_no_progress_seconds: int = 300
    task_tool_no_progress_seconds: int = 1200
    direct_message_project_id: str | None = None
    personal_chats: tuple[PersonalChat, ...] = ()
    recovery_plane: RecoveryPlaneSettings = field(
        default_factory=lambda: RecoveryPlaneSettings(
            False,
            "hermes-gateway.service",
            "tlive.service",
            None,
            None,
            "telegram",
        )
    )
    operational_alerts: OperationalAlertSettings = field(
        default_factory=lambda: OperationalAlertSettings(None, None)
    )
    acceptance_actors: tuple[AcceptanceActor, ...] = ()
    codex_sessions_dir: Path | None = None
    codex_stdio_executable: Path | None = None
    codex_model_provider: str | None = None
    codex_permission_profile: str | None = None
    provider_account_hints: dict[str, tuple[str, ...]] = field(default_factory=dict)
    provider_telemetry: dict[str, ProviderTelemetrySettings] = field(default_factory=dict)
    project_provisioning: ProjectProvisioningSettings = field(
        default_factory=lambda: ProjectProvisioningSettings(
            False,
            None,
            None,
            None,
            None,
            "Private project group managed by Agents Projects Hub",
        )
    )

    def require_agent(self, agent_id: str) -> AgentDefinition:
        for agent in self.agents:
            if agent.agent_id == agent_id:
                return agent
        raise KeyError(f"unknown agent_id: {agent_id}")

    def worker_count_for_agent(self, agent_id: str) -> int:
        if agent_id == "antigravity":
            return self.antigravity_worker_count
        if agent_id == "codex":
            return self.codex_worker_count
        if agent_id == "claude":
            return self.claude_worker_count
        return 1

    @property
    def hub_delivery_hold_recovery_enabled(self) -> bool:
        """Whether this configuration can offer the Hub-only recovery control.

        Per-topic target eligibility and the running Hub ingress identity remain
        separate checks at the command boundary.
        """
        hub_bot_id = self.hub_bot.telegram_user_id if self.hub_bot is not None else None
        return (
            artifact_capabilities.REMOTE_DELIVERY_HOLD_RECOVERY
            and type(hub_bot_id) is int
            and hub_bot_id > 0
            and self.dispatch_mode == "queue"
            and self.queue_runtime == "external"
            and self.outbox_runtime == "external"
        )

    @property
    def hub_uncertain_decision_enabled(self) -> bool:
        """Whether uncertain non-Codex jobs can offer the Hub-bot owner decision (ADR 0107)."""
        hub_bot_id = self.hub_bot.telegram_user_id if self.hub_bot is not None else None
        return (
            artifact_capabilities.REMOTE_UNCERTAIN_DECISION
            and type(hub_bot_id) is int
            and hub_bot_id > 0
            and self.dispatch_mode == "queue"
            and self.queue_runtime == "external"
            and self.outbox_runtime == "external"
        )

    def project_for_chat(self, chat_id: int) -> ProjectBinding:
        for project in self.projects:
            if project.telegram_chat_id == chat_id:
                return project
        raise KeyError(f"unregistered Telegram project group: {chat_id}")

    def is_authorized(self, user_id: int, chat_id: int, thread_id: int) -> bool:
        """Authorize owners globally and acceptance users only in an exact topic."""
        if user_id in self.owner_user_ids:
            return True
        return any(
            actor.user_id == user_id
            and actor.telegram_chat_id == chat_id
            and actor.telegram_thread_id == thread_id
            for actor in self.acceptance_actors
        )


def _object(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise HubConfigError(f"{label} must be an object")
    return value


def _text(data: dict[str, Any], key: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value.strip():
        raise HubConfigError(f"{key} must be a non-empty string")
    return value.strip()


def _absolute_path(value: Any, label: str, *, must_exist: bool) -> Path:
    if not isinstance(value, str) or not value.strip():
        raise HubConfigError(f"{label} must be an absolute path")
    path = Path(value).expanduser()
    if not path.is_absolute():
        raise HubConfigError(f"{label} must be absolute")
    try:
        return path.resolve(strict=must_exist)
    except OSError as exc:
        raise HubConfigError(f"cannot resolve {label}: {exc}") from exc


def _logical_socket_path(value: Any) -> Path:
    if not isinstance(value, str) or not value.strip():
        raise HubConfigError("codex_socket_path must be an absolute path")
    path = Path(value).expanduser()
    if not path.is_absolute():
        raise HubConfigError("codex_socket_path must be absolute")
    # The companion may replace this link on restart. Resolving it here
    # would pin every worker and passive health check to the old daemon.
    return path.absolute()


def _private_token_file(value: Any, agent_id: str, *, validate_secret: bool) -> Path:
    path = _absolute_path(
        value,
        f"token_file for {agent_id}",
        must_exist=validate_secret,
    )
    if not validate_secret:
        # Worker processes need routing metadata but must not read or depend on
        # Telegram credentials. The controller performs the strict validation.
        return path
    read_telegram_token(path, agent_id)
    return path


def read_telegram_token(path: Path, identity: str) -> str:
    """Read one selected Telegram credential after strict local validation."""
    if not path.is_file():
        raise HubConfigError(f"token_file for {identity} is not a file")
    if path.stat().st_mode & 0o077:
        raise HubConfigError(f"token_file for {identity} must have mode 0600")
    try:
        token = path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise HubConfigError(f"cannot read token_file for {identity}: {exc}") from exc
    if TELEGRAM_BOT_TOKEN.fullmatch(token) is None:
        raise HubConfigError(f"token_file for {identity} is malformed")
    return token


# Keys of the retired Codex multi-auth integration (ADR 0047). They are rejected
# before any filesystem or helper access so an old config cannot half-apply.
_RETIRED_KEYS = frozenset(
    {"codex_multi_auth_dir", "codex_multi_auth_executable", "codex_account_hints"}
)


@dataclass(frozen=True, slots=True)
class _CodexTransport:
    manage_codex_server: bool
    codex_model_provider: str | None
    codex_permission_profile: str | None
    codex_stdio_executable: Path | None
    codex_sessions_dir: Path | None


@dataclass(frozen=True, slots=True)
class _RuntimeTopology:
    dispatch_mode: str
    queue_runtime: str
    outbox_runtime: str
    external_worker_agent_ids: tuple[str, ...]
    max_parallel_roots: int
    codex_worker_count: int
    claude_worker_count: int
    antigravity_worker_count: int
    antigravity_turn_seconds: int
    message_batch_quiet_ms: int
    message_batch_max_ms: int


def _task_progress_seconds(root: dict[str, Any], key: str, default: int) -> int:
    value = root.get(key, default)
    if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= 86400:
        raise HubConfigError(f"{key} must be an integer from 1 to 86400")
    return value


def _parse_owners(root: dict[str, Any]) -> list[int]:
    raw_owners = root.get("owner_user_ids")
    if not isinstance(raw_owners, list) or not raw_owners:
        raise HubConfigError("owner_user_ids must be a non-empty array")
    if not all(type(value) is int and value > 0 for value in raw_owners):
        raise HubConfigError("owner_user_ids must contain positive integers")
    if len(set(raw_owners)) != len(raw_owners):
        raise HubConfigError("owner_user_ids contains duplicates")
    return raw_owners


def _parse_acceptance_actors(root: dict[str, Any], raw_owners: list[int]) -> list[AcceptanceActor]:
    raw_acceptance_actors = root.get("acceptance_actors", [])
    if not isinstance(raw_acceptance_actors, list):
        raise HubConfigError("acceptance_actors must be an array")
    acceptance_actors: list[AcceptanceActor] = []
    acceptance_user_ids: set[int] = set()
    for index, value in enumerate(raw_acceptance_actors):
        actor = _object(value, f"acceptance_actors[{index}]")
        user_id = actor.get("user_id")
        chat_id = actor.get("telegram_chat_id")
        thread_id = actor.get("telegram_thread_id")
        if not isinstance(user_id, int) or user_id <= 0:
            raise HubConfigError(f"acceptance_actors[{index}].user_id must be positive")
        if not isinstance(chat_id, int) or chat_id >= 0:
            raise HubConfigError(
                f"acceptance_actors[{index}].telegram_chat_id must be a negative group id"
            )
        if not isinstance(thread_id, int) or thread_id <= 0:
            raise HubConfigError(f"acceptance_actors[{index}].telegram_thread_id must be positive")
        if user_id in acceptance_user_ids or user_id in raw_owners:
            raise HubConfigError("acceptance_actors must use distinct non-owner user IDs")
        acceptance_user_ids.add(user_id)
        acceptance_actors.append(AcceptanceActor(user_id, chat_id, thread_id))
    return acceptance_actors


def _parse_codex_transport(root: dict[str, Any]) -> _CodexTransport:
    try:
        permission_profile = validate_permission_profile_id(root.get("codex_permission_profile"))
    except ValueError as error:
        raise HubConfigError(str(error)) from None
    manage_codex_server = root.get("manage_codex_server", False)
    if not isinstance(manage_codex_server, bool):
        raise HubConfigError("manage_codex_server must be boolean")
    codex_model_provider = root.get("codex_model_provider")
    if codex_model_provider is not None and (
        not isinstance(codex_model_provider, str)
        or re.fullmatch(r"[A-Za-z0-9_-]{1,64}", codex_model_provider) is None
    ):
        raise HubConfigError("codex_model_provider must be a bounded provider identifier")
    stdio_executable_value = root.get("codex_stdio_executable")
    codex_stdio_executable = None
    if stdio_executable_value is not None:
        codex_stdio_executable = _absolute_path(
            stdio_executable_value, "codex_stdio_executable", must_exist=True
        )
        if not codex_stdio_executable.is_file() or not (
            codex_stdio_executable.stat().st_mode & 0o111
        ):
            raise HubConfigError("codex_stdio_executable must be executable")
        if manage_codex_server:
            raise HubConfigError(
                "manage_codex_server and codex_stdio_executable are mutually exclusive"
            )
    sessions_dir_value = root.get("codex_sessions_dir")
    codex_sessions_dir = None
    if sessions_dir_value is not None:
        codex_sessions_dir = _absolute_path(
            sessions_dir_value, "codex_sessions_dir", must_exist=True
        )
        if not codex_sessions_dir.is_dir():
            raise HubConfigError("codex_sessions_dir must be a directory")
    return _CodexTransport(
        manage_codex_server=manage_codex_server,
        codex_model_provider=codex_model_provider,
        codex_permission_profile=permission_profile,
        codex_stdio_executable=codex_stdio_executable,
        codex_sessions_dir=codex_sessions_dir,
    )


def _parse_terminal(root: dict[str, Any]) -> TerminalSettings:
    terminal_data = _object(root.get("terminal", {}), "terminal")
    terminal_backend = terminal_data.get("backend", "auto")
    if terminal_backend not in {"auto", "wsl", "linux", "macos", "tmux-only"}:
        raise HubConfigError("terminal.backend is unsupported")
    terminal_program = terminal_data.get("program")
    if terminal_program is not None and (
        not isinstance(terminal_program, str) or not terminal_program.strip()
    ):
        raise HubConfigError("terminal.program must be a non-empty string")
    wsl_distro = terminal_data.get("wsl_distro", "Ubuntu")
    if not isinstance(wsl_distro, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", wsl_distro):
        raise HubConfigError("terminal.wsl_distro is invalid")
    return TerminalSettings(
        backend=terminal_backend,
        program=terminal_program.strip() if terminal_program else None,
        wsl_distro=wsl_distro,
    )


def _parse_tlive_enabled(root: dict[str, Any], codex_permission_profile: str | None) -> bool:
    """The owner's tlive switch (ADR 0116); off only where no Codex work asks a human."""
    tlive_enabled = root.get("tlive_enabled", True)
    if not isinstance(tlive_enabled, bool):
        raise HubConfigError("tlive_enabled must be boolean")
    if not tlive_enabled and codex_permission_profile != "full":
        # Every other Codex profile can ask a human through tlive.
        raise HubConfigError("tlive_enabled false requires codex_permission_profile full")
    return tlive_enabled


def _refuse_confined_claude_without_tlive(
    tlive_enabled: bool, claude_file_permissions: ClaudeFilePermissionsConfig | None
) -> None:
    """Confined Claude profiles take human permission receipts through tlive."""
    if (
        not tlive_enabled
        and claude_file_permissions is not None
        and claude_file_permissions.profile != "host"
    ):
        raise HubConfigError(
            "tlive_enabled false refuses a confined claude_file_permissions profile"
        )


def _parse_recovery_plane(root: dict[str, Any], *, tlive_enabled: bool) -> RecoveryPlaneSettings:
    recovery_data = _object(root.get("recovery_plane", {}), "recovery_plane")
    recovery_enabled = recovery_data.get("enabled", False)
    if not isinstance(recovery_enabled, bool):
        raise HubConfigError("recovery_plane.enabled must be boolean")
    hermes_service = recovery_data.get("hermes_service", "hermes-gateway.service")
    tlive_service = recovery_data.get("tlive_service", "tlive.service")
    hermes_notify_target = recovery_data.get("hermes_notify_target", "telegram")
    for label, value in (
        ("hermes_service", hermes_service),
        ("tlive_service", tlive_service),
    ):
        if not isinstance(value, str) or not SERVICE_UNIT.fullmatch(value):
            raise HubConfigError(f"recovery_plane.{label} is invalid")
    if not isinstance(hermes_notify_target, str) or not re.fullmatch(
        r"telegram(?::(-?\d+)(?::\d+)?)?", hermes_notify_target
    ):
        raise HubConfigError("recovery_plane.hermes_notify_target is invalid")
    hermes_config_path = None
    tlive_config_path = None
    if recovery_enabled:
        hermes_config_path = _absolute_path(
            recovery_data.get("hermes_config_path"),
            "recovery_plane.hermes_config_path",
            must_exist=True,
        )
    if recovery_enabled and tlive_enabled:
        # Switched off, the path stays dormant for switching back: never read (ADR 0116).
        tlive_config_path = _absolute_path(
            recovery_data.get("tlive_config_path"),
            "recovery_plane.tlive_config_path",
            must_exist=True,
        )
    return RecoveryPlaneSettings(
        enabled=recovery_enabled,
        hermes_service=hermes_service,
        tlive_service=tlive_service,
        hermes_config_path=hermes_config_path,
        tlive_config_path=tlive_config_path,
        hermes_notify_target=hermes_notify_target,
    )


def _parse_projects(
    root: dict[str, Any],
    *,
    allow_unbound: bool,
    acceptance_actors: list[AcceptanceActor],
) -> list[ProjectBinding]:
    raw_projects = root.get("projects")
    if not isinstance(raw_projects, list) or not raw_projects:
        raise HubConfigError("projects must be a non-empty array")
    projects: list[ProjectBinding] = []
    project_ids: set[str] = set()
    chat_ids: set[int] = set()
    for index, item in enumerate(raw_projects):
        data = _object(item, f"projects[{index}]")
        project_id = _text(data, "project_id")
        if not IDENTIFIER.fullmatch(project_id) or project_id in project_ids:
            raise HubConfigError(f"invalid or duplicate project_id: {project_id}")
        chat_id = data.get("telegram_chat_id")
        if chat_id is None:
            if not allow_unbound:
                raise HubConfigError(f"project {project_id} has an unbound Telegram group")
        elif (
            not isinstance(chat_id, int)
            or not str(chat_id).startswith("-100")
            or chat_id in chat_ids
        ):
            raise HubConfigError(f"invalid or duplicate telegram_chat_id for {project_id}")
        project_ids.add(project_id)
        if chat_id is not None:
            chat_ids.add(chat_id)
        projects.append(ProjectBinding(project_id, chat_id))
    for actor in acceptance_actors:
        if actor.telegram_chat_id not in chat_ids:
            raise HubConfigError("acceptance_actors must reference a configured project group")
    return projects


def _install_route(
    root: dict[str, Any],
    projects: list[ProjectBinding],
    owners: list[int],
    bot: HubTelegramBot | None,
    topology: Any,
) -> InstallRoute | None:
    if "attended_install" not in root:
        return None
    data = _object(root["attended_install"], "attended_install")
    pins = {"owner_user_id", "project_id", "telegram_chat_id"}
    if set(data) == pins | {"request_topics"} and data["request_topics"] is True:
        data = {**{key: data[key] for key in pins}, "telegram_thread_id": None}
    elif (
        set(data) != pins | {"telegram_thread_id"}
        or type(data["telegram_thread_id"]) is not int
        or data["telegram_thread_id"] <= 1
    ):
        raise HubConfigError("attended_install requires one explicit local route")
    route = InstallRoute(**data)
    if (
        type(route.owner_user_id) is not int
        or route.owner_user_id not in owners
        or type(route.telegram_chat_id) is not int
        or route.telegram_chat_id >= 0
        or ProjectBinding(route.project_id, route.telegram_chat_id) not in projects
    ):
        raise HubConfigError("attended_install requires a configured owner and bound project topic")
    _require_hub_queue("attended_install", bot, topology)
    return route


def _parse_operational_alerts(
    root: dict[str, Any], projects: list[ProjectBinding]
) -> OperationalAlertSettings:
    alerts_data = _object(root.get("operational_alerts", {}), "operational_alerts")
    alerts_project_id = alerts_data.get("project_id")
    alerts_thread_id = alerts_data.get("telegram_thread_id")
    alerts_chat_id: int | None = None
    if alerts_project_id is not None or alerts_thread_id is not None:
        if alerts_project_id != "hub":
            raise HubConfigError("operational_alerts.project_id must be hub")
        if not isinstance(alerts_project_id, str) or not IDENTIFIER.fullmatch(alerts_project_id):
            raise HubConfigError("operational_alerts.project_id is invalid")
        matching_projects = [item for item in projects if item.project_id == alerts_project_id]
        if len(matching_projects) != 1 or matching_projects[0].telegram_chat_id is None:
            raise HubConfigError("operational_alerts.project_id is not a bound project")
        if not isinstance(alerts_thread_id, int) or alerts_thread_id <= 1:
            raise HubConfigError("operational_alerts.telegram_thread_id is invalid")
        alerts_chat_id = matching_projects[0].telegram_chat_id
    return OperationalAlertSettings(alerts_chat_id, alerts_thread_id)


def _parse_agent(
    index: int,
    item: object,
    *,
    agent_ids: set[str],
    usernames: set[str],
    validate_telegram_secrets: bool,
    controller_ingress_only: bool,
    provider_ingress_agent_id: str | None,
    hub_bot_configured: bool,
) -> AgentDefinition:
    data = _object(item, f"agents[{index}]")
    if "token" in data:
        raise HubConfigError("inline token fields are forbidden; use token_file")
    agent_id = _text(data, "agent_id")
    display_name = _text(data, "display_name")
    username = _text(data, "telegram_username").removeprefix("@")
    runtime = _text(data, "runtime")
    if not IDENTIFIER.fullmatch(agent_id) or agent_id in agent_ids:
        raise HubConfigError(f"invalid or duplicate agent_id: {agent_id}")
    if not USERNAME.fullmatch(username) or username.casefold() in usernames:
        raise HubConfigError(f"invalid or duplicate telegram_username: {username}")
    if not username.casefold().endswith("bot"):
        raise HubConfigError(f"telegram_username for {agent_id} must end in bot")
    if runtime not in SUPPORTED_RUNTIMES:
        raise HubConfigError(f"unsupported runtime for {agent_id}: {runtime}")
    managed_externally = data.get("managed_externally", False)
    terminal_enabled = data.get("terminal_enabled", False)
    if not isinstance(managed_externally, bool) or not isinstance(terminal_enabled, bool):
        raise HubConfigError(f"boolean agent flags are invalid for {agent_id}")
    if agent_id == "codex" and managed_externally:
        raise HubConfigError(
            "codex cannot be managed_externally; it is the Controller's primary provider"
        )
    token_file = None
    validate_agent_secret = validate_telegram_secrets and (
        (not controller_ingress_only and provider_ingress_agent_id is None)
        or (controller_ingress_only and not hub_bot_configured and agent_id == "codex")
        or agent_id == provider_ingress_agent_id
    )
    if not managed_externally:
        token_file = _private_token_file(
            data.get("token_file"),
            agent_id,
            validate_secret=validate_agent_secret,
        )
    elif data.get("token_file") is not None:
        token_file = _private_token_file(
            data.get("token_file"),
            agent_id,
            validate_secret=validate_agent_secret,
        )
    agent_ids.add(agent_id)
    usernames.add(username.casefold())
    default_model = data.get("default_model", "gpt-5.6-sol" if runtime == "codex" else "unknown")
    default_effort = data.get("default_effort", "high")
    if not isinstance(default_model, str) or not default_model.strip():
        raise HubConfigError(f"default_model is invalid for {agent_id}")
    if runtime == "claude" and (agent_id != "claude" or default_model == "unknown"):
        raise HubConfigError("claude runtime requires agent_id claude and an explicit model")
    if default_effort not in {
        "none",
        "minimal",
        "low",
        "medium",
        "high",
        "xhigh",
        "max",
        "ultra",
    }:
        raise HubConfigError(f"default_effort is invalid for {agent_id}")
    if runtime == "claude" and default_effort not in CLAUDE_EFFORTS:
        raise HubConfigError(f"default_effort is invalid for {agent_id}")
    model_catalog = None
    if "model_catalog" in data:
        if runtime != "claude":
            raise HubConfigError("model_catalog is supported only for Claude")
        try:
            model_catalog = parse_claude_catalog(
                data["model_catalog"],
                default_model=default_model.strip(),
                default_effort=default_effort,
            )
        except ValueError as exc:
            raise HubConfigError(str(exc)) from None
    auth_route = data.get("auth_route", "cpa")
    if "auth_route" in data and runtime != "claude":
        raise HubConfigError(f"auth_route is supported only for Claude, not {agent_id}")
    if not isinstance(auth_route, str) or auth_route not in {"cpa", "subscription"}:
        raise HubConfigError(f"auth_route is invalid for {agent_id}")
    token_map = data.get("subscription_token_by_project", {})
    if "subscription_token_by_project" in data and auth_route != "subscription":
        raise HubConfigError(
            f"subscription_token_by_project requires the subscription route for {agent_id}"
        )
    if (
        not isinstance(token_map, dict)
        or not all(
            isinstance(project_id, str)
            and IDENTIFIER.fullmatch(project_id)
            and isinstance(name, str)
            and CLAUDE_PROJECT_TOKEN.fullmatch(name)
            for project_id, name in token_map.items()
        )
        or len(set(token_map.values())) != len(token_map)
    ):
        raise HubConfigError(f"subscription_token_by_project is invalid for {agent_id}")
    executable = data.get("executable")
    if executable is not None and (not isinstance(executable, str) or not executable.strip()):
        raise HubConfigError(f"executable is invalid for {agent_id}")
    runtime_home_value = data.get("runtime_home")
    runtime_home = None
    if runtime_home_value is not None:
        runtime_home = _absolute_path(
            runtime_home_value, f"runtime_home for {agent_id}", must_exist=True
        )
        if not runtime_home.is_dir():
            raise HubConfigError(f"runtime_home for {agent_id} is not a directory")
        if runtime_home.stat().st_mode & 0o077:
            raise HubConfigError(f"runtime_home for {agent_id} must have mode 0700")
    catalog_route_value = data.get("catalog_route_environment")
    catalog_route_environment = None
    if catalog_route_value is not None:
        if runtime not in {"codex", "antigravity"}:
            raise HubConfigError(
                f"catalog_route_environment is supported only for Codex and Antigravity, "
                f"not {agent_id}"
            )
        # Read on every check: a missing or unsafe file means "route unknown".
        catalog_route_environment = _absolute_path(
            catalog_route_value, f"catalog_route_environment for {agent_id}", must_exist=False
        )
    acp_route = acp_binary = None
    if "acp_route_environment" in data or "acp_executable" in data:
        if runtime != "antigravity" or not runtime_home:
            raise HubConfigError("ACP requires Antigravity and a private runtime_home")
        acp_route = _absolute_path(
            data.get("acp_route_environment"), "acp_route_environment", must_exist=False
        )
        acp_binary = _absolute_path(data.get("acp_executable"), "acp_executable", must_exist=False)
        if catalog_route_environment and catalog_route_environment != acp_route:
            raise HubConfigError("ACP and catalog must use the same local route")
    questions = data.get("acp_questions", False)
    if type(questions) is not bool or (questions and not (acp_binary and hub_bot_configured)):
        raise HubConfigError("acp_questions requires ACP and a configured Hub bot")
    service_unit = data.get("service_unit")
    if service_unit is not None and (
        not isinstance(service_unit, str) or not SERVICE_UNIT.fullmatch(service_unit)
    ):
        raise HubConfigError(f"service_unit is invalid for {agent_id}")
    return AgentDefinition(
        agent_id=agent_id,
        display_name=display_name,
        telegram_username=username,
        runtime=runtime,
        token_file=token_file,
        terminal_enabled=terminal_enabled,
        managed_externally=managed_externally,
        default_model=default_model.strip(),
        default_effort=default_effort,
        executable=executable.strip() if executable else None,
        runtime_home=runtime_home,
        service_unit=service_unit,
        model_catalog=model_catalog,
        auth_route=auth_route,
        subscription_token_by_project=tuple(sorted(token_map.items())),
        catalog_route_environment=catalog_route_environment,
        acp_route_environment=acp_route,
        acp_executable=acp_binary,
        acp_questions=questions,
    )


def _parse_agents(
    root: dict[str, Any],
    *,
    validate_telegram_secrets: bool,
    controller_ingress_only: bool,
    provider_ingress_agent_id: str | None,
) -> list[AgentDefinition]:
    raw_agents = root.get("agents")
    if not isinstance(raw_agents, list) or not raw_agents:
        raise HubConfigError("agents must be a non-empty array")
    agents: list[AgentDefinition] = []
    agent_ids: set[str] = set()
    usernames: set[str] = set()
    for index, item in enumerate(raw_agents):
        agents.append(
            _parse_agent(
                index,
                item,
                agent_ids=agent_ids,
                usernames=usernames,
                validate_telegram_secrets=validate_telegram_secrets,
                controller_ingress_only=controller_ingress_only,
                provider_ingress_agent_id=provider_ingress_agent_id,
                hub_bot_configured=root.get("hub_bot") is not None,
            )
        )

    local_token_files: set[Path] = set()
    for agent in agents:
        if agent.managed_externally or agent.token_file is None:
            continue
        if agent.token_file in local_token_files:
            raise HubConfigError("locally managed agents must use distinct token_file paths")
        local_token_files.add(agent.token_file)
    return agents


def _parse_provider_account_hints(
    root: dict[str, Any], agents: list[AgentDefinition]
) -> dict[str, tuple[str, ...]]:
    agent_ids = {agent.agent_id for agent in agents}
    raw_provider_hints = root.get("provider_account_hints", {})
    if not isinstance(raw_provider_hints, dict):
        raise HubConfigError("provider_account_hints must be an object")
    provider_account_hints: dict[str, tuple[str, ...]] = {}
    for agent_id, raw_hints in raw_provider_hints.items():
        if agent_id not in agent_ids:
            raise HubConfigError("provider_account_hints references an unknown agent")
        if any(agent.agent_id == agent_id and agent.runtime == "codex" for agent in agents):
            raise HubConfigError(
                "provider_account_hints cannot list a Codex agent: "
                "Codex has no account list (ADR 0047)"
            )
        if not isinstance(raw_hints, list) or not raw_hints:
            raise HubConfigError("provider_account_hints values must be non-empty arrays")
        if len(raw_hints) > 16:
            raise HubConfigError("provider_account_hints supports at most 16 prefixes per provider")
        if not all(isinstance(hint, str) and ACCOUNT_HINT.fullmatch(hint) for hint in raw_hints):
            raise HubConfigError("provider_account_hints must contain masked prefixes only")
        if len(set(raw_hints)) != len(raw_hints):
            raise HubConfigError("provider_account_hints contains duplicate prefixes")
        provider_account_hints[str(agent_id)] = tuple(raw_hints)
    return provider_account_hints


def _parse_provider_telemetry(
    root: dict[str, Any], agents: list[AgentDefinition]
) -> dict[str, ProviderTelemetrySettings]:
    raw_provider_telemetry = root.get("provider_telemetry", {})
    if not isinstance(raw_provider_telemetry, dict):
        raise HubConfigError("provider_telemetry must be an object")
    provider_telemetry: dict[str, ProviderTelemetrySettings] = {}
    for agent_id, raw_settings in raw_provider_telemetry.items():
        agent = next((item for item in agents if item.agent_id == agent_id), None)
        if agent is None or agent.runtime != "antigravity":
            raise HubConfigError("provider_telemetry requires a configured Antigravity agent")
        settings = _object(raw_settings, f"provider_telemetry.{agent_id}")
        quota_cache = _absolute_path(
            settings.get("quota_cache"),
            f"provider_telemetry.{agent_id}.quota_cache",
            must_exist=True,
        )
        status_state = _absolute_path(
            settings.get("status_state"),
            f"provider_telemetry.{agent_id}.status_state",
            must_exist=True,
        )
        for telemetry_file in (quota_cache, status_state):
            if not telemetry_file.is_file() or telemetry_file.stat().st_mode & 0o077:
                raise HubConfigError("provider telemetry files must have mode 0600")
        provider_telemetry[str(agent_id)] = ProviderTelemetrySettings(
            quota_cache=quota_cache,
            status_state=status_state,
        )
    return provider_telemetry


def _parse_hub_bot(
    raw_hub_bot: object, agents: list[AgentDefinition], *, validate_secret: bool
) -> HubTelegramBot | None:
    usernames = {agent.telegram_username.casefold() for agent in agents}
    hub_bot = None
    if raw_hub_bot is not None:
        hub_data = _object(raw_hub_bot, "hub_bot")
        if "token" in hub_data:
            raise HubConfigError("inline token fields are forbidden; use token_file")
        hub_username = _text(hub_data, "telegram_username").removeprefix("@")
        if not USERNAME.fullmatch(hub_username):
            raise HubConfigError("invalid hub_bot.telegram_username")
        if not hub_username.casefold().endswith("bot"):
            raise HubConfigError("hub_bot.telegram_username must end in bot")
        if hub_username.casefold() in usernames:
            raise HubConfigError("hub_bot.telegram_username duplicates an agent")
        hub_bot = HubTelegramBot(
            telegram_username=hub_username,
            token_file=_private_token_file(
                hub_data.get("token_file"),
                "hub_bot",
                validate_secret=validate_secret,
            ),
            telegram_user_id=(
                hub_data.get("telegram_user_id")
                if type(hub_data.get("telegram_user_id")) is int
                and hub_data["telegram_user_id"] > 0
                else None
            ),
        )
        if "telegram_user_id" in hub_data and hub_bot.telegram_user_id is None:
            raise HubConfigError("hub_bot.telegram_user_id must be a positive integer")
        if any(agent.token_file == hub_bot.token_file for agent in agents):
            raise HubConfigError("hub_bot.token_file duplicates an agent token_file")
    return hub_bot


def _parse_runtime_topology(
    root: dict[str, Any],
    agents: list[AgentDefinition],
    *,
    hub_bot: HubTelegramBot | None,
    manage_codex_server: bool,
) -> _RuntimeTopology:
    dispatch_mode = root.get("dispatch_mode", "inline")
    if dispatch_mode not in {"inline", "queue"}:
        raise HubConfigError("dispatch_mode must be inline or queue")
    queue_runtime = root.get("queue_runtime", "embedded")
    if queue_runtime not in {"embedded", "external"}:
        raise HubConfigError("queue_runtime must be embedded or external")
    if dispatch_mode != "queue" and queue_runtime != "embedded":
        raise HubConfigError("queue_runtime external requires dispatch_mode queue")
    outbox_runtime = root.get("outbox_runtime", "controller")
    if outbox_runtime not in {"controller", "external"}:
        raise HubConfigError("outbox_runtime must be controller or external")
    if outbox_runtime == "external" and (dispatch_mode != "queue" or queue_runtime != "external"):
        raise HubConfigError("outbox_runtime external requires external queue runtime")
    if hub_bot is not None and (
        dispatch_mode != "queue" or queue_runtime != "external" or outbox_runtime != "external"
    ):
        raise HubConfigError(
            "hub_bot requires queue dispatch with external workers and external outbox"
        )
    raw_external_workers = root.get("external_worker_agent_ids")
    if raw_external_workers is None:
        # Compatibility with the first external-worker rollout: external queue
        # mode isolated Codex and kept every other provider embedded.
        external_worker_agent_ids = ("codex",) if queue_runtime == "external" else ()
    else:
        if not isinstance(raw_external_workers, list):
            raise HubConfigError("external_worker_agent_ids must be an array")
        if queue_runtime != "external":
            raise HubConfigError("external_worker_agent_ids requires queue_runtime external")
        external_worker_agent_ids = tuple(raw_external_workers)
        if not external_worker_agent_ids or not all(
            isinstance(agent_id, str) for agent_id in external_worker_agent_ids
        ):
            raise HubConfigError("external_worker_agent_ids must be a non-empty string array")
        if len(set(external_worker_agent_ids)) != len(external_worker_agent_ids):
            raise HubConfigError("external_worker_agent_ids contains duplicates")
    configured_agents = {agent.agent_id: agent for agent in agents}
    for agent_id in external_worker_agent_ids:
        agent = configured_agents.get(agent_id)
        if agent is None:
            raise HubConfigError(f"external worker references unknown agent_id: {agent_id}")
        if agent.runtime not in {"codex", "claude", "opencode", "antigravity"}:
            raise HubConfigError(
                f"external worker agent {agent_id} must use a supported local runtime"
            )
        if agent.managed_externally:
            raise HubConfigError(f"external worker agent {agent_id} must be locally managed")
    if any(agent.runtime == "claude" and not agent.managed_externally for agent in agents):
        if queue_runtime != "external" or dispatch_mode != "queue":
            raise HubConfigError("claude runtime requires external queue mode")
        if not any(
            agent.agent_id in external_worker_agent_ids
            for agent in agents
            if agent.runtime == "claude" and not agent.managed_externally
        ):
            raise HubConfigError("claude runtime requires an external worker")
    max_parallel_roots = root.get("max_parallel_roots", 1)
    if (
        not isinstance(max_parallel_roots, int)
        or isinstance(max_parallel_roots, bool)
        or not 1 <= max_parallel_roots <= 16
    ):
        raise HubConfigError("max_parallel_roots must be an integer from 1 to 16")
    if max_parallel_roots > 1 and queue_runtime != "external":
        raise HubConfigError("max_parallel_roots above 1 requires queue_runtime external")

    def worker_count(agent: str) -> int:
        key = f"{agent}_worker_count"
        count = root.get(key, 1)
        if type(count) is not int or not 1 <= count <= MAX_PROVIDER_WORKER_SLOTS:
            raise HubConfigError(f"{key} must be an integer from 1 to 16")
        if count > 1:
            if queue_runtime != "external" or dispatch_mode != "queue":
                raise HubConfigError(f"{key} above 1 requires external queue runtime")
            if agent not in external_worker_agent_ids:
                raise HubConfigError(f"{key} above 1 requires a {agent} external worker")
            if configured_agents[agent].runtime != agent:
                raise HubConfigError(f"{key} requires {agent} agent runtime")
        return count

    codex_worker_count = worker_count("codex")
    if codex_worker_count > 1 and manage_codex_server:
        raise HubConfigError("codex_worker_count above 1 requires manage_codex_server false")
    turn_seconds = root.get("antigravity_turn_seconds", 900)
    if type(turn_seconds) is not int or not 1 <= turn_seconds <= 21600:
        raise HubConfigError("antigravity_turn_seconds must be an integer from 1 to 21600")
    message_batch_quiet_ms = root.get("message_batch_quiet_ms", 0)
    message_batch_max_ms = root.get("message_batch_max_ms", 8000)
    if (
        not isinstance(message_batch_quiet_ms, int)
        or isinstance(message_batch_quiet_ms, bool)
        or not 0 <= message_batch_quiet_ms <= 5000
    ):
        raise HubConfigError("message_batch_quiet_ms must be an integer from 0 to 5000")
    if (
        not isinstance(message_batch_max_ms, int)
        or isinstance(message_batch_max_ms, bool)
        or not 1000 <= message_batch_max_ms <= 30000
    ):
        raise HubConfigError("message_batch_max_ms must be an integer from 1000 to 30000")
    if message_batch_quiet_ms > message_batch_max_ms:
        raise HubConfigError("message_batch_quiet_ms must not exceed message_batch_max_ms")
    if hub_bot is not None:
        unsupported_local = sorted(
            agent.agent_id
            for agent in agents
            if not agent.managed_externally
            and agent.runtime not in {"codex", "claude", "opencode", "antigravity"}
        )
        if unsupported_local:
            raise HubConfigError(
                "hub_bot does not support an in-controller or unisolated local runtime for "
                f"agent: {unsupported_local[0]}"
            )
        required_workers = {agent.agent_id for agent in agents if not agent.managed_externally}
        missing_workers = sorted(required_workers.difference(external_worker_agent_ids))
        if missing_workers:
            raise HubConfigError(
                f"hub_bot requires an isolated external worker for agent: {missing_workers[0]}"
            )
    return _RuntimeTopology(
        dispatch_mode=dispatch_mode,
        queue_runtime=queue_runtime,
        outbox_runtime=outbox_runtime,
        external_worker_agent_ids=external_worker_agent_ids,
        max_parallel_roots=max_parallel_roots,
        codex_worker_count=codex_worker_count,
        claude_worker_count=worker_count("claude"),
        antigravity_worker_count=worker_count("antigravity"),
        antigravity_turn_seconds=turn_seconds,
        message_batch_quiet_ms=message_batch_quiet_ms,
        message_batch_max_ms=message_batch_max_ms,
    )


def _parse_project_provisioning(
    root: dict[str, Any],
    *,
    hub_bot: HubTelegramBot | None,
    raw_owners: list[int],
    validate_secret: bool,
) -> ProjectProvisioningSettings:
    provisioning_data = _object(root.get("project_provisioning", {}), "project_provisioning")
    provisioning_enabled = provisioning_data.get("enabled", False)
    if not isinstance(provisioning_enabled, bool):
        raise HubConfigError("project_provisioning.enabled must be boolean")
    provisioning_api_id: int | None = None
    provisioning_api_hash_file: Path | None = None
    provisioning_session_path: Path | None = None
    provisioning_expected_user_id: int | None = None
    provisioning_about = provisioning_data.get(
        "group_about", "Private project group managed by Agents Projects Hub"
    )
    if not isinstance(provisioning_about, str) or not 1 <= len(provisioning_about.strip()) <= 255:
        raise HubConfigError("project_provisioning.group_about must contain 1-255 characters")
    if "api_hash" in provisioning_data:
        raise HubConfigError("project_provisioning.api_hash is forbidden; use api_hash_file")
    if provisioning_enabled:
        if hub_bot is None:
            raise HubConfigError("project_provisioning requires hub_bot")
        provisioning_api_id = provisioning_data.get("api_id")
        if (
            not isinstance(provisioning_api_id, int)
            or isinstance(provisioning_api_id, bool)
            or provisioning_api_id <= 0
        ):
            raise HubConfigError("project_provisioning.api_id must be a positive integer")
        provisioning_expected_user_id = provisioning_data.get("expected_user_id")
        if provisioning_expected_user_id is not None and (
            not isinstance(provisioning_expected_user_id, int)
            or isinstance(provisioning_expected_user_id, bool)
            or provisioning_expected_user_id <= 0
        ):
            raise HubConfigError("project_provisioning.expected_user_id must be positive")
        if (
            provisioning_expected_user_id is not None
            and provisioning_expected_user_id not in raw_owners
        ):
            raise HubConfigError("project_provisioning.expected_user_id must be an owner")
        provisioning_api_hash_file = _absolute_path(
            provisioning_data.get("api_hash_file"),
            "project_provisioning.api_hash_file",
            must_exist=validate_secret,
        )
        if validate_secret:
            if (
                not provisioning_api_hash_file.is_file()
                or provisioning_api_hash_file.stat().st_mode & 0o077
            ):
                raise HubConfigError("project_provisioning.api_hash_file must have mode 0600")
            try:
                api_hash = provisioning_api_hash_file.read_text(encoding="utf-8").strip()
            except OSError as exc:
                raise HubConfigError("cannot read project_provisioning.api_hash_file") from exc
            if re.fullmatch(r"[0-9a-fA-F]{32}", api_hash) is None:
                raise HubConfigError("project_provisioning.api_hash_file is malformed")
        provisioning_session_path = _absolute_path(
            provisioning_data.get("session_path"),
            "project_provisioning.session_path",
            must_exist=False,
        )
        if provisioning_session_path.suffix != ".session":
            raise HubConfigError("project_provisioning.session_path must end in .session")
        if validate_secret:
            if not provisioning_session_path.parent.is_dir():
                raise HubConfigError("project_provisioning.session_path parent must exist")
            if provisioning_session_path.parent.stat().st_mode & 0o077:
                raise HubConfigError("project_provisioning.session_path parent must be private")
            if provisioning_session_path.exists() and (
                not provisioning_session_path.is_file()
                or provisioning_session_path.stat().st_mode & 0o077
            ):
                raise HubConfigError("project_provisioning.session_path must have mode 0600")
    return ProjectProvisioningSettings(
        provisioning_enabled,
        provisioning_api_id,
        provisioning_api_hash_file,
        provisioning_session_path,
        provisioning_expected_user_id,
        provisioning_about.strip(),
    )


def claude_image_input_supported(
    permissions: ClaudeFilePermissionsConfig | None, stream_input: bool
) -> bool:
    """Images use the tools-disabled runner, or the host profile's streamed channel.

    Configuration and the worker share this rule so they cannot disagree.
    """
    if permissions is None and not stream_input:
        return True
    return permissions is not None and permissions.profile == "host" and stream_input


def _hub_bot_queue_flag(
    root: dict[str, Any], key: str, hub_bot: HubTelegramBot | None, topology: Any
) -> bool:
    """A default-off owner feature that the Hub bot serves through the external queue."""
    value = root.get(key, False)
    if type(value) is not bool:
        raise HubConfigError(f"{key} must be a boolean")
    if value:
        _require_hub_queue(key, hub_bot, topology)
    return value


def _require_hub_queue(key: str, hub_bot: HubTelegramBot | None, topology: Any) -> None:
    if (
        hub_bot is None
        or hub_bot.telegram_user_id is None
        or topology.dispatch_mode != "queue"
        or topology.queue_runtime != "external"
        or topology.outbox_runtime != "external"
    ):
        raise HubConfigError(f"{key} requires the Hub bot and the external queue and outbox")


def _topic_projects(root: dict[str, Any], runtime: str) -> tuple[str, ...]:
    # Onboarded project bindings live in SQLite. Resolve both kinds again at admission.
    values = root.get("topic_worktree_projects", [])
    if (
        not isinstance(values, list)
        or any(not isinstance(v, str) or not IDENTIFIER.fullmatch(v) for v in values)
        or len(set(values)) != len(values)
        or (values and runtime != "external")
    ):
        raise HubConfigError(
            "topic_worktree_projects requires unique project IDs and an external queue"
        )
    return tuple(values)


def load_hub_config(
    path: Path,
    *,
    allow_unbound: bool = False,
    _validate_telegram_secrets: bool = True,
    _controller_ingress_only: bool = False,
    _provider_ingress_agent_id: str | None = None,
    _validate_project_provisioning_secret: bool = True,
) -> HubConfig:
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise HubConfigError(f"cannot read hub config: {exc}") from exc
    root = _object(document, "hub config")
    if root.get("schema_version") != 1:
        raise HubConfigError("schema_version must be 1")
    retired = sorted(_RETIRED_KEYS.intersection(root))
    if retired:
        raise HubConfigError(
            f"{', '.join(retired)}: Codex multi-auth support was removed (ADR 0047); "
            "delete these keys and sign in with the official Codex login"
        )

    raw_owners = _parse_owners(root)
    acceptance_actors = _parse_acceptance_actors(root, raw_owners)
    registry_path = _absolute_path(root.get("registry_path"), "registry_path", must_exist=True)
    state_path = _absolute_path(root.get("state_path"), "state_path", must_exist=False)
    codex_socket_path = _logical_socket_path(
        root.get(
            "codex_socket_path",
            str(Path.home() / ".codex/app-server-control/app-server-control.sock"),
        ),
    )
    codex = _parse_codex_transport(root)
    terminal = _parse_terminal(root)
    tlive_enabled = _parse_tlive_enabled(root, codex.codex_permission_profile)
    recovery_plane = _parse_recovery_plane(root, tlive_enabled=tlive_enabled)
    projects = _parse_projects(
        root, allow_unbound=allow_unbound, acceptance_actors=acceptance_actors
    )
    operational_alerts = _parse_operational_alerts(root, projects)
    agents = _parse_agents(
        root,
        validate_telegram_secrets=_validate_telegram_secrets,
        controller_ingress_only=_controller_ingress_only,
        provider_ingress_agent_id=_provider_ingress_agent_id,
    )
    provider_account_hints = _parse_provider_account_hints(root, agents)
    provider_telemetry = _parse_provider_telemetry(root, agents)
    hub_bot = _parse_hub_bot(
        root.get("hub_bot"),
        agents,
        validate_secret=_validate_telegram_secrets and _provider_ingress_agent_id is None,
    )
    if operational_alerts.telegram_chat_id is not None and hub_bot is None:
        raise HubConfigError("operational_alerts requires hub_bot")

    project_ids = {project.project_id for project in projects}
    direct_message_project_id = root.get("direct_message_project_id")
    if direct_message_project_id is not None and (
        not isinstance(direct_message_project_id, str)
        or direct_message_project_id not in project_ids
    ):
        raise HubConfigError("direct_message_project_id must reference a registered project")

    topology = _parse_runtime_topology(
        root, agents, hub_bot=hub_bot, manage_codex_server=codex.manage_codex_server
    )
    claude_image_input = root.get("claude_image_input", False)
    claude_stream_input = root.get("claude_stream_input", False)
    if type(claude_stream_input) is not bool:
        raise HubConfigError("claude_stream_input must be a boolean")
    if claude_stream_input and not any(
        agent.runtime == "claude" and agent.agent_id in topology.external_worker_agent_ids
        for agent in agents
    ):
        raise HubConfigError("claude_stream_input requires an external Claude worker")
    if type(claude_image_input) is not bool:
        raise HubConfigError("claude_image_input must be a boolean")
    topic_panel = _hub_bot_queue_flag(root, "topic_panel", hub_bot, topology)
    session_handoff = _hub_bot_queue_flag(root, "session_handoff", hub_bot, topology)
    try:
        agent_mail = parse_agent_mail(
            root.get("agent_mail"),
            project_chats={item.project_id: item.telegram_chat_id for item in projects},
            supported=hub_bot is not None
            and hub_bot.telegram_user_id is not None
            and topology.dispatch_mode == "queue"
            and topology.queue_runtime == "external"
            and topology.outbox_runtime == "external",
        )
    except AgentMailConfigError as error:
        raise HubConfigError(str(error)) from None
    if not artifact_capabilities.AGENT_MAIL:
        agent_mail = ()  # A mail-off artifact keeps a valid config but no routes.
    if claude_image_input and not any(
        agent.runtime == "claude" and agent.agent_id in topology.external_worker_agent_ids
        for agent in agents
    ):
        raise HubConfigError("claude_image_input requires an external Claude worker")
    try:
        claude_file_permissions = parse_claude_file_permissions(root.get("claude_file_permissions"))
    except ValueError as exc:
        raise HubConfigError(str(exc)) from None
    if claude_file_permissions is not None and not any(
        agent.runtime == "claude" and agent.agent_id in topology.external_worker_agent_ids
        for agent in agents
    ):
        raise HubConfigError("claude_file_permissions requires an external Claude worker")
    if claude_image_input and not claude_image_input_supported(
        claude_file_permissions, claude_stream_input
    ):
        raise HubConfigError(
            "claude_image_input combines with claude_file_permissions or claude_stream_input "
            "only as the host profile with claude_stream_input"
        )
    _refuse_confined_claude_without_tlive(tlive_enabled, claude_file_permissions)
    if (
        claude_file_permissions is not None
        and claude_file_permissions.profile == "developer"
        and any(agent.auth_route == "subscription" for agent in agents)
    ):
        raise HubConfigError("Claude subscription auth_route cannot use the developer profile")
    if any(
        project_id not in project_ids
        for agent in agents
        for project_id, _ in agent.subscription_token_by_project
    ):
        raise HubConfigError("subscription_token_by_project names an unregistered project")
    project_provisioning = _parse_project_provisioning(
        root,
        hub_bot=hub_bot,
        raw_owners=raw_owners,
        validate_secret=_validate_project_provisioning_secret,
    )

    config = HubConfig(
        schema_version=1,
        owner_user_ids=tuple(raw_owners),
        registry_path=registry_path,
        state_path=state_path,
        codex_socket_path=codex_socket_path,
        manage_codex_server=codex.manage_codex_server,
        terminal=terminal,
        recovery_plane=recovery_plane,
        operational_alerts=operational_alerts,
        acceptance_actors=tuple(acceptance_actors),
        projects=tuple(projects),
        agents=tuple(agents),
        hub_bot=hub_bot,
        dispatch_mode=topology.dispatch_mode,
        queue_runtime=topology.queue_runtime,
        outbox_runtime=topology.outbox_runtime,
        external_worker_agent_ids=topology.external_worker_agent_ids,
        max_parallel_roots=topology.max_parallel_roots,
        topic_worktree_projects=_topic_projects(root, topology.queue_runtime),
        codex_worker_count=topology.codex_worker_count,
        claude_worker_count=topology.claude_worker_count,
        antigravity_worker_count=topology.antigravity_worker_count,
        antigravity_turn_seconds=topology.antigravity_turn_seconds,
        claude_file_permissions=claude_file_permissions,
        claude_image_input=claude_image_input,
        claude_stream_input=claude_stream_input,
        topic_panel=topic_panel,
        attended_install=_install_route(root, projects, raw_owners, hub_bot, topology),
        agent_mail=agent_mail,
        session_handoff=session_handoff,
        tlive_enabled=tlive_enabled,
        message_batch_quiet_ms=topology.message_batch_quiet_ms,
        message_batch_max_ms=topology.message_batch_max_ms,
        task_no_progress_seconds=_task_progress_seconds(root, "task_no_progress_seconds", 300),
        task_tool_no_progress_seconds=_task_progress_seconds(
            root, "task_tool_no_progress_seconds", 1200
        ),
        direct_message_project_id=direct_message_project_id,
        codex_sessions_dir=codex.codex_sessions_dir,
        codex_stdio_executable=codex.codex_stdio_executable,
        codex_model_provider=codex.codex_model_provider,
        codex_permission_profile=codex.codex_permission_profile,
        provider_account_hints=provider_account_hints,
        provider_telemetry=provider_telemetry,
        project_provisioning=project_provisioning,
    )
    from .codex_permissions import validate_managed_execution_mode
    from .session_adoption_policy import validate_adoption_mode

    try:
        config = replace(config, personal_chats=parse_chats(root.get("personal_chats", []), config))
        validate_managed_execution_mode(config)
        validate_adoption_mode(config)
    except ValueError as exc:
        raise HubConfigError(str(exc)) from None
    return replace(config, source_path=path.resolve())


def load_project_provisioner_config(path: Path, *, require_identity: bool = True) -> HubConfig:
    """Load provisioning authority without opening unrelated bot tokens."""
    config = load_hub_config(
        path,
        _validate_telegram_secrets=False,
        _validate_project_provisioning_secret=True,
    )
    if not config.project_provisioning.enabled:
        raise HubConfigError("project_provisioning is disabled")
    if require_identity and config.project_provisioning.expected_user_id is None:
        raise HubConfigError("project_provisioning.expected_user_id must be pinned")
    return config


def load_codex_worker_config(path: Path) -> HubConfig:
    """Load worker metadata without opening any Telegram credential file."""
    return load_external_worker_config(path)


def load_controller_config(path: Path) -> HubConfig:
    """Load controller metadata and validate only its selected ingress token.

    A configured Hub bot is the ingress identity.  Otherwise Codex remains the
    compatibility ingress. Provider credentials belong to provider response or
    direct-message runtimes and are deliberately not opened by this loader.
    """
    config = load_hub_config(
        path,
        _controller_ingress_only=True,
        _validate_project_provisioning_secret=False,
    )
    if config.project_provisioning.enabled and config.project_provisioning.expected_user_id is None:
        raise HubConfigError("project_provisioning.expected_user_id must be pinned")
    return config


def load_provider_service_config(path: Path, agent_id: str) -> HubConfig:
    """Load one provider ingress and validate only that provider's bot token."""
    config = load_hub_config(
        path,
        _validate_telegram_secrets=True,
        _provider_ingress_agent_id=agent_id,
        _validate_project_provisioning_secret=False,
    )
    config.require_agent(agent_id)
    return config


def load_external_worker_config(path: Path) -> HubConfig:
    """Load queue-worker metadata without opening Telegram credential files."""
    return load_hub_config(
        path,
        _validate_telegram_secrets=False,
        _validate_project_provisioning_secret=False,
    )


def load_outbox_sender_config(path: Path) -> HubConfig:
    """Load sender metadata; the sender opens only its selected agent tokens."""
    return load_hub_config(
        path,
        _validate_telegram_secrets=False,
        _validate_project_provisioning_secret=False,
    )
