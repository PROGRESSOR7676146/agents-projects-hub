"""Compatibility reader only: finish already accepted waits and closeouts (ADR 0131)."""

from __future__ import annotations

import json
import re
import sqlite3
from typing import Any

from .controller_admission import controller_provider_admission
from .custom_choice_wait import mark_wait_in_transaction
from .diagnostic_log import survived
from .paired_handoff import CLOSE_PREFIX, name
from .paired_handoff_state import (
    Card,
    Refusal,
    begin,
    checkpoint,
    choice_key,
    delivered_pair,
    finish,
    resolve,
)
from .project_resolution import ProjectResolutionError, resolve_project_context
from .state_errors import StateError
from .state_values import _now
from .telegram import TelegramError, TopicMessage

_REASONS = {
    "changed": "Сессии или настройки изменились. Запросите новое резюме.",
    "later": "После резюме уже была новая работа. Запросите новое резюме.",
    "busy": "Ещё идёт работа или доставка. Повторите после завершения.",
    "writer": "Сессией владеет терминал. Верните её в Telegram и повторите.",
    "report": "Завершение не подтверждено. Новая сессия не создана.",
    "failed": "Завершение прервано или результат неизвестен. Новая сессия не создана.",
    "disabled": "Продолжение выключено в настройках Hub.",
    "length": "Вариант слишком длинный. Напишите короче.",
    "guard": "Продолжение сейчас невозможно. Проверьте /status.",
    "choice": "Сначала выберите агента на карточке.",
    "used": "Кнопка уже использована",
    "receipt": "Не удалось проверить доставку карточки.",
}


def _edit(
    service: Any, chat: int, card: int, text: str, keys: dict[str, object] | None = None
) -> None:
    try:
        service.telegram.call(
            "editMessageText",
            chat_id=chat,
            message_id=card,
            text=text,
            reply_markup=json.dumps(keys or {"inline_keyboard": []}, ensure_ascii=False),
        )
    except TelegramError as exc:
        survived("handoff.pair_edit", exc)


def _refuse(service: Any, topic: Any, card_id: int, code: str, *, terminal: bool = False) -> None:
    service.state.record_runtime_event(
        "hub", "warning", "handoff_refused", f"{code}:{topic.topic_id}:{card_id}"
    )
    if terminal:
        _edit(service, topic.chat_id, card_id, _REASONS[code])
    elif code not in ("used", "receipt") and service.state.claim_callback(
        f"pair-refusal:{topic.chat_id}:{card_id}:{code}", observer_agent_id="hub"
    ):
        try:
            service.telegram.send_html(topic.chat_id, topic.thread_id, _REASONS[code])
        except TelegramError as exc:
            survived("handoff.pair_notice", exc)


def _allowed(service: Any, topic: Any, owner: int, card: Card) -> None:
    config = service.config
    if not config.session_handoff or not config.hub_bot:
        raise Refusal("disabled")
    if (
        owner not in config.owner_user_ids
        or config.dispatch_mode != "queue"
        or config.queue_runtime != "external"
        or config.outbox_runtime != "external"
        or not {card.primary.agent_id, card.author.agent_id}.issubset(
            config.external_worker_agent_ids
        )
    ):
        raise Refusal("changed")
    try:
        for session in (card.primary, card.author):
            config.require_agent(session.agent_id)
    except (KeyError, ValueError) as exc:
        raise Refusal("changed") from exc


def _admission(service: Any, topic: Any, owner: int, card_id: int, session: Any) -> Any:
    message = TopicMessage(
        update_id=0,
        message_id=card_id,
        chat_id=topic.chat_id,
        thread_id=topic.thread_id,
        sender_id=owner,
        chat_title=topic.project_id,
        text="",
    )
    return controller_provider_admission(service, message, session)


def _stage(card: Card, side: int) -> str:
    chosen, closer = card.pair.parties(side)
    return f"{name(closer)} завершает работу. После подтверждения — новая сессия {name(chosen)}, основного агента темы."


def pair_variant(service: Any, message: TopicMessage, topic: Any, card_id: int) -> bool | None:
    """The poller must not advance past a text with an uncertain admission commit."""
    try:
        return _pair_variant(service, message, topic, card_id)
    except sqlite3.Error as exc:
        from .service import QueueAcceptanceError

        raise QueueAcceptanceError("paired variant admission unconfirmed") from exc


def _pair_variant(service: Any, message: TopicMessage, topic: Any, card_id: int) -> bool | None:
    state = service.state
    key = choice_key(topic, card_id)
    selected = checkpoint(state, key)
    owner = checkpoint(state, key + ":owner")
    if selected is None and owner is None and not delivered_pair(state, topic, card_id):
        return None
    if selected not in (2, 3) or not getattr(service.config, "session_handoff", False):
        # A damaged choice or a setting change cannot turn the expected reply
        # into input to the primary. Keep the wait, including across restart.
        if state.claim_message(message.chat_id, message.message_id, observer_agent_id="hub"):
            service._send_text(message, _REASONS["guard" if selected not in (2, 3) else "disabled"])
        return True
    if owner != message.sender_id:
        # Never turn another authorized sender's text into the selector's decision.
        if state.claim_message(message.chat_id, message.message_id, observer_agent_id="hub"):
            service._send_text(
                message,
                "Сообщение не принято: свой вариант вводит тот, кто выбрал продолжение. Повторите после завершения выбора.",
            )
        return True

    try:
        with state._immediate_transaction():
            selected = checkpoint(state, key)
            if selected not in (2, 3):
                raise Refusal("receipt")
            side = selected - 2
            card = resolve(state, topic, card_id, None)
            _allowed(service, topic, message.sender_id, card)
            _, closer = card.sessions(side)
            begin(
                _admission(service, topic, message.sender_id, card_id, closer),
                topic,
                card,
                card_id,
                side,
                len(card.labels),
                message.sender_id,
                message,
            )
    except StateError as exc:
        code = exc.code if isinstance(exc, Refusal) else "guard"
        # Closing a stale wait without claiming the text would route a retry to the primary.
        with state._immediate_transaction():
            claimed = state._connection.execute(
                "INSERT INTO observed_messages VALUES (?, ?, 'hub', ?) "
                "ON CONFLICT(chat_id, message_id) DO NOTHING",
                (message.chat_id, message.message_id, _now()),
            ).rowcount
            if claimed and code not in ("busy", "writer", "length", "guard"):
                mark_wait_in_transaction(
                    state, message.chat_id, message.thread_id, card_id, opening=False
                )
        if claimed:
            service._send_text(message, _REASONS[code])
        return True
    _edit(service, message.chat_id, card_id, _stage(card, side))
    service._send_text(
        message, f"Принят ваш вариант: «{message.text[:120]}». " + _stage(card, side)
    )
    return True


def settle_closeouts(service: Any) -> None:
    """Only an explicit closeout checkpoint can authorize the second leg, never a report alone."""
    if not getattr(getattr(service, "config", None), "hub_bot", None):
        return
    try:
        _drain(service)
    except (sqlite3.Error, StateError) as exc:
        # A transaction with an uncertain commit is resolved by the next checkpoint read.
        # Do not let it take down the Controller or retry Telegram delivery.
        survived("handoff.settle", exc)


def _drain(service: Any) -> None:
    state = service.state
    db = state._connection
    # Bound synchronous project/Git validation to one intent per successful poll.
    pending = db.execute(
        """SELECT c.checkpoint_key,c.integer_value,j.job_id FROM runtime_checkpoints c
        JOIN provider_jobs j ON j.job_id=substr(c.checkpoint_key,?)
        LEFT JOIN telegram_outbox o ON o.job_id=j.job_id
        WHERE c.checkpoint_key GLOB ? AND (j.status IN ('completed','failed','cancelled','indeterminate')
        OR o.status IN ('unknown','failed')) ORDER BY c.updated_at,c.checkpoint_key LIMIT 1""",
        (len(CLOSE_PREFIX) + 1, CLOSE_PREFIX + "*"),
    ).fetchall()
    for key, owner, job_id in pending:
        job = state.get_provider_job(job_id)
        topic = state.get_topic(job.topic_id)
        action = re.fullmatch(
            r"handoff-close:(-?\d+):(\d+):([01]):([0-6]):([0-9a-f]{24})", job.idempotency_key
        )
        if not action or int(action[1]) != topic.chat_id:
            # Never edit an unbound Telegram message or execute a damaged intent.
            with state._immediate_transaction():
                db.execute("DELETE FROM runtime_checkpoints WHERE checkpoint_key=?", (key,))
            state.record_runtime_event(
                "hub", "warning", "handoff_refused", f"invalid_intent:{topic.topic_id}"
            )
            continue
        card_id, side, index, token = int(action[2]), int(action[3]), int(action[4]), action[5]
        # Filesystem and Git checks must not hold the SQLite writer lock.
        try:
            resolve_project_context(
                service.config, state, chat_id=topic.chat_id, expected_project_id=topic.project_id
            )
            project_ok = True
        except ProjectResolutionError:
            project_ok = False
        code = None
        chosen = None
        with state._immediate_transaction():
            if checkpoint(state, key) != owner:
                continue
            db.execute("SAVEPOINT paired_rotation")
            try:
                current = state.get_provider_job(job_id)
                if not project_ok or current != job or topic != state.get_topic(job.topic_id):
                    raise Refusal("changed")
                if job.status != "completed":
                    raise Refusal("failed")
                card = resolve(state, topic, card_id, token, closing=job_id)
                _allowed(service, topic, owner, card)
                chosen, _ = card.sessions(side)
                finish(
                    _admission(service, topic, owner, card_id, chosen),
                    topic,
                    card,
                    job,
                    side,
                    index,
                )
            except StateError as exc:
                code = exc.code if isinstance(exc, Refusal) else "guard"
                db.execute("ROLLBACK TO paired_rotation")
            db.execute("RELEASE paired_rotation")
            db.execute("DELETE FROM runtime_checkpoints WHERE checkpoint_key=?", (key,))
        if code:
            _refuse(service, topic, card_id, code, terminal=True)
        elif chosen is not None:
            mixed = db.execute(
                "SELECT 1 FROM topics WHERE project_id=? AND chat_id<0 AND active_agent_id!=? LIMIT 1",
                (topic.project_id, chosen.agent_id),
            ).fetchone()
            _edit(
                service,
                topic.chat_id,
                card_id,
                f"Завершение подтверждено. Основной агент — {name(chosen.agent_id)}. Первое сообщение принято в новую сессию."
                + (
                    " После завершения задания выберите общего исполнителя проекта через /agent."
                    if mixed
                    else ""
                ),
            )
