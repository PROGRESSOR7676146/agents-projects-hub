"""Controller handling of one pressed reply-choice button.

The Controller authorizes the sender and resolves the topic before this runs.
Here the press is checked against the pressed message and the topic's current
Hub session, forwarded as the sender's ordinary text reply through normal
ingress, and only then recorded and acknowledged, so a failure cannot lose it. It adds no authority: the
result is the same as typing the label.
"""

from __future__ import annotations

import json
from typing import Any

from .callback_text_reply import forward_press_as_reply
from .diagnostic_log import survived
from .reply_choices import CUSTOM_CHOICE_LABEL, parse_choice_callback, session_binding
from .session_handoff import HANDOFF_CALLBACK_PREFIX
from .session_handoff_callback import handle_session_handoff
from .telegram import TelegramError, TopicCallback


def handle_reply_choice(
    service: Any, callback: TopicCallback, project_id: str, topic_id: int
) -> bool:
    """Turn one pressed choice into the sender's ordinary reply, once."""
    if callback.data.startswith(HANDOFF_CALLBACK_PREFIX):
        return handle_session_handoff(service, callback, project_id, topic_id)
    parsed = parse_choice_callback(callback.data)
    labels = callback.choice_labels
    # The data must be exactly one button of the pressed message: a client can
    # send any callback data, so the binding is checked against the keyboard.
    if (
        parsed is None
        or parsed[0] >= len(labels)
        or callback.choice_data[parsed[0]] != callback.data
    ):
        _answer(service, callback.callback_id, "Выбор уже сделан")
        return True
    index, binding = parsed
    active = service.state.active_session(topic_id)
    if active is None or session_binding(active.session_id) != binding:
        _answer(service, callback.callback_id, "Эти варианты относятся к прошлой сессии")
        return True
    label = labels[index]
    record = f"choice:{callback.chat_id}:{callback.message_id}"
    if _choice_recorded(service, record):
        _answer(service, callback.callback_id, "Выбор уже сделан")
        return True
    # A crash after a numbered answer was admitted leaves the card unspent: the
    # admitted label wins, so the repeat falls through to the idempotent path below.
    if label.casefold() == CUSTOM_CHOICE_LABEL.casefold() and _admitted_label(
        service, callback, labels
    ) in (None, label):
        return _await_text(service, callback, record, label)
    # Forward first: until ingress accepts the reply nothing marks the choice as
    # made, so a failure here leaves the buttons usable for another press.
    accepted = forward_press_as_reply(service, callback, project_id, label)
    if not accepted:
        return False
    # Admission is idempotent per pressed message: after a crash between
    # admission and the claim below, a later press of another button is
    # deduplicated, so the mark must show the label that was actually admitted.
    label = _admitted_label(service, callback, labels) or label
    service.state.claim_callback(
        record, observer_agent_id=getattr(service, "ingress_identity", service.agent.agent_id)
    )
    try:
        service.telegram.call(
            "editMessageReplyMarkup",
            chat_id=callback.chat_id,
            message_id=callback.message_id,
            reply_markup=json.dumps(
                {"inline_keyboard": [[{"text": f"✓ {label}", "callback_data": "ch:done"}]]},
                ensure_ascii=False,
            ),
        )
        service.telegram.answer_callback(callback.callback_id, f"Отправлено: {label}")
    except TelegramError as error:
        # The reply is already accepted; stale buttons are refused by the record.
        survived("reply_choice.markup", error)
    return True


def _await_text(service: Any, callback: TopicCallback, record: str, label: str) -> bool:
    """«Свой вариант»: ask for the text, keep the model out of it (ADR 0097, 2026-12-11).

    Nothing is stored beyond the spent press: the owner's next message reaches the
    agent as ordinary input, exactly as if typed without the button.
    """
    service.state.claim_callback(
        record, observer_agent_id=getattr(service, "ingress_identity", service.agent.agent_id)
    )
    # Each call is best effort on its own, so a failed edit or an expired query
    # cannot swallow the prompt.
    for call in (
        lambda: service.telegram.call(
            "editMessageReplyMarkup",
            chat_id=callback.chat_id,
            message_id=callback.message_id,
            reply_markup=json.dumps(
                {"inline_keyboard": [[{"text": f"✓ {label}", "callback_data": "ch:done"}]]},
                ensure_ascii=False,
            ),
        ),
        lambda: service.telegram.answer_callback(callback.callback_id, "Напишите ваш вариант"),
        lambda: service.telegram.send_html(
            callback.chat_id,
            callback.thread_id,
            "Напишите ваш вариант одним сообщением: оно уйдёт агенту как обычный ответ.",
        ),
    ):
        try:
            call()
        except TelegramError as error:
            survived("reply_choice.markup", error)
    return True


def _answer(service: Any, callback_id: str, text: str) -> None:
    # An expired query ("query is too old") must not fail the press handling.
    try:
        service.telegram.answer_callback(callback_id, text)
    except TelegramError as error:
        survived("reply_choice.markup", error)


def _admitted_label(service: Any, callback: TopicCallback, labels: tuple[str, ...]) -> str | None:
    row = service.state._connection.execute(
        """SELECT input_text FROM provider_job_inputs
           WHERE chat_id = ? AND message_id = ? ORDER BY part_index LIMIT 1""",
        (callback.chat_id, callback.message_id),
    ).fetchone()
    text = None if row is None else row[0]
    return text if text in labels else None


def _choice_recorded(service: Any, record: str) -> bool:
    return (
        service.state._connection.execute(
            "SELECT 1 FROM observed_callbacks WHERE callback_id = ?", (record,)
        ).fetchone()
        is not None
    )
