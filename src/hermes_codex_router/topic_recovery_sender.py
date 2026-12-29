"""External sender only. No execution, private chat or session-control path."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Mapping

from .artifacts import artifact_spool_root, verify_spooled_artifact
from .delivery_receipts import DeliveryReceipts
from .delivery_retry import delivery_failure_phase, delivery_retry_delay
from .delivery_wait import delivery_wait_explanation
from .diagnostic_log import survived
from .hub_config import HubConfig
from .project_resolution import ProjectResolutionError, resolve_project_context
from .receipt_commit import commit_receipt
from .recovery_cards import Offer
from .reply_choices import CHOICE_PROMPT_HTML, keyboard, parse_choice_part
from .session_handoff import parse_handoff_part
from .state import HubState
from .task_lifecycle import TaskLifecycleNotice
from .telegram import TelegramError
from .topic_recovery_state import PREFIX, owners_key
from .uncertain_decision import parse_prompt_part

EXPIRED = "Действие больше недоступно. При необходимости ответьте в этой теме текстом."
_LABEL = "Копия\n"
_STATUS = {
    "offer": "Проверьте состояние доставки через /delivery и очередь через /status.",
    "ready": "Восстанавливаю ответ в этой теме.",
    "unknown": "Доставка части ответа не подтверждена. Автоматического повтора не будет.",
    "failed": "Не удалось доставить часть ответа. Повтор остановлен.",
    "complete": "Ответ восстановлен в этой теме.",
    "confirmed": "Telegram подтвердил доставку ответа.",
    "obsolete": "Предупреждение больше не действует.",
    "original": "Telegram подтвердил отправку. Доставляю оставшиеся части.",
}


def _offer(offer: Offer) -> tuple[str, dict[str, Any]]:
    lines = ["⏳ Запросы в этой теме ждут." if offer.blocked else "Работа в теме продолжается."]
    if offer.text_prefix:
        lines.append("Текст доставлен.")
    elif offer.first > 1:
        lines.append(f"Подтверждено частей — {offer.first - 1} из {offer.last}.")
    part = "вложения" if offer.document else "части ответа"
    lines.append(f"Telegram не подтвердил доставку {part} ({offer.first} из {offer.last}).")
    if offer.handoff_tail:
        lines.append("Кнопка новой сессии не отправлена. Старая кнопка не будет активирована.")
    elif offer.last > offer.first:
        lines.append(f"Ещё не отправлено частей — {offer.last - offer.first}.")
    if offer.legacy:
        lines.append("Отправим одну помеченную копию. Возможен дубль.")
        if offer.last > offer.first and not offer.handoff_tail:
            lines.append("После подтверждения дошлём оставшиеся части.")
        return "\n".join(lines), {
            "inline_keyboard": [
                [{"text": "Повторить отправку и продолжить", "callback_data": PREFIX + offer.token}]
            ]
        }
    lines.append(
        "Продолжить или дослать — оба варианта сразу снимают эту блокировку очереди и смены сессии. "
        "Задачу заново не запускаем."
    )
    lines.append(
        "При досылке отправим одну помеченную копию. Возможен дубль."
        + (
            " После подтверждения дошлём остаток."
            if offer.last > offer.first and not offer.handoff_tail
            else ""
        )
    )
    actions = [
        ("continue", "▶️ Продолжить без повтора"),
        ("resend", "📤 Дослать с возможным дублем"),
    ]
    if offer.private:
        lines.append(
            "Личная копия — только текст, без вложений. На очередь и смену сессии не влияет."
        )
        actions.append(("private", "Текст в личные сообщения"))
    return "\n".join(lines), {
        "inline_keyboard": [
            [{"text": label, "callback_data": PREFIX + action + ":" + offer.token}]
            for action, label in actions
        ]
    }


def send_warning(state: HubState, config: HubConfig, hub: Any, notice: TaskLifecycleNotice) -> int:
    """Render both the warning and successor notices using the sender's actual capabilities."""
    bot = config.hub_bot
    recovery = state.delivery.recovery
    queued = notice.kind == "queued"
    text, markup = notice.telegram_html, None
    if queued:
        text = delivery_wait_explanation(hub_owner_recovery_enabled=False)
    if config.hub_delivery_hold_recovery_enabled and bot and bot.telegram_user_id and notice.job_id:
        now = datetime.fromisoformat(notice.updated_at)
        outbox = notice.event_key.removeprefix("delivery-repair:")
        if queued:
            target = recovery.cards.target(notice.job_id)
            outbox = target["outbox_id"] if target else ""
            if target and not recovery.cards.warning(outbox):
                state.delivery.prepare_delivery_wait_notices(
                    state.task_notices,
                    sender_agent_ids=(target["sender_agent_id"],),
                    now=now,
                    hub_owner_recovery_enabled=True,
                )
            warning = recovery.cards.warning(outbox)
            chat = str(notice.chat_id)
            text = "Запрос ждёт решения о доставке. Для этого ответа быстрые действия недоступны."
            if not target:
                text = "Это ожидание доставки уже снято. Состояние очереди — /status."
            elif warning and warning[1] and chat.startswith("-100") and chat[4:].isdigit():
                text += f' <a href="https://t.me/c/{chat[4:]}/{warning[1]}">Открыть управление</a> и ответить /delivery.'
            else:
                text += " Проверьте состояние очереди через /status."
        offer = recovery.initial_offer(
            notice.notice_id, outbox, bot.telegram_user_id, config.owner_user_ids, now
        )
        if offer:
            text, markup = _offer(offer)
    return hub.send_html(
        notice.chat_id,
        notice.thread_id,
        text,
        reply_markup=markup,
        reply_to_message_id=notice.reply_to_message_id,
    )


def _edit(state: HubState, hub: Any, row: sqlite3.Row, now: datetime) -> bool:
    recovery = state.delivery.recovery
    card = None
    if not recovery.reserve_edit(row, now):
        card = recovery.cards.reserve(row, now)
        if card is None:
            return False
    message = card["telegram_message_id"] if card else row["message_id"]
    if message is None:
        recovery.finish_edit(row, now)
        return True
    text = _STATUS[row["state"]]
    decision = recovery.cards.decision(row["source"])
    if decision == "continue":
        text = "Продолжаем без повтора. Доставка остаётся неподтверждённой."
    if decision:
        text += " Эта доставка больше не блокирует очередь и смену сессии."
    markup: dict[str, Any] = {"inline_keyboard": []}
    if row["state"] == "offer":
        notice = card["notice_id"] if card else row["notice_id"]
        offer = recovery.edit_offer(row, notice, now)
        if offer:
            text, markup = _offer(offer)
    retry = False
    due = now
    try:
        hub.call(
            "editMessageText",
            chat_id=row["chat_id"],
            message_id=message,
            text=text,
            reply_markup=json.dumps(markup, ensure_ascii=False),
        )
    except Exception as error:
        if not isinstance(error, TelegramError) or not error.message_not_modified:
            retry = True
            edits = card["edits"] if card else row["edits"]
            due = now + timedelta(seconds=delivery_retry_delay(error, edits + 1))
            survived("topic_recovery.edit", error)
    if card:
        recovery.cards.finish(card, due, retry)
    else:
        recovery.finish_edit(row, due, retry=retry)
    return True


def deliver_recovery(
    state: HubState, config: HubConfig, bots: Mapping[str, Any], now: datetime
) -> bool:
    hub = config.hub_bot
    if not config.hub_delivery_hold_recovery_enabled or hub is None or hub.telegram_user_id is None:
        return False
    recovery = state.delivery.recovery
    row = recovery.next_action(now)
    if row is None:
        return False
    if (
        row["bot"] != hub.telegram_user_id
        or row["owners"] != owners_key(config.owner_user_ids)
        or row["agent"] not in bots
    ):
        return False
    try:
        project = resolve_project_context(
            config, state, chat_id=row["chat_id"], expected_project_id=row["project_id"]
        )
    except ProjectResolutionError:
        return False
    if row["scope"] != "root:" + str(project.project.root):
        return False
    row = recovery.reconcile(row, now)
    if row["state"] != "ready" or row["due"] > now.isoformat():
        return _edit(state, bots["hub"], row, now)
    first = row["next_part"] == row["first_part"]
    part = state.delivery.get_outbox_parts(row["outbox_id"])[row["next_part"] - 1]
    sender = row["agent"]
    kind = "copy" if first else "tail"
    body = part.telegram_html
    markup = None
    binding = None
    path = None
    if part.part_type == "document":
        try:
            if (
                not part.file_path
                or not part.file_name
                or part.file_size is None
                or not part.file_sha256
            ):
                raise ValueError("incomplete recovery document")
            path = Path(part.file_path)
            verify_spooled_artifact(
                path,
                artifact_spool_root(config.state_path),
                expected_size=part.file_size,
                expected_sha256=part.file_sha256,
            )
        except Exception as error:
            recovery.fail(row, now)
            survived("topic_recovery.document", error)
            return True
    elif (choice := parse_choice_part(body)) is not None:
        # An ambiguous original keyboard might already have been used. Never
        # mint a second productive card under a different Telegram message ID.
        sender = "hub"
        if not first and state.delivery.choice_is_current(row["job_id"], choice[1]):
            binding = choice[1]
            markup = keyboard(*choice)
            body = CHOICE_PROMPT_HTML
        else:
            body = EXPIRED
            if not first:
                kind = "expired"
    elif parse_handoff_part(body) is not None or parse_prompt_part(body) is not None:
        # These need the original outbox's exact receipt for callback authority.
        sender, body = "hub", EXPIRED
        if not first:
            kind = "expired"
    elif part.part_type != "text":
        recovery.fail(row, now)
        return True
    if first:
        # The normal text splitter reserves six characters. A long escaped
        # filename can exceed the caption budget. The attachment keeps its name.
        body = "Копия" if path is not None and len(_LABEL + body) > 1024 else _LABEL + body
    payload = DeliveryReceipts.binding_hash(
        dict(text=body, markup=markup, file=part.file_sha256, name=part.file_name)
    )
    attempt = recovery.fence(row, sender, kind, payload, now, binding)
    if attempt is None:
        return False
    chat, thread = row["chat_id"], row["thread_id"]
    try:
        if path is not None:
            message = bots[sender].send_document(
                chat, thread, path, caption=body, file_name=part.file_name
            )
        else:
            message = bots[sender].send_html(chat, thread, body, reply_markup=markup)
    except Exception as error:
        phase = delivery_failure_phase(error)
        if phase != "unknown":
            recovery.finish(
                attempt,
                None,
                now,
                failure="unsent" if phase == "proven_not_sent" else "rejected",
                retry_after=delivery_retry_delay(error, 1),
            )
        survived("topic_recovery.send", error)
        return True
    commit_receipt(lambda: recovery.finish(attempt, message, now), operation="final")
    return True
