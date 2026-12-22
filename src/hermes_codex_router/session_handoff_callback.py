"""Controller handling of «Новая сессия с handoff» (ADR 0114).

The Controller authorizes the owner and resolves the topic before this runs.
Authority comes from the exact delivered control: the pressed Hub-bot message
must be the recorded handoff part of the source job's answer in this numeric
topic. The request text and the chosen option are rebuilt from the saved
answer, never taken from Telegram. One admission transaction archives the
session that wrote the answer, opens its successor and admits the fixed owner
message as the successor's first input; any guard failure commits nothing.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from .controller_admission import (
    CommittedAdmission,
    DuplicateAdmission,
    DurableAdmissionFailure,
    DurableAdmissionRequest,
    RejectedAdmission,
    controller_provider_admission,
)
from .custom_choice_wait import close_wait, open_wait, pending_card, remind_once
from .diagnostic_log import survived
from .handoff_recipient import model_step, picker_markup, recipient_choices
from .paired_handoff import BRIDGE_NOTICE
from .paired_handoff_controller import pair_variant
from .reply_choices import CUSTOM_CHOICE_LABEL
from .session_handoff import (
    HANDOFF_DONE_CALLBACK,
    done_keyboard,
    extract_handoff,
    fits,
    handoff_binding,
    parse_handoff_callback,
    parse_handoff_part,
    request_text,
    variant_fits,
    variant_request_text,
)
from .state import StateError
from .state_handoff import HandoffAdmission, has_later_handoff_input, is_model_handoff_successor
from .telegram import TelegramError, TopicCallback, TopicMessage

STALE = "Кнопка устарела"
OLD_PAIR = (
    "Автор теперь не основной агент. Старая кнопка не меняет основного. Запросите новое резюме."
)
USED = "Кнопка уже использована"
LOCAL_WRITER = "Сессией сейчас владеет локальный терминал: верни её в Telegram и нажми снова"
WORK_RUNNING = "Идёт ход или доставка ответа: дождись окончания и нажми снова"
# Refusals that pass by themselves; every other reason makes a pending variant void.
TRANSIENT_REFUSALS = {
    LOCAL_WRITER: "сессией владеет локальный терминал",
    WORK_RUNNING: "идёт ход или доставка ответа",
}
VARIANT_PROMPT = "Напишите ваш вариант одним сообщением"
VARIANT_PROMPT_HTML = (
    "Напишите ваш вариант одним сообщением: следующий текст в этой теме станет им."
)
VARIANT_NEEDS_TEXT = "Жду ваш вариант текстом; вложение вариантом не считается."


def handle_session_handoff(
    service: Any, callback: TopicCallback, project_id: str, topic_id: int
) -> bool:
    """Start the successor session with the saved answer as its first input, once."""
    hub_bot = service.config.hub_bot
    state = service.state
    if callback.data == HANDOFF_DONE_CALLBACK:
        _answer(service, callback.callback_id, USED)
        return True
    personal = getattr(service, "personal", None)
    if hub_bot is None or callback.message_sender_id != (
        personal.bot_user_id if personal else hub_bot.telegram_user_id
    ):
        _answer(service, callback.callback_id, STALE)
        return True
    record = f"handoff:{callback.chat_id}:{callback.message_id}"
    # A settled press is recognized first, even with the feature now off or
    # after a crash before the keyboard edit: it reports the first use.
    if state.message_already_observed(callback.chat_id, callback.message_id) or _recorded(
        state, record
    ):
        _answer(service, callback.callback_id, USED)
        return True
    if not getattr(service.config, "session_handoff", False):
        _answer(service, callback.callback_id, "Кнопка новой сессии выключена в настройках Hub")
        return True
    if callback.data.startswith("ho:p:"):
        _answer(service, callback.callback_id, BRIDGE_NOTICE)
        return True
    picker = callback.data.startswith(
        ("ho:topic-agents:", "ho:topic-back:", "ho:models:", "ho:default:", "ho:use:")
    )
    parsed = parse_handoff_callback(
        "ho:0:" + callback.data.split(":")[2] if picker else callback.data
    )
    topic = state.find_topic(callback.chat_id, callback.thread_id)
    card, refusal = (
        (None, STALE)
        if parsed is None
        else _resolve(
            state,
            callback.chat_id,
            callback.thread_id,
            callback.message_id,
            topic,
            topic_id,
            project_id,
            parsed,
        )
    )
    if card is None or topic is None:
        if refusal == OLD_PAIR and state.claim_callback(
            f"old-pair:{record}", observer_agent_id="hub"
        ):
            state.record_runtime_event(
                "hub", "warning", "handoff_refused", f"legacy:{topic_id}:{callback.message_id}"
            )
            try:
                service.telegram.send_html(callback.chat_id, callback.thread_id, OLD_PAIR)
            except TelegramError as error:
                survived("session_handoff.legacy", error)
        _answer(service, callback.callback_id, refusal or STALE)
        return True
    index = parsed[0] if parsed is not None else 0
    job, source, target, body, labels = (card.job, card.source, card.target, card.body, card.labels)
    destination = None
    if picker:
        choices = recipient_choices(service, callback, card)
        if not choices:
            _answer(service, callback.callback_id, STALE)
            return True
        if callback.data.startswith(("ho:topic-agents:", "ho:topic-back:")):
            back = callback.data.startswith("ho:topic-back:")
            markup = picker_markup(card, choices, back=back)
            toast = "" if back else "Выберите нового исполнителя темы. Ему перейдёт только резюме."
        else:
            markup, destination = model_step(callback.data, choices)
            toast = "Выберите модель. Доступность по каталогу, запуск не проверялся."
        if markup is not None:
            try:
                service.telegram.call(
                    "editMessageReplyMarkup",
                    chat_id=callback.chat_id,
                    message_id=callback.message_id,
                    reply_markup=json.dumps(markup, ensure_ascii=False),
                )
                _answer(service, callback.callback_id, toast)
            except TelegramError as error:
                survived("session_handoff.markup", error)
            return True
        if destination is None:
            _answer(service, callback.callback_id, STALE)
            return True
    label = labels[index - 1] if index else None
    if label == CUSTOM_CHOICE_LABEL:
        if target.session_id != job.session_id:
            # The variant is typed for the session that has the context, not for a successor.
            _answer(service, callback.callback_id, STALE)
            return True
        return _await_variant(service, callback, record)
    text = request_text(body, label)
    if destination is not None:
        text = f"Автор резюме: {source.agent_id}.\n{text}"
        label = f"Передано: {destination[0]}"
    message = TopicMessage(
        update_id=0,
        # The pressed Hub message id is unique in the chat and never a user
        # message, so durable admission is idempotent per pressed control.
        message_id=callback.message_id,
        chat_id=callback.chat_id,
        thread_id=callback.thread_id,
        chat_title=project_id,
        sender_id=callback.sender_id,
        text=text,
    )
    after_model = source.session_id != target.session_id
    result = controller_provider_admission(service, message, target).admit(
        DurableAdmissionRequest(
            message=message,
            topic=topic,
            session=target,
            prompt=text,
            session_handoff=HandoffAdmission(
                source.session_id, job.topic_sequence, job.job_id, destination
            ),
        )
    )
    if isinstance(result, DuplicateAdmission):
        _answer(service, callback.callback_id, USED)
        return True
    admitted = isinstance(result, CommittedAdmission)
    # Only an admitted message or a durably claimed refusal spends the button.
    if isinstance(result, DurableAdmissionFailure):
        _answer(service, callback.callback_id, "Hub не смог принять нажатие, попробуй ещё раз")
        return False
    if isinstance(result, RejectedAdmission) and result.reason == "topic_worktree":
        from .topic_workspaces import WORKTREE_REFUSAL

        # Acknowledge the update only. No message or button claim: a fresh press can retry.
        _answer(service, callback.callback_id, WORKTREE_REFUSAL)
        return True
    if after_model and isinstance(result, RejectedAdmission):
        if result.reason == "persistent_root_blocker":
            _answer(
                service, callback.callback_id, "Работа в корне проекта заблокирована. См. /status"
            )
            return True
        if result.reason == "codex_permission_selection_changed":
            _answer(service, callback.callback_id, "Профиль Codex изменился. Открой /new")
            return True
    if not admitted and not state.message_already_observed(callback.chat_id, callback.message_id):
        _answer(service, callback.callback_id, "Сессия как раз изменилась, нажми ещё раз")
        return True
    if not admitted and not service._uses_external_outbox_sender():
        service._deliver_embedded_blocker_notice(state)
    state.claim_callback(
        record, observer_agent_id=getattr(service, "ingress_identity", service.agent.agent_id)
    )
    try:
        service.telegram.call(
            "editMessageReplyMarkup",
            chat_id=callback.chat_id,
            message_id=callback.message_id,
            reply_markup=json.dumps(
                done_keyboard(label)
                if admitted
                else {
                    "inline_keyboard": [
                        [{"text": "✗ Hub не принял", "callback_data": HANDOFF_DONE_CALLBACK}]
                    ]
                },
                ensure_ascii=False,
            ),
        )
        service.telegram.answer_callback(
            callback.callback_id,
            ("Резюме передано" if after_model else "Новая сессия начата")
            if admitted
            else "Hub не принял сообщение, причина — в теме",
        )
    except TelegramError as error:
        # The press is already settled; a repeat is refused by the record.
        survived("session_handoff.markup", error)
    return True


@dataclass(frozen=True, slots=True)
class _Card:
    job: Any
    source: Any
    target: Any
    body: str
    labels: tuple[str, ...]


def _resolve(
    state: Any,
    chat_id: int,
    thread_id: int,
    card_id: int,
    topic: Any,
    topic_id: int,
    project_id: str,
    parsed: tuple[int, str] | None,
) -> tuple[_Card | None, str | None]:
    """The delivered card and its saved answer, or the plain reason it cannot act now."""
    control = _delivered_control(state, chat_id, thread_id, card_id)
    if (
        control is None
        or topic is None
        or topic.topic_id != topic_id
        or topic.project_id != project_id
        or (parsed is not None and (control[2] != parsed[1] or parsed[0] > len(control[1])))
    ):
        return None, STALE
    job_id, labels, _ = control
    try:
        job = state.get_provider_job(job_id)
        source = state.get_session(job.session_id)
    except StateError:
        return None, STALE
    extracted = _saved_options(_saved_answer(state, job_id), labels)
    if job.topic_id != topic_id or extracted is None:
        return None, STALE
    target = state.active_session(topic_id)
    if target and topic.active_agent_id != target.agent_id:
        return None, STALE
    refusal = _session_refusal(state, topic_id, job)
    if refusal is not None or target is None or not fits(extracted[0], labels):
        return None, refusal or STALE
    return _Card(job, source, target, extracted[0], labels), None


def _await_variant(service: Any, callback: TopicCallback, record: str) -> bool:
    """«Свой вариант»: ask the owner to type it; no model, no session, no successor.

    The card is spent and one passive mark says that the owner's next plain text
    in this topic is the variant (``custom_choice_wait``).
    """
    observer = getattr(service, "ingress_identity", service.agent.agent_id)
    # The mark first: a crash between the two leaves a usable card and a harmless mark.
    open_wait(
        service.state, callback.chat_id, callback.thread_id, callback.message_id, observer=observer
    )
    service.state.claim_callback(record, observer_agent_id=observer)
    # Each call is best effort on its own, so an expired callback query cannot
    # swallow the prompt that tells the owner a variant is awaited.
    for call in (
        lambda: service.telegram.call(
            "editMessageReplyMarkup",
            chat_id=callback.chat_id,
            message_id=callback.message_id,
            reply_markup=json.dumps(done_keyboard(CUSTOM_CHOICE_LABEL), ensure_ascii=False),
        ),
        lambda: service.telegram.answer_callback(callback.callback_id, VARIANT_PROMPT),
        lambda: service.telegram.send_html(
            callback.chat_id, callback.thread_id, VARIANT_PROMPT_HTML
        ),
    ):
        try:
            call()
        except TelegramError as error:
            survived("session_handoff.markup", error)
    return True


def handle_custom_variant(
    service: Any, message: TopicMessage, topic: Any, project_id: str, *, plain_text: bool
) -> bool | None:
    """The owner's next input while a «Свой вариант» of a handoff card is pending.

    ``None`` lets the input continue as ordinary input; a boolean is the final
    answer for this update. ``plain_text`` is false for attachments, forwards and
    commands, which are never taken as the variant.
    """
    state = service.state
    observer = getattr(service, "ingress_identity", service.agent.agent_id)
    card_id = pending_card(state, message.chat_id, message.thread_id)
    if card_id is None:
        return None
    if message.message_id < card_id:
        # Sent before the owner saw this card, so it cannot be the answer to it.
        return None
    enabled = getattr(service.config, "session_handoff", False)
    if not plain_text or not message.text.strip():
        if enabled and remind_once(
            state, message.chat_id, message.thread_id, card_id, observer=observer
        ):
            service._send_text(message, VARIANT_NEEDS_TEXT)
        return None
    if (handled := pair_variant(service, message, topic, card_id)) is not None:
        return handled
    if not enabled:
        # Only an ordinary wait can be retired by falling through to the primary.
        close_wait(state, message.chat_id, message.thread_id, card_id, observer=observer)
        return None
    card, refusal = _resolve(
        state, message.chat_id, message.thread_id, card_id, topic, topic.topic_id, project_id, None
    )
    if card is not None and (
        not getattr(service.config, "session_handoff", False)
        or card.target.session_id != card.job.session_id
    ):
        # Setting switched off, or an empty model successor is active: the card cannot act.
        card = None
        refusal = STALE
    if card is None:
        if refusal in TRANSIENT_REFUSALS:
            # Nothing is lost: the owner may send the variant again once the work settles.
            if state.claim_message(message.chat_id, message.message_id, observer_agent_id=observer):
                service._send_text(
                    message,
                    f"Новая сессия сейчас невозможна: {TRANSIENT_REFUSALS[str(refusal)]}. "
                    "Напишите вариант ещё раз позже.",
                )
            return True
        # The card can no longer act: the pending mark is void, the text is ordinary input.
        close_wait(state, message.chat_id, message.thread_id, card_id, observer=observer)
        return None
    if not variant_fits(card.body, card.labels, message.text):
        if state.claim_message(message.chat_id, message.message_id, observer_agent_id=observer):
            service._send_text(
                message, "Вариант слишком длинный вместе с handoff. Напишите короче."
            )
        return True
    text = variant_request_text(card.body, card.labels, message.text)
    result = controller_provider_admission(service, message, card.target).admit(
        DurableAdmissionRequest(
            message=message,
            topic=topic,
            session=card.target,
            prompt=text,
            session_handoff=HandoffAdmission(
                card.source.session_id, card.job.topic_sequence, card.job.job_id
            ),
        )
    )
    if isinstance(result, DuplicateAdmission):
        return True
    if isinstance(result, DurableAdmissionFailure):
        # The mark stays and Telegram redelivers the text, as for any ordinary input.
        from .service import QueueAcceptanceError

        raise QueueAcceptanceError("handoff variant admission did not commit") from result.error
    if isinstance(result, RejectedAdmission) and not state.message_already_observed(
        message.chat_id, message.message_id
    ):
        if result.reason == "topic_worktree":
            from .topic_workspaces import WORKTREE_REFUSAL

            return service._refuse_claimed(message, WORKTREE_REFUSAL)
        service._send_text(message, "Сессия как раз изменилась, напишите вариант ещё раз")
        return True
    close_wait(state, message.chat_id, message.thread_id, card_id, observer=observer)
    if isinstance(result, CommittedAdmission):
        preview = " ".join(message.text.split())
        if len(preview) > 120:
            preview = preview[:119] + "…"
        service._send_text(message, f"Принят ваш вариант: «{preview}». Новая сессия начата.")
    else:
        if not service._uses_external_outbox_sender():
            service._deliver_embedded_blocker_notice(state)
        service._send_text(message, "Hub не принял вариант, причина — в теме")
    return True


def _saved_options(
    saved: str | None, labels: tuple[str, ...]
) -> tuple[str, tuple[str, ...]] | None:
    """The saved answer and options, if they are those of the delivered control.

    Cards delivered before options were numbered keep their stored labels, so the
    old grammar is accepted for them.
    """
    if saved is None:
        return None
    for normalize in (True, False):
        extracted = extract_handoff(saved, normalize=normalize)
        if extracted is not None and extracted[1] == labels:
            return extracted
    return None


def _session_refusal(state: Any, topic_id: int, job: Any) -> str | None:
    """Plain reasons why this press cannot replace the session now, or None."""
    active = state.active_session(topic_id)
    if active is None or (
        active.session_id != job.session_id
        and not is_model_handoff_successor(
            state._connection, state.get_session(job.session_id), active
        )
    ):
        if state.get_session(job.session_id).status == "satellite":
            return OLD_PAIR
        return "Кнопка относится к прошлой сессии: в теме уже другая сессия"
    if has_later_handoff_input(
        state._connection,
        topic_id,
        HandoffAdmission(job.session_id, job.topic_sequence, job.job_id),
    ):
        return "После этого ответа в сессии уже была работа, кнопка устарела"
    if active.writer_mode != "telegram":
        return LOCAL_WRITER
    if state.topic_has_running_dispatch(topic_id) or state.topic_has_pending_provider_job(topic_id):
        return WORK_RUNNING
    return None


def _delivered_control(
    state: Any, chat_id: int, thread_id: int, message_id: int
) -> tuple[str, tuple[str, ...], str] | None:
    """The source job, options and binding of the exact delivered handoff control.

    Exactly one delivered part may carry the pressed message id, it must be the
    last part of its answer (where Hub puts the control) and its stored binding
    must be that job's own binding. Anything else refuses; there is no fallback.
    """
    rows = state._connection.execute(
        """SELECT outbox.job_id, parts.telegram_html,
                  parts.part_index = (SELECT MAX(last.part_index) FROM telegram_outbox_parts last
                                      WHERE last.outbox_id = parts.outbox_id)
           FROM telegram_outbox_parts parts
           JOIN telegram_outbox outbox ON outbox.outbox_id = parts.outbox_id
           WHERE outbox.chat_id = ? AND outbox.thread_id = ?
             AND parts.telegram_message_id = ? AND parts.delivered_at IS NOT NULL""",
        (chat_id, thread_id, message_id),
    ).fetchall()
    if len(rows) != 1 or not rows[0][2]:
        return None
    job_id = str(rows[0][0])
    parsed = parse_handoff_part(str(rows[0][1]))
    if parsed is None or parsed[1] != handoff_binding(job_id):
        return None
    return job_id, parsed[0], parsed[1]


def _saved_answer(state: Any, job_id: str) -> str | None:
    row = state._connection.execute(
        "SELECT visible_response FROM provider_job_results WHERE job_id = ?", (job_id,)
    ).fetchone()
    return None if row is None else str(row[0])


def _recorded(state: Any, record: str) -> bool:
    return (
        state._connection.execute(
            "SELECT 1 FROM observed_callbacks WHERE callback_id = ?", (record,)
        ).fetchone()
        is not None
    )


def _answer(service: Any, callback_id: str, text: str) -> None:
    try:
        service.telegram.answer_callback(callback_id, text)
    except TelegramError as error:
        survived("session_handoff.markup", error)


__all__ = ["handle_session_handoff"]
