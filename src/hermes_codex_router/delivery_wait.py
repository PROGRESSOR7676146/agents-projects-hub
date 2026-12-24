"""Delivery-blocker observations, never delivery or execution authority."""

from __future__ import annotations

import sqlite3
from datetime import datetime
from typing import TYPE_CHECKING

from .delivery_hold_predicates import job_blocks_topic_fifo
from .delivery_policy_predicates import recovered_final, standing_final_release

if TYPE_CHECKING:
    from .task_lifecycle import TaskLifecycleState


def delivery_wait_explanation(*, hub_owner_recovery_enabled: bool) -> str:
    """Describe only recovery controls that this notice can actually offer."""
    action = (
        "Чтобы продолжить без подтверждённой доставки, ответьте /delivery на это сообщение."
        if hub_owner_recovery_enabled
        else "Продолжить без подтверждённой доставки можно только на компьютере (delivery-hold)."
    )
    return (
        "📭 Прежний ответ сохранён, но его доставка в Telegram не подтверждена; "
        "следующие запросы в этой теме ждут. Повторно не отправляем и работу не повторяем.\n"
        + action
    )


GAP_KEY_PREFIX = "delivery-gap:"


def delivery_gap_explanation(*, hub_owner_recovery_enabled: bool) -> str:
    """Visible record that a final answer is unconfirmed while the topic keeps working."""
    action = (
        "Чтобы получить копию в личные сообщения, ответьте /delivery на это сообщение."
        if hub_owner_recovery_enabled
        else "Копию можно получить только на компьютере (delivery-hold)."
    )
    return (
        "📭 Один из прежних ответов сохранён, но его доставка в Telegram не подтверждена. "
        "Работа в этой теме продолжается; повторно не отправляем и работу не повторяем.\n" + action
    )


# Queue observations do not know the sender configuration. Render the controls at send time.
DELIVERY_WAIT_EXPLANATION = (
    "Прежний ответ сохранён, доставка не подтверждена. "
    "Для продолжения без подтверждённой доставки нужно решение владельца. "
    "Повторно не отправляем и работу не повторяем."
)


def queued_delivery_target(db: sqlite3.Connection, job_id: str | None) -> sqlite3.Row | None:
    """Resolve the first effective predecessor again, including for pre-upgrade notices."""
    return db.execute(
        f"""SELECT o.outbox_id,o.job_id,o.chat_id,o.thread_id,o.sender_agent_id
        FROM provider_jobs waiting JOIN telegram_outbox o ON o.job_id=(
          SELECT j.job_id FROM provider_jobs j WHERE j.topic_id=waiting.topic_id
          AND j.topic_sequence<waiting.topic_sequence AND {job_blocks_topic_fifo("j")}
          ORDER BY j.topic_sequence LIMIT 1)
        JOIN provider_jobs saved ON saved.job_id=o.job_id
        JOIN topics t ON t.topic_id=waiting.topic_id
        WHERE waiting.job_id=? AND waiting.status IN ('queued','retry_wait')
          AND saved.status='result_ready' AND o.status='unknown'
          AND waiting.chat_id=t.chat_id AND t.chat_id=o.chat_id AND t.thread_id=o.thread_id""",
        (job_id,),
    ).fetchone()


def _saved_unknown_result() -> str:
    return (
        f"NOT {recovered_final('o', include_decision=True)} AND "
        "o.status='unknown' AND j.status='result_ready' "
        "AND o.sender_agent_id=j.agent_id AND o.chat_id=j.chat_id "
        "AND t.chat_id=o.chat_id AND t.thread_id=o.thread_id "
        "AND t.thread_id>0 AND j.message_id>0 AND o.chat_id!=0 "
        "AND EXISTS (SELECT 1 FROM provider_job_results r WHERE r.job_id=j.job_id)"
    )


def _recoverable(*, dispatch: bool = False) -> str:
    statuses = "'delivered','unknown'" if dispatch else "'delivered','leased','unknown'"
    return f"""{_saved_unknown_result()} AND o.purpose='provider_result' AND o.chat_id<0
        AND EXISTS (SELECT 1 FROM telegram_send_attempts a WHERE a.target_kind='final'
                    AND a.target_id=o.outbox_id AND a.started_at=o.send_started_at)
        AND NOT EXISTS (SELECT 1 FROM task_lifecycle_notices old
            WHERE old.job_id=o.job_id AND old.kind='delivery_wait'
            AND old.status IN ({statuses}))"""


def _blocking_result() -> str:
    return f"{_saved_unknown_result()} AND {job_blocks_topic_fifo('j')}"


def _standing_gap() -> str:
    """Unconfirmed final that the standing topic policy lets the queue pass."""
    return f"{_saved_unknown_result()} AND {standing_final_release('o')}"


def _reactivate_suppressed(
    connection: sqlite3.Connection,
    prefix: str,
    condition: str,
    sender_agent_ids: tuple[str, ...],
    now: datetime,
    explanation: str,
) -> None:
    """Reuse an unsent warning if the outbox develops a later gap.

    Only a proven rejection can return an attempted repair to leasing. If that
    lease then found the gap closed, its superseded row retains the rejection
    and attempt count. An ambiguous, exhausted or receipted send never qualifies.
    """
    eligible = "attempt_count=0"
    if prefix == "delivery-repair:":
        eligible += " OR (attempt_count>0 AND error_code IS NOT NULL)"
    placeholders = ",".join("?" for _ in sender_agent_ids)
    stamp = now.isoformat()
    connection.execute(
        "UPDATE task_lifecycle_notices SET status='pending',telegram_html=?,"
        "available_at=?,updated_at=? "
        f"WHERE kind='delivery_wait' AND status='superseded' AND ({eligible}) "
        "AND send_started_at IS NULL AND telegram_message_id IS NULL "
        "AND lease_token IS NULL AND lease_owner IS NULL AND lease_expires_at IS NULL "
        "AND event_key IN (SELECT ? || o.outbox_id FROM telegram_outbox o "
        "JOIN provider_jobs j ON j.job_id=o.job_id JOIN topics t ON t.topic_id=j.topic_id "
        f"WHERE {condition} AND o.sender_agent_id IN ({placeholders}) "
        "ORDER BY o.created_at,o.outbox_id LIMIT 32)",
        (explanation, stamp, stamp, prefix, *sender_agent_ids),
    )


def prepare_delivery_waits(
    connection: sqlite3.Connection,
    notices: TaskLifecycleState,
    sender_agent_ids: tuple[str, ...],
    *,
    now: datetime,
    hub_owner_recovery_enabled: bool = False,
) -> int:
    """One bounded pass in the facade-owned transaction; deduplicate before send."""
    placeholders = ",".join("?" for _ in sender_agent_ids)
    waiting = delivery_wait_explanation(hub_owner_recovery_enabled=hub_owner_recovery_enabled)
    gap = delivery_gap_explanation(hub_owner_recovery_enabled=hub_owner_recovery_enabled)
    prepared = 0
    # One delivered warning survives changes to a per-answer or standing release.
    # Its exact receipt is the only message a recovery control may edit.
    recovery = _recoverable() if hub_owner_recovery_enabled else "0"
    for prefix, condition, explanation in (
        (
            "delivery-repair:",
            recovery,
            "📭 Telegram не подтвердил часть ответа. Если кнопки нет, ответьте /delivery для управления очередью.",
        ),
        ("delivery-wait:", _blocking_result(), waiting),
        (GAP_KEY_PREFIX, _standing_gap(), gap),
    ):
        if hub_owner_recovery_enabled and prefix != "delivery-repair:":
            condition += """ AND NOT EXISTS (SELECT 1 FROM task_lifecycle_notices w
                WHERE w.event_key='delivery-repair:' || o.outbox_id)
                AND NOT EXISTS (SELECT 1 FROM telegram_topic_recoveries saved
                  WHERE saved.outbox_id=o.outbox_id)"""
        _reactivate_suppressed(connection, prefix, condition, sender_agent_ids, now, explanation)
        rows = connection.execute(
            "SELECT o.outbox_id,j.job_id,o.chat_id,o.thread_id,j.message_id "
            "FROM telegram_outbox o JOIN provider_jobs j ON j.job_id=o.job_id "
            "JOIN topics t ON t.topic_id=j.topic_id "
            f"WHERE {condition} AND o.sender_agent_id IN ({placeholders}) "
            "AND NOT EXISTS (SELECT 1 FROM task_lifecycle_notices n "
            "WHERE n.event_key=? || o.outbox_id) "
            "ORDER BY o.created_at,o.outbox_id LIMIT 32",
            (*sender_agent_ids, prefix),
        ).fetchall()
        for row in rows:
            notices.prepare_notice_in_transaction(
                event_key=f"{prefix}{row['outbox_id']}",
                kind="delivery_wait",
                job_id=str(row["job_id"]),
                chat_id=int(row["chat_id"]),
                thread_id=int(row["thread_id"]),
                reply_to_message_id=int(row["message_id"]),
                telegram_html=explanation,
                now=now,
            )
        prepared += len(rows)
    return prepared


def delivery_wait_notice_is_current(
    connection: sqlite3.Connection,
    *,
    event_key: str,
    job_id: str | None,
    chat_id: int,
    thread_id: int,
) -> bool:
    """Suppress an unattempted notice after exact receipt or owner reconciliation."""
    prefix = GAP_KEY_PREFIX if event_key.startswith(GAP_KEY_PREFIX) else "delivery-wait:"
    condition = _standing_gap() if prefix == GAP_KEY_PREFIX else _blocking_result()
    if event_key.startswith("delivery-repair:"):
        prefix = "delivery-repair:"
        condition = _recoverable(dispatch=True)
    return (
        connection.execute(
            "SELECT 1 FROM telegram_outbox o JOIN provider_jobs j ON j.job_id=o.job_id "
            "JOIN topics t ON t.topic_id=j.topic_id "
            f"WHERE {condition} AND ? || o.outbox_id=? "
            "AND j.job_id=? AND o.chat_id=? AND o.thread_id=?",
            (prefix, event_key, job_id, chat_id, thread_id),
        ).fetchone()
        is not None
    )
