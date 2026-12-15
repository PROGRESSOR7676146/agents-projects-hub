from __future__ import annotations

from dataclasses import dataclass, replace

from .codex_permissions import validate_managed_execution_mode
from .hub_config import HubConfig
from .metadata import format_telegram_response
from .registry import load_registry, validate_execution_root
from .session_adoption_policy import validate_adoption_mode
from .state import HubState
from .supervisor import CodexAppServerSupervisor
from .telegram import TelegramBotApi
from .telegram_interaction import (
    CODEX_TELEGRAM_CONTRACT_VERSION,
    telegram_developer_instructions,
    telegram_user_turn_prompt,
)
from .terminal import terminal_session_name
from .topic_execution import require_inline_topic


@dataclass(frozen=True, slots=True)
class PilotResult:
    local_session_id: str
    provider_session_id: str
    telegram_message_id: int
    terminal_name: str


def run_codex_pilot(
    config: HubConfig,
    *,
    project_id: str,
    chat_id: int,
    thread_id: int,
    topic_title: str,
) -> PilotResult:
    # Pilot is an inline thread/start path, even with a queue-shaped config.
    validate_managed_execution_mode(replace(config, dispatch_mode="inline"))
    validate_adoption_mode(replace(config, dispatch_mode="inline"))
    binding = config.project_for_chat(chat_id)
    if binding.project_id != project_id:
        raise ValueError("Telegram group is bound to a different project")
    registry = load_registry(config.registry_path)
    project = registry.require_project(project_id)
    validate_execution_root(registry, project)
    agent = config.require_agent("codex")
    if agent.runtime != "codex" or agent.token_file is None:
        raise ValueError("managed Codex bot is not configured")

    state = HubState.open(
        config.state_path, codex_permission_profile=config.codex_permission_profile
    )
    supervisor: CodexAppServerSupervisor | None = None
    try:
        existing_topic = state.find_topic(chat_id, thread_id)
        existing_session = (
            None
            if existing_topic is None
            else state.retained_session(existing_topic.topic_id, "codex")
        )
        if (
            existing_session is not None
            and existing_session.agent_id == "codex"
            and existing_session.codex_permission_profile is not None
        ):
            raise ValueError("managed Codex session requires the external queue worker")
        state.reconcile_legacy_execution_scopes(
            {entry.project_id: entry.root for entry in registry.projects}
        )
        topic = state.observe_topic(
            project_id=project_id,
            chat_id=chat_id,
            thread_id=thread_id,
            title=topic_title,
            execution_root=project.root,
        )
        require_inline_topic(state, topic)
        session = state.active_session(topic.topic_id)
        if session is not None and session.agent_id != agent.agent_id:
            raise ValueError("select the project agent explicitly before the pilot")
        if session is None:
            session = state._sessions_state.inherit_project(
                topic.topic_id,
                agent.agent_id,
                agent.default_model,
                agent.default_effort,
            )
        if session.codex_permission_profile is not None:
            raise ValueError("managed Codex session requires the external queue worker")

        supervisor = CodexAppServerSupervisor(
            config.state_path.parent / "codex-stdio-placeholder.sock",
            stdio_executable=config.codex_stdio_executable,
            model_provider=config.codex_model_provider,
            permission_profile=config.codex_permission_profile,
        )
        supervisor.start()
        client = supervisor.client()
        thread = client.start_thread(
            cwd=project.root,
            model=session.model,
            project_id=project.project_id,
            developer_instructions=telegram_developer_instructions(
                runtime="codex", new_session=True
            ),
        )
        tab_name = terminal_session_name(
            project.display_name, topic.title, agent.display_name, topic.thread_id
        )
        session = state.bind_provider_session(session.session_id, thread.thread_id, tab_name)
        turn_id = client.start_turn(
            thread_id=thread.thread_id,
            cwd=project.root,
            text=telegram_user_turn_prompt(
                "Connectivity pilot for Agents Projects Hub. Do not use tools and do not modify "
                "files. Reply briefly that the Codex session for the requested topic "
                f"'{topic.title}' is connected and ready.",
            ),
            model=session.model,
            effort=session.effort,
        )
        result = client.wait_for_turn(turn_id)
        state.acknowledge_telegram_contract(session.session_id, CODEX_TELEGRAM_CONTRACT_VERSION)
        limits = client.read_rate_limits()
        html = format_telegram_response(
            result=result,
            agent=agent.display_name,
            model=thread.model,
            effort=session.effort,
            session_label=f"{project.display_name} · {topic.title} · {agent.display_name}",
            limits=limits,
            timezone_name="Europe/Moscow",
        )
        api = TelegramBotApi(agent.token_file.read_text(encoding="utf-8").strip())
        message_id = api.send_html(chat_id, thread_id, html)
        client.close()
        return PilotResult(session.session_id, thread.thread_id, message_id, tab_name)
    finally:
        if supervisor is not None:
            supervisor.stop()
        state.close()
