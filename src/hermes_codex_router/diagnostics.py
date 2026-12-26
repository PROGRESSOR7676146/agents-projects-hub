from __future__ import annotations

import os
import shutil
import stat
import subprocess
from dataclasses import asdict, dataclass
from functools import partial
from pathlib import Path
from typing import Any, Callable

from .claude_permissions_journal import ClaudePermissionJournal
from .codex_comparison import codex_comparison
from .codex_proxy_health import probe_codex_config_proxy
from .hermes_health import probe_gateway_heartbeat, probe_hermes_group_policy
from .hermes_plugin_compatibility import probe_running_plugin
from .hub_config import HubConfig
from .migrations import LATEST_SCHEMA_VERSION
from .provider_telemetry import probe_antigravity_telemetry
from .recovery_plane import (
    RecoveryPlaneProbe,
    probe_recovery_plane,
    probe_supervisor_service,
    probe_tlive_runtime,
)
from .registry import load_registry
from .release_identity import CURRENT_RELEASE
from .state import HubState, TelegramContractProvenance
from .terminal_runtime import TerminalRuntime
from .topic_execution import resolve_topic_execution_root
from .unix_socket_diag import IncompleteEvidence, has_listener_for


@dataclass(frozen=True, slots=True)
class Check:
    name: str
    ok: bool
    detail: str
    required: bool = True


def _claude_session_mode_checks(config: HubConfig, state: HubState, registry: Any) -> list[Check]:
    claude_agents = tuple(agent.agent_id for agent in config.agents if agent.runtime == "claude")
    if not claude_agents:
        return []
    settings = config.claude_file_permissions
    compatibility = partial(
        ClaudePermissionJournal(state).session_mode_compatibility,
        agent_ids=claude_agents,
        mode="text_only" if settings is None else "file_tools",
        home=Path(os.environ.get("CLAUDE_CONFIG_DIR") or str(Path.home() / ".claude"))
        if settings is None
        else settings.provider_home,
        profile="editor" if settings is None else settings.profile,
        project_roots={project.project_id: project.root for project in registry.projects},
        execution_root=lambda topic_id: resolve_topic_execution_root(
            state, registry, state.get_topic(topic_id)
        ),
    )
    advice = (
        "Keep the previous configuration to resume existing conversations; "
        "use /new only when deliberately changing their access profile or storage."
    )
    checked, incompatible = compatibility(statuses=("active",))
    active = Check(
        "claude_session_modes",
        incompatible == 0,
        f"checked={checked} incompatible={incompatible}. {advice}",
    )
    # An inactive session blocks nothing until the owner switches back to it,
    # and that turn is refused explicitly before any work.
    checked, incompatible = compatibility(statuses=("satellite",))
    inactive = Check(
        "claude_inactive_session_modes",
        incompatible == 0,
        f"checked={checked} incompatible={incompatible}. {advice}",
        required=False,
    )
    return [active, inactive]


def _command(name: str, *, required: bool = True) -> Check:
    found = shutil.which(name)
    return Check(f"command:{name}", found is not None, found or "not found", required)


# A socket file survives a crash or reboot, so existence is not availability.
CODEX_LISTENER_FAILURES = frozenset({"dangling", "not_socket", "no_listener", "unreadable"})


def codex_listener_state(path: Path) -> str:
    """Classify the Codex app-server socket without connecting to it.

    Kernel SOCK_DIAG evidence must show a listening stream socket on the
    current filesystem inode. ``unverified`` means the evidence is incomplete
    or unavailable on this platform; it neither proves nor refutes a listener.
    Hub units share one network namespace; a listener in another namespace is
    invisible here.
    """
    if not os.path.lexists(path):
        return "missing"
    try:
        info = path.stat()
    except FileNotFoundError:
        return "dangling"
    except OSError:
        return "unreadable"
    if not stat.S_ISSOCK(info.st_mode):
        return "not_socket"
    try:
        listening = has_listener_for(info)
        after = path.stat()
    except (AttributeError, OSError, IncompleteEvidence):
        return "unverified"
    if (after.st_dev, after.st_ino) != (info.st_dev, info.st_ino):
        return "unverified"
    return "listening" if listening else "no_listener"


def _socket_check(path: Path, *, required: bool = True) -> Check:
    state = codex_listener_state(path)
    return Check("codex_socket", state in {"listening", "unverified"}, f"{state}: {path}", required)


def _service_check(
    unit: str,
    *,
    run: Callable[..., Any] = subprocess.run,
) -> Check:
    state = probe_supervisor_service(
        ("systemctl", "--user", "is-active", "--quiet", unit),
        run=run,
    )
    return Check(f"service:{unit}", state == "active", state)


def _telegram_contract_checks(
    provenance: tuple[TelegramContractProvenance, ...],
) -> list[Check]:
    checks: list[Check] = []
    for item in provenance:
        version = int(item["acknowledged_version"])
        checks.append(
            Check(
                f"telegram_contract:{item['session_id']}",
                True,
                " ".join(
                    (
                        f"agent={item['agent_id']}",
                        f"status={item['status']}",
                        "provider_bound=" + ("yes" if item["provider_bound"] else "no"),
                        f"acknowledged=v{version}",
                    )
                ),
                required=False,
            )
        )
    return checks


def _codex_full_session_check(state: HubState) -> Check:
    row = state._connection.execute(
        "SELECT COUNT(*) FROM agent_sessions WHERE agent_id='codex' "
        "AND status IN ('active','satellite') AND codex_permission_profile IS NOT 'full'"
    ).fetchone()
    incompatible = int(row[0])
    return Check(
        "codex_full_sessions",
        incompatible == 0,
        f"incompatible={incompatible}; use /new to change access profile",
        required=False,
    )


def _command_and_service_checks(config: HubConfig) -> list[Check]:
    checks: list[Check] = []
    checks.extend([_command("git"), _command("codex"), _command("tmux")])
    for agent in config.agents:
        if agent.service_unit is not None:
            checks.append(_service_check(agent.service_unit))
        if agent.runtime in {"gemini", "antigravity", "opencode", "claude"}:
            executable = agent.executable or (
                "agy" if agent.runtime == "antigravity" else agent.runtime
            )
            if Path(executable).is_absolute():
                path = Path(executable)
                checks.append(
                    Check(
                        f"command:{agent.agent_id}",
                        path.is_file() and bool(path.stat().st_mode & 0o111),
                        str(path),
                    )
                )
            else:
                checks.append(_command(executable))
    return checks


def run_doctor(config: HubConfig, *, include_codex_comparison: bool = False) -> dict[str, object]:
    checks: list[Check] = []
    if config.codex_permission_profile == "full":
        checks.append(
            Check(
                "codex_full_profile",
                True,
                "locally selected full; no Codex approvals; full access verified per thread at start/resume",
                required=False,
            )
        )
    registry = None
    try:
        registry = load_registry(config.registry_path)
        checks.append(Check("registry", True, f"{len(registry.projects)} projects"))
    except Exception as exc:
        checks.append(Check("registry", False, str(exc)))

    try:
        # Diagnostics never create or migrate state; a non-current schema fails here.
        state = HubState.open_read_only(config.state_path)
        try:
            version = state.schema_version
            checks.append(
                Check(
                    "state_schema",
                    version == LATEST_SCHEMA_VERSION,
                    f"version {version}/{LATEST_SCHEMA_VERSION}",
                )
            )
            checks.append(
                Check(
                    "state_permissions",
                    config.state_path.stat().st_mode & 0o077 == 0,
                    oct(config.state_path.stat().st_mode & 0o777),
                )
            )
            checks.extend(_telegram_contract_checks(state.telegram_contract_provenance()))
            if config.codex_permission_profile == "full":
                checks.append(_codex_full_session_check(state))
            if registry is not None:
                checks.extend(_claude_session_mode_checks(config, state, registry))
        finally:
            state.close()
    except Exception as exc:
        checks.append(Check("state", False, str(exc)))

    checks.extend(_command_and_service_checks(config))
    for agent_id, settings in config.provider_telemetry.items():
        telemetry = probe_antigravity_telemetry(settings)
        checks.append(
            Check(
                f"provider_telemetry:{agent_id}",
                telemetry.ok,
                telemetry.detail,
                required=False,
            )
        )
    terminal = TerminalRuntime(
        socket_path=config.codex_socket_path,
        backend=config.terminal.backend,
        program=config.terminal.program,
        distro=config.terminal.wsl_distro,
    )
    checks.append(
        Check(
            "terminal_launcher",
            terminal.launcher_available(),
            f"backend={terminal.backend}, program={terminal.launcher_program() or 'manual tmux'}",
            required=False,
        )
    )
    socket = _socket_check(
        config.codex_socket_path,
        required=config.codex_stdio_executable is None,
    )
    checks.append(socket)
    config_proxy = probe_codex_config_proxy()
    checks.append(
        Check(
            "codex_config_proxy",
            config_proxy.ok,
            config_proxy.detail,
            required=False,
        )
    )
    if config.codex_stdio_executable is not None:
        checks.append(
            Check(
                "codex_stdio_fallback",
                True,
                str(config.codex_stdio_executable),
            )
        )
    checks.append(
        Check(
            "hermes_state_environment",
            os.getenv("HERMES_PROJECT_HUB_STATE") in {None, str(config.state_path)},
            os.getenv("HERMES_PROJECT_HUB_STATE", "not set in this process"),
            required=False,
        )
    )

    recovery_available: bool | None = None
    if config.recovery_plane.enabled:
        assert config.recovery_plane.hermes_config_path is not None
        tlive_path = config.recovery_plane.tlive_config_path
        heartbeat = probe_gateway_heartbeat(
            config.recovery_plane.hermes_config_path.parent / "state" / "gateway.heartbeat"
        )
        recovery = probe_recovery_plane(
            RecoveryPlaneProbe(
                hermes_service=config.recovery_plane.hermes_service,
                tlive_service=config.recovery_plane.tlive_service,
                hermes_config_path=config.recovery_plane.hermes_config_path,
                tlive_config_path=tlive_path,
            ),
            hermes_liveness=heartbeat.ok,
            tlive_liveness=probe_tlive_runtime() if tlive_path is not None else False,
        )
        recovery_available = recovery.available
        expected_chats = tuple(
            item.telegram_chat_id for item in config.projects if item.telegram_chat_id is not None
        )
        hermes_policy = probe_hermes_group_policy(expected_chats)
        plugin = probe_running_plugin(
            config.state_path, config.recovery_plane.hermes_service, CURRENT_RELEASE.git_sha
        )
        checks.append(
            Check("hermes:hub_plugin_compatibility", plugin.ok, plugin.detail, required=False)
        )
        checks.append(
            Check("recovery:hermes", recovery.hermes_ok, recovery.details["hermes"], required=False)
        )
        if recovery.tlive_ok is not None:
            checks.append(
                Check(
                    "recovery:tlive", recovery.tlive_ok, recovery.details["tlive"], required=False
                )
            )
        checks.extend(
            (
                Check(
                    "hermes:telegram_group_policy",
                    hermes_policy.ok,
                    hermes_policy.detail,
                    required=False,
                ),
                Check(
                    "hermes:gateway_heartbeat",
                    heartbeat.ok,
                    heartbeat.detail,
                    required=False,
                ),
            )
        )

    if not config.tlive_enabled:
        # Visible, not probed: off is the owner's choice, not a healthy channel (ADR 0116).
        checks.append(
            Check(
                "tlive",
                True,
                "switched off by owner configuration (ADR 0116); not monitored",
                required=False,
            )
        )

    healthy = all(check.ok for check in checks if check.required)
    report: dict[str, object] = {
        "ok": healthy,
        "recovery_available": recovery_available,
        "checks": [asdict(check) for check in checks],
    }
    # Full native hashes are for an explicit local doctor, never the periodic monitor.
    if include_codex_comparison:
        try:
            report["codex_comparison"] = codex_comparison(config)
        except Exception:
            report["codex_comparison"] = {"status": "unknown"}
    return report
