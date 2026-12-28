"""Edit a receipted decision card from durable facts. Never send or invoke work."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from .delivery_retry import delivery_retry_delay
from .diagnostic_log import survived
from .state import HubState
from .telegram import TelegramError, TopicCallback
from .uncertain_decision import (
    PROMPT_HTML,
    keyboard,
    parse_callback,
    parse_prompt_part,
    snapshot_binding,
)
from .uncertain_decision_state import UncertainDecisionState


@dataclass(frozen=True)
class View:
    text: str
    markup: dict[str, object] | None = None
    watch: bool = False


def _phase(prefix: str, status: str) -> View:
    phases = {
        "queued": "в очереди",
        "retry_wait": "ожидает следующей попытки",
        "leased": "готовится к запуску",
        "executing": "выполняется",
        "result_ready": "ответ сохранён, ожидается доставка",
        "completed": "работа завершена",
        "cancelled": "работа отменена",
        "failed": "ошибка при выполнении. Проверьте /status",
        "interrupted": "работа прервана. Проверьте /status",
        "indeterminate": "итог не подтверждён. Проверьте /status перед продолжением",
    }
    return View(
        prefix + phases.get(status, "проверьте /status") + ".",
        watch=status
        in {"queued", "retry_wait", "leased", "executing", "result_ready", "indeterminate"},
    )


def _followup(row: sqlite3.Row, prefix: str, status: str) -> View:
    if status == "indeterminate":
        if row["followup_terminal"]:
            return _phase(prefix, row["followup_terminal"])
        if row["followup_resolved"]:
            return View(prefix + "ожидание решения снято. Проверьте итог через /status.")
    return _phase(prefix, status)


def _held(state: HubState, row: sqlite3.Row) -> View:
    if row["hold"] == "cancelled" or row["status"] == "cancelled":
        return View("Запрос отменён.")
    if row["hold"] == "confirmed":
        return _followup(row, "Запуск подтверждён. Состояние — ", row["status"])
    if row["status"] not in {"queued", "retry_wait"} or row["hold"] != "pending":
        return _phase("Состояние запроса — ", row["status"])
    job = row["job_id"]
    actions = [{"text": "Отменить запрос", "callback_data": f"bh:x:{job}"}]
    blocker = state.root_blocker_for_topic(row["topic_id"])
    if (
        row["session_status"] not in ("active", "satellite")
        or row["generation"] != row["session_generation"]
    ):
        why = "Сессия изменилась. Отмените запрос и отправьте его в нужной сессии."
    elif blocker:
        why = {
            "local": "Верните управление из локального клиента через /return.",
            "terminal": "Освободите терминал через /release.",
            "uncertain": "Сначала проверьте исход предыдущего хода через /status.",
            "control": "Дождитесь завершения операции управления. Проверьте /status.",
            "scope_unconfirmed": "Проверьте привязку рабочей папки через /status.",
        }[blocker.kind]
        original = json.loads(row["held_markup"] or "{}")
        for group in original.get("inline_keyboard", []):
            for button in group:
                if "url" in button and row["blocker_topic_id"] == blocker.topic_id:
                    actions.append(button)
    else:
        why = "Можно подтвердить запуск или отменить запрос."
        actions.insert(0, {"text": "Подтвердить запуск", "callback_data": f"bh:c:{job}"})
    return View("Запрос на паузе. " + why, {"inline_keyboard": [[a] for a in actions]}, True)


def _prompt(state: HubState, row: sqlite3.Row, snapshot: str, refusal: str | None) -> View | None:
    if row["decision"] == "inspect_and_continue":
        return _followup(row, "Проверка и продолжение — ", row["child_status"])
    if row["decision"] == "close_without_retry":
        return View("Закрыто без повтора. Итог прерванного хода остался неизвестным.")
    if row["terminal"]:
        outcome = {
            "completed": "завершён",
            "failed": "завершился с ошибкой",
            "interrupted": "прерван",
        }[row["terminal"]]
        return View(f"Исход подтверждён. Ход {outcome}. Повтора не будет.")
    if row["resolution"]:
        return View(
            {
                "acknowledged": "Закрыто локально без повтора. Итог хода неизвестен.",
                "superseded": "Решено локально. Запрос заменён другим.",
                "externally_completed": "Локально подтверждено выполнение вне Hub.",
            }[row["resolution"]]
        )
    if row["status"] != "indeterminate":
        return _phase("Состояние задачи — ", row["status"])
    if (
        row["session_status"] != "active"
        or row["writer_mode"] != "telegram"
        or row["generation"] != row["session_generation"]
        or snapshot
        != snapshot_binding(row["job_id"], row["session_id"], row["generation"], row["native"])
        or UncertainDecisionState(state).correction_linked(row["job_id"])
    ):
        return View(
            "Кнопки устарели. Сессия изменилась. Проверьте /status в этой теме.", watch=True
        )
    if refusal == "binding":
        return View(
            "Решение не принято. Проверьте рабочую папку через /status и повторите выбор.",
            keyboard(snapshot),
            True,
        )
    if refusal:
        reason = {
            "busy": "Рабочая папка была занята. Проверьте /status и повторите выбор позже.",
            "tail": "Есть подтверждённые запросы перед проверкой. Доступно закрытие без повтора.",
            "control": "Дождитесь завершения операции управления и повторите выбор.",
        }[refusal]
        buttons: dict[str, object] = keyboard(snapshot)
        if refusal == "tail":
            buttons = {
                "inline_keyboard": [
                    [{"text": "Закрыть без повтора", "callback_data": f"ud:x:{snapshot}"}]
                ]
            }
        return View("Продолжение не запущено. " + reason, buttons, True)
    return None


_FACTS = """
SELECT c.*, j.topic_id, j.status, j.session_id, j.session_generation,
       s.status session_status, s.generation, s.provider_session_id native, s.writer_mode,
       d.decision, child.status child_status, r.resolution, e.terminal_status terminal,
       h.decision hold, b.reply_markup_json held_markup, b.blocker_topic_id, p.telegram_html marker,
       followup.terminal_status followup_terminal, resolved.job_id followup_resolved
FROM decision_card_edits c JOIN provider_jobs j USING(job_id)
JOIN topics t ON t.topic_id=j.topic_id AND t.chat_id=c.chat_id AND t.thread_id=c.thread_id
JOIN agent_sessions s ON s.session_id=j.session_id AND s.topic_id=j.topic_id
LEFT JOIN provider_job_owner_decisions d ON d.job_id=j.job_id
LEFT JOIN provider_jobs child ON child.job_id=d.continuation_job_id
LEFT JOIN provider_turn_terminal_evidence followup ON followup.job_id=
    CASE WHEN c.kind='held' THEN j.job_id ELSE child.job_id END
LEFT JOIN provider_job_resolutions resolved ON resolved.job_id=
    CASE WHEN c.kind='held' THEN j.job_id ELSE child.job_id END
LEFT JOIN provider_job_resolutions r ON r.job_id=j.job_id
LEFT JOIN provider_turn_terminal_evidence e ON e.job_id=j.job_id
LEFT JOIN provider_job_holds h ON h.job_id=j.job_id
LEFT JOIN hub_blocker_outbox b ON c.kind='held' AND b.event_key='held:'||j.job_id
    AND b.kind='held' AND b.job_id=j.job_id AND b.status='delivered'
    AND b.chat_id=c.chat_id AND b.thread_id=c.thread_id AND b.telegram_message_id=c.message_id
LEFT JOIN telegram_outbox o ON c.kind='prompt' AND o.job_id=j.job_id AND o.purpose='execution_notice'
    AND o.chat_id=c.chat_id AND o.thread_id=c.thread_id
LEFT JOIN telegram_outbox_parts p ON p.outbox_id=o.outbox_id AND p.telegram_message_id=c.message_id
    AND p.receipt_validation_version=1 AND p.part_type='text'
    AND p.part_index=(SELECT MAX(last.part_index) FROM telegram_outbox_parts last WHERE last.outbox_id=o.outbox_id)
WHERE c.kind=? AND c.job_id=? AND j.chat_id=c.chat_id
    AND (b.outbox_id IS NOT NULL OR p.outbox_id IS NOT NULL)
"""


def _matches(row: sqlite3.Row, callback: TopicCallback, snapshot: str | None) -> bool:
    if row["thread_id"] != callback.thread_id:
        return False
    if row["kind"] == "held":
        return callback.data in ("bh:c:" + row["job_id"], "bh:x:" + row["job_id"])
    parsed = parse_callback(callback.data)
    return parsed is not None and parsed[1] == snapshot


def deliver_card(
    state: HubState,
    telegram: Any,
    *,
    now: datetime | None = None,
    callback: TopicCallback | None = None,
    refusal: str | None = None,
    chat_registered: Callable[[int, str], bool] | None = None,
    prompts_enabled: bool = True,
) -> bool:
    """Reserve an exact edit. Re-read on every attempt, including after a crash."""
    now = now or datetime.now(timezone.utc)
    current = now.isoformat()
    db = state._connection
    if callback is None:
        where = "due<=? AND until_at<=? ORDER BY due LIMIT 1"
        args = (current, current)
    else:
        where = "chat_id=? AND message_id=?"
        args = (callback.chat_id, callback.message_id)
    select = f"SELECT kind,job_id FROM decision_card_edits WHERE {where}"
    if not (target := db.execute(select, args).fetchone()):
        return False
    key = tuple(target)
    if chat_registered:
        identity = db.execute(
            """SELECT c.chat_id,t.project_id FROM decision_card_edits c
               JOIN provider_jobs j USING(job_id) JOIN topics t ON t.topic_id=j.topic_id
               WHERE c.kind=? AND c.job_id=?""",
            key,
        ).fetchone()
        if identity and identity[0] < 0 and not chat_registered(*identity):
            with state._immediate_transaction():
                db.execute(
                    """UPDATE decision_card_edits SET due=?
                           WHERE kind=? AND job_id=? AND due<=? AND until_at<=?""",
                    ((now + timedelta(minutes=5)).isoformat(), *key, current, current),
                )
            return False
    with state._immediate_transaction():
        row = db.execute(_FACTS, key).fetchone()
        if row is None:
            db.execute("UPDATE decision_card_edits SET due=NULL WHERE kind=? AND job_id=?", key)
            return False
        snapshot = parse_prompt_part(row["marker"] or "")
        if row["kind"] == "prompt" and not snapshot:
            db.execute("UPDATE decision_card_edits SET due=NULL WHERE kind=? AND job_id=?", key)
            return False
        if callback:
            if not _matches(row, callback, snapshot):
                return False
            db.execute(
                "UPDATE decision_card_edits SET refusal=?,due='' WHERE kind=? AND job_id=?",
                (refusal, *key),
            )
        elif row["due"] is None or row["due"] > current:
            return False
        if row["until_at"] > current:
            return False
        view = (
            _prompt(state, row, snapshot, refusal if callback else row["refusal"])
            if snapshot
            else _held(state, row)
        )
        if snapshot and not prompts_enabled and (view is None or view.markup):
            view = View("Решение кнопкой отключено. Проверьте /status.", watch=True)
        if snapshot and view is None and (row["shown"] is not None or row["lease"]):
            # A temporary writer or executor change can become valid again. Only
            # the exact original session, generation and native snapshot reach here.
            view = View(PROMPT_HTML, keyboard(snapshot), True)
        next_check = (
            (now + timedelta(seconds=10)).isoformat() if view is None or view.watch else None
        )
        markup = json.dumps(
            view.markup if view and view.markup else {"inline_keyboard": []},
            ensure_ascii=False,
            sort_keys=True,
        )
        fingerprint = (
            hashlib.sha256((view.text + "\n" + markup).encode()).hexdigest() if view else None
        )
        if view is None or (row["shown"] == fingerprint and not row["lease"]):
            db.execute(
                "UPDATE decision_card_edits SET due=? WHERE kind=? AND job_id=?", (next_check, *key)
            )
            return False
        token = uuid.uuid4().hex
        db.execute(
            """UPDATE decision_card_edits SET lease=?,until_at=?,due=?
                      WHERE kind=? AND job_id=?""",
            (token, (now + timedelta(seconds=90)).isoformat(), current, *key),
        )
    retry = False
    try:
        telegram.call(
            "editMessageText",
            chat_id=row["chat_id"],
            message_id=row["message_id"],
            text=view.text,
            parse_mode="HTML",
            reply_markup=markup,
        )
    except Exception as error:
        if not isinstance(error, TelegramError) or not error.message_not_modified:
            retry = True
            delay = delivery_retry_delay(error, row["attempts"] + 1)
            next_check = (now + timedelta(seconds=delay)).isoformat()
            survived("uncertain_decision.markup", error)
    with state._immediate_transaction():
        db.execute(
            """UPDATE decision_card_edits SET lease=NULL,until_at='',
                       due=CASE WHEN due='' THEN '' ELSE ? END, attempts=?, shown=?
                       WHERE kind=? AND job_id=? AND lease=?""",
            (
                next_check,
                row["attempts"] + 1 if retry else 0,
                # NULL means untouched. An ambiguous edit may have replaced the old
                # view, so even returning to the preceding view must issue an edit.
                "" if retry else fingerprint,
                *key,
                token,
            ),
        )
    return True
