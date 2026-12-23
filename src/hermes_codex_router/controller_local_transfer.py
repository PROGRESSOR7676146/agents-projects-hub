"""Coordinate native session transfers that need no provider invocation."""

from __future__ import annotations

from contextlib import contextmanager
from typing import TYPE_CHECKING, Iterator

from .antigravity_local import local_lock
from .claude_local import ClaudeSessionBusy, host_session_home, session_writer_lock
from .claude_permission_binding import ClaudeTransferMismatch
from .claude_permissions_journal import session_home_digest
from .local_transfer import LocalTransferError
from .project_resolution import ProjectResolutionError
from .state import SessionRecord, StateError, TopicRecord
from .state_sessions import ClaudeWriterTransfer, WriterTransferSnapshot
from .telegram import TopicMessage
from .topic_execution import resolve_local_execution_root, resolve_topic_execution_root

if TYPE_CHECKING:
    from .service import ProjectHubService


@contextmanager
def _return_lock(
    service: ProjectHubService, topic: TopicRecord, session: SessionRecord
) -> Iterator[WriterTransferSnapshot | ClaudeWriterTransfer | None]:
    if session.agent_id == "codex":
        yield None
        return
    config, state = service.config, service.state
    claude = config.require_agent(session.agent_id).runtime == "claude"
    snapshot = state.writer_transfer_snapshot(topic, session, allow_held=claude)
    if not claude:
        with local_lock(config.state_path, session.session_id):
            resolve_topic_execution_root(state, service.registry, topic)
            yield snapshot
        return

    with _locked_claude_transfer(service, snapshot) as proof:
        yield proof


_CLAUDE_BINDING_REFUSAL = (
    "Не удалось подтвердить каталог, профиль или рабочую папку сессии Claude. "
    "Управление не передано. Проверьте привязку сессии перед повтором."
)


@contextmanager
def _locked_claude_transfer(
    service: ProjectHubService, snapshot: WriterTransferSnapshot
) -> Iterator[ClaudeWriterTransfer]:
    config, state = service.config, service.state
    session, topic = snapshot.session, snapshot.topic
    permissions = config.claude_file_permissions
    native = session.provider_session_id
    if (
        not permissions
        or permissions.profile != "host"
        or not permissions.route_environment
        or not native
    ):
        raise ClaudeTransferMismatch("Claude host transfer is unavailable")
    home = host_session_home(permissions.provider_home, native, create=False)
    with session_writer_lock(home):
        root = resolve_local_execution_root(config, state, session)
        if root != resolve_topic_execution_root(state, service.registry, topic):
            raise ClaudeTransferMismatch("working root changed during local transfer")
        yield ClaudeWriterTransfer(snapshot, str(root), session_home_digest(home, "host"))


def hand_to_local(service: ProjectHubService, snapshot: WriterTransferSnapshot) -> None:
    session = snapshot.session
    if service.config.require_agent(session.agent_id).runtime != "claude":
        service.state.set_writer_mode(session.session_id, "local", expected_transfer=snapshot)
        return
    try:
        with _locked_claude_transfer(service, snapshot) as proof:
            service.state.set_writer_mode(session.session_id, "local", expected_transfer=proof)
    except ClaudeSessionBusy:
        raise LocalTransferError(
            "Сессия Claude занята. Закройте локальный CLI перед передачей."
        ) from None
    except (ClaudeTransferMismatch, OSError, ValueError, KeyError, ProjectResolutionError):
        raise LocalTransferError(_CLAUDE_BINDING_REFUSAL) from None


def return_to_telegram(
    service: ProjectHubService, message: TopicMessage, topic: TopicRecord, session: SessionRecord
) -> bool:
    state = service.state
    if state.message_already_observed(message.chat_id, message.message_id):
        return False
    if state.topic_has_running_dispatch(topic.topic_id) or state.topic_has_unheld_provider_job(
        topic.topic_id
    ):
        refusal = "Provider work or retained result delivery blocks /return; inspect /status."
    else:
        try:
            with _return_lock(service, topic, session) as managed:
                _, created = state.return_local_writer(
                    chat_id=message.chat_id,
                    message_id=message.message_id,
                    topic_id=topic.topic_id,
                    session_id=session.session_id,
                    observer_agent_id=service.agent.agent_id,
                    managed=managed,
                )
        except ClaudeSessionBusy:
            refusal = "Claude всё ещё открыт. Закройте локальный CLI и снова отправьте /return. Управление осталось в терминале."
        except (ClaudeTransferMismatch, OSError, ValueError, KeyError, ProjectResolutionError):
            refusal = (
                _CLAUDE_BINDING_REFUSAL
                if session.agent_id == "claude"
                else "Ownership was not returned: check the session, working folder and local CLI."
            )
        except StateError:
            refusal = "Ownership was not returned: session or provider activity changed. Retry /return after the CLI is closed."
        else:
            if not created:
                return False
            if isinstance(managed, ClaudeWriterTransfer):
                service._send_text(
                    message,
                    "Управление вернулось в Telegram. Следующее сообщение продолжит ту же сессию Claude.",
                )
            elif managed is not None:
                service._send_text(
                    message,
                    "Ownership returned to Telegram. The next turn continues the same Antigravity session.",
                )
            else:
                _codex_confirmation(service, message, session)
            return True

    # A rejected update must not become a successful return on redelivery.
    if not state.claim_message(
        message.chat_id, message.message_id, observer_agent_id=service.agent.agent_id
    ):
        return False
    service._send_text(message, refusal)
    return True


def _codex_confirmation(
    service: ProjectHubService, message: TopicMessage, session: SessionRecord
) -> None:
    from .session_adoption_state import CodexSessionOrigins
    from .turn_continuation_state import TurnContinuationState

    origin = CodexSessionOrigins(service.state).get(session.session_id)
    interrupted, held = TurnContinuationState(service.state).session_status(session.session_id)
    service._send_text(
        message,
        "Ownership returned to Telegram. "
        + (
            "The configured permissions changed; use /new before sending a task."
            if session.codex_permission_profile != service.config.codex_permission_profile
            else "The next Telegram turn will continue the same provider session."
        )
        + (
            " An earlier Codex turn stopped with an error and remains in history. "
            "Reply exactly retry to its failure notice for a new inspection-first "
            "turn; the old task will not be replayed."
            if interrupted
            and session.codex_permission_profile == service.config.codex_permission_profile
            else ""
        )
        + (f" {held} earlier queued request(s) remain paused for review." if held else "")
        + (
            " The previous Hub session is archived; its history was not merged into the connected CLI session."
            if origin is not None and origin.replaces_session_id is not None
            else ""
        ),
    )
