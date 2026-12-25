"""An input first read for one session is not handed to the one /connect put there.

A confirmed /connect finishes in the outbox sender, between the Controller's first
read and admission. Routing such an input again would hand it to a conversation the
owner did not address, so it gets a durable visible refusal instead. So does an input
that lost the atomic selection of an empty topic, whoever owns the topic afterwards.
Every other session change keeps its existing handling.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any, Callable

from .state_errors import EmptyTopicSelectionLost, StateError
from .state_values import _now
from .topic_recipient import connected_instead

if TYPE_CHECKING:
    from .state import HubState, SessionRecord, TopicRecord
    from .telegram import TopicMessage

SESSION_CHANGED = (
    "Сессия изменилась. Сообщение не отправлено. Проверьте /status и отправьте заново."
)
BEFORE_ACTIVATION = (
    "This message predates activation of the attached session. Send a new request after /return."
)
# Stands in for the first-read session once the refusal is decided; never a session ID.
SELECTION_LOST = "empty-topic-selection-lost"


class InputRefused(Exception):
    """The input already has its durable disposition; ``created`` is false for a duplicate."""

    def __init__(self, created: bool) -> None:
        super().__init__("the input recipient was replaced")
        self.created = created


def remember_recipient(service: Any, message: TopicMessage, active: SessionRecord | None) -> bool:
    """Record the first read. A redelivery of the same retained input keeps it.

    True means that this input was already refused and only the write may be missing.
    """
    key = (message.chat_id, message.message_id)
    known = getattr(service, "_input_recipient", None)
    if known is None or known[0] != key:
        service._input_recipient = (key, active.session_id if active is not None else None)
    return service._input_recipient[1] == SELECTION_LOST


def bind_recipient(
    service: Any,
    message: TopicMessage,
    topic: TopicRecord,
    select: Callable[[], SessionRecord | None],
) -> SessionRecord | None:
    """Select the session as usual, unless the first-read recipient was replaced.

    Any other conflict keeps the answer of ``select`` and of durable admission.
    """
    key, first_read = service._input_recipient
    try:
        session = select()
    except StateError as exc:
        if isinstance(exc, EmptyTopicSelectionLost):
            # Decided before the write: a retry must not select the new session.
            first_read = SELECTION_LOST
            service._input_recipient = (key, first_read)
        _stop_if_connected(service, message, topic, first_read)
        raise
    if session is not None and session.session_id != first_read:
        _stop_if_connected(service, message, topic, first_read)
        service._input_recipient = (key, session.session_id)
    return session


def _stop_if_connected(
    service: Any, message: TopicMessage, topic: TopicRecord, first_read: str | None
) -> None:
    created = service._refuse_if_connected(message, topic, first_read)
    if created is not None:
        raise InputRefused(created)


def refuse_if_connected(
    state: HubState, message: TopicMessage, topic_id: int, session_id: str | None, observer: str
) -> bool | None:
    """Prove the /connect conflict and refuse the input in one transaction.

    None means another cause: nothing is written and the caller keeps its answer.
    A lost empty-topic selection is its own proof.
    """
    with state._immediate_transaction():
        if session_id != SELECTION_LOST and not connected_instead(
            state._connection, topic_id, session_id
        ):
            return None
        return _write_refusal(state, message, observer, SESSION_CHANGED)


def refuse_before_activation(state: HubState, message: TopicMessage, observer: str) -> bool:
    with state._immediate_transaction():
        return _write_refusal(state, message, observer, BEFORE_ACTIVATION)


def _write_refusal(state: HubState, message: TopicMessage, observer: str, text: str) -> bool:
    """Write the receipt and its notice together; False keeps an earlier disposition.

    ``hub_blocker_outbox`` only transports the notice: it names no blocker or job.
    """
    now = _now()
    claimed = state._connection.execute(
        """INSERT INTO observed_messages (chat_id,message_id,observer_agent_id,observed_at)
           VALUES (?,?,?,?) ON CONFLICT(chat_id,message_id) DO NOTHING""",
        (message.chat_id, message.message_id, observer, now),
    )
    if claimed.rowcount != 1:
        return False
    state._connection.execute(
        """INSERT INTO hub_blocker_outbox
           (outbox_id,event_key,kind,chat_id,thread_id,reply_to_message_id,
            telegram_html,status,available_at,created_at,updated_at)
           VALUES (?,?,'rejected',?,?,?,?,'pending',?,?,?)""",
        (
            str(uuid.uuid4()),
            f"input_refused:{message.chat_id}:{message.message_id}",
            message.chat_id,
            message.thread_id,
            message.message_id,
            text,
            now,
            now,
            now,
        ),
    )
    return True
