from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any, Callable

from .hub_config import HubConfig
from .project_resolution import ProjectResolutionIssue, list_resolved_project_groups
from .state import HubState
from .telegram import TelegramBotApi

PUBLIC_COMMANDS: tuple[tuple[str, str], ...] = (
    ("status", "Current provider, model and limits"),
    ("model", "Choose provider, model and effort"),
    ("accounts", "Provider accounts and limits"),
    ("new", "Start a new active session"),
    ("local", "Continue in the native CLI"),
    ("return", "Return to Telegram and publish"),
    ("stop", "Emergency stop active work"),
)

GROUP_COMMANDS: tuple[tuple[str, str], ...] = (
    ("menu", "Open project controls"),
    ("connect", "Connect a saved Codex session"),
    ("stop", "Emergency stop active work"),
)

PANEL_COMMAND: tuple[str, str] = ("panel", "Status panel for this topic")


def group_commands(config: HubConfig) -> tuple[tuple[str, str], ...]:
    """Project Hub menu; `panel` appears only while the topic panel is enabled."""
    return GROUP_COMMANDS + ((PANEL_COMMAND,) if config.topic_panel else ())


DIRECT_HUB_COMMANDS: tuple[tuple[str, str], ...] = (
    ("start", "Open Hub controls"),
    ("widget", "Карточка текущего хода"),
    ("projects", "List or create projects"),
    ("connect", "Connect a saved Codex session"),
    ("cancel", "Cancel the current Hub wizard"),
)

DIRECT_PROVIDER_COMMANDS: tuple[tuple[str, str], ...] = (
    ("status", "Current provider and model"),
    ("model", "Choose model and effort"),
    ("new", "Start a new provider session"),
)

ApiFactory = Callable[[str], TelegramBotApi]


def _desired(
    commands: tuple[tuple[str, str], ...] = PUBLIC_COMMANDS,
) -> list[dict[str, str]]:
    return [{"command": command, "description": description} for command, description in commands]


def _scope(scope_type: str, *, chat_id: int | None = None) -> str:
    value: dict[str, object] = {"type": scope_type}
    if chat_id is not None:
        value["chat_id"] = chat_id
    return json.dumps(value, separators=(",", ":"))


def configure_project_group_commands(telegram_bots: Mapping[str, Any], *, chat_id: int) -> None:
    """Idempotently apply the shared-group command policy to one new binding."""
    scope = _scope("chat", chat_id=chat_id)
    for identity, api in telegram_bots.items():
        expected = _desired(GROUP_COMMANDS) if identity == "hub" else []
        api.call("setMyCommands", commands=json.dumps(expected), scope=scope)
        if api.call("getMyCommands", scope=scope) != expected:
            raise RuntimeError("Telegram project command scope did not converge")


def configure_public_commands(
    config: HubConfig,
    *,
    sync: bool,
    api_factory: ApiFactory = TelegramBotApi,
) -> dict[str, object]:
    bots: list[dict[str, object]] = []
    identity_matches: list[bool] = []
    state = HubState.open_read_only(config.state_path) if config.state_path.exists() else None
    issues: list[ProjectResolutionIssue] = []
    try:
        project_chat_ids = tuple(
            item.chat_id for item in list_resolved_project_groups(config, state, issues=issues)
        )
    finally:
        if state is not None:
            state.close()

    if config.hub_bot is not None:
        api = api_factory(config.hub_bot.token_file.read_text(encoding="utf-8").strip())
        hub_matches = True
        changed = False
        direct_expected = _desired(DIRECT_HUB_COMMANDS)
        direct_current = api.call("getMyCommands")
        direct_matches = direct_current == direct_expected
        if sync and not direct_matches:
            api.call("setMyCommands", commands=json.dumps(direct_expected))
            changed = True
            direct_matches = api.call("getMyCommands") == direct_expected
        hub_matches = hub_matches and direct_matches
        for chat_id in project_chat_ids:
            scope = _scope("chat", chat_id=chat_id)
            expected = _desired(group_commands(config))
            current = api.call("getMyCommands", scope=scope)
            scope_matches = current == expected
            if sync and not scope_matches:
                api.call("setMyCommands", commands=json.dumps(expected), scope=scope)
                changed = True
                scope_matches = api.call("getMyCommands", scope=scope) == expected
            hub_matches = hub_matches and scope_matches
        identity_matches.append(hub_matches)
        bots.append(
            {
                "identity": "hub_bot",
                "matches": hub_matches,
                "changed": changed,
            }
        )

    for agent in config.agents:
        if (
            agent.agent_id not in {"codex", "opencode", "antigravity"}
            or agent.managed_externally
            or agent.token_file is None
        ):
            continue
        api = api_factory(agent.token_file.read_text(encoding="utf-8").strip())
        direct = (
            _desired(PUBLIC_COMMANDS)
            if agent.agent_id == "codex"
            else _desired(DIRECT_PROVIDER_COMMANDS)
        )
        scoped: list[tuple[str | None, list[dict[str, str]]]] = [(None, direct)]
        for chat_id in project_chat_ids:
            scoped.append(
                (
                    _scope("chat", chat_id=chat_id),
                    (
                        []
                        if config.hub_bot is not None
                        else (_desired(GROUP_COMMANDS) if agent.agent_id == "codex" else [])
                    ),
                )
            )
        agent_matches = True
        changed = False
        for scope, expected in scoped:
            params = {"scope": scope} if scope is not None else {}
            current = api.call("getMyCommands", **params)
            scope_matches = current == expected
            # Telegram reports both an unset scope and an explicitly empty
            # scope as []. Re-assert empty project scopes during every sync so
            # provider defaults cannot leak back into the shared group menu.
            if sync and (not scope_matches or not expected):
                api.call("setMyCommands", commands=json.dumps(expected), **params)
                changed = True
                scope_matches = api.call("getMyCommands", **params) == expected
            agent_matches = agent_matches and scope_matches
        identity_matches.append(agent_matches)
        bots.append(
            {
                "agent_id": agent.agent_id,
                "matches": agent_matches,
                "changed": changed,
            }
        )
    return {
        "ok": bool(identity_matches) and all(identity_matches) and not issues,
        "sync": sync,
        "commands": [item[0] for item in PUBLIC_COMMANDS],
        "group_commands": [item[0] for item in group_commands(config)],
        "bots": bots,
        "project_group_errors": [
            {"chat_id": item.chat_id, "error_code": item.error_code} for item in issues
        ],
    }
