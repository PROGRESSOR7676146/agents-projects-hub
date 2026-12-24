from __future__ import annotations

import html
import sqlite3
import uuid
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from html import escape
from typing import TYPE_CHECKING, Callable, Literal, Sequence

from .artifacts import ValidatedArtifact
from .delivery_control_predicates import final_control_reconciled, progress_control_reconciled
from .delivery_hold_predicates import nonblocking_execution_notice, outbox_delivery_hold_released
from .delivery_policy_predicates import standing_final_release
from .delivery_receipts import DeliveryReceipts
from .delivery_wait import prepare_delivery_waits
from .paired_handoff import BRIDGE_NOTICE, CLOSE_PREFIX, snapshot
from .reply_choices import choice_part_html, session_binding, split_choice_suffix
from .session_handoff import TOO_LONG_NOTICE_HTML as HANDOFF_TOO_LONG_NOTICE_HTML
from .session_handoff import enabled as handoff_enabled
from .session_handoff import (
    extract_handoff,
    handoff_binding,
    handoff_part_html,
    split_handoff_suffix,
)
from .session_handoff import fits as handoff_fits
from .telegram_multipart import TELEGRAM_HTML_LIMIT, split_telegram_html
from .topic_recovery_state import TopicRecovery, current_choice
from .topic_rescue_state import TopicRescue

if TYPE_CHECKING:
    from .task_lifecycle import TaskLifecycleState

MAX_PROGRESS_ATTEMPTS = 20
PROGRESS_INTERVAL_SECONDS = 120
PROGRESS_LEASE_SECONDS = 120
# A progress note is one Telegram message; a longer note is visibly cut.
PROGRESS_CUT_NOTICE = "\n…(сообщение сокращено)"
_PROGRESS_BOUNDARY_SEARCH = 300


@dataclass(frozen=True, slots=True)
class TelegramOutboxRecord:
    outbox_id: str
    job_id: str
    sender_agent_id: str
    chat_id: int
    thread_id: int
    telegram_html: str
    status: str
    attempt_count: int
    available_at: str
    lease_owner: str | None
    lease_token: str | None
    lease_expires_at: str | None
    telegram_message_id: int | None
    error_code: str | None
    created_at: str
    updated_at: str
    delivered_at: str | None
    send_started_at: str | None = None


@dataclass(frozen=True, slots=True)
class TelegramOutboxPartRecord:
    outbox_id: str
    part_index: int
    telegram_html: str
    part_type: str = "text"
    file_path: str | None = None
    file_name: str | None = None
    file_size: int | None = None
    file_sha256: str | None = None
    telegram_message_id: int | None = None
    delivered_at: str | None = None
    receipt_validation_version: int = 0


@dataclass(frozen=True, slots=True)
class ProgressDeliveryRecord:
    progress_id: str
    item_sequence: int
    job_id: str
    sender_agent_id: str
    chat_id: int
    thread_id: int
    telegram_html: str
    status: str
    attempt_count: int
    available_at: str
    lease_owner: str | None
    lease_token: str | None
    lease_expires_at: str | None
    telegram_message_id: int | None
    error_code: str | None
    created_at: str
    updated_at: str
    delivered_at: str | None
    send_started_at: str | None = None


StateErrorFactory = Callable[[str], Exception]
TransactionFactory = Callable[[], AbstractContextManager[None]]


class DeliveryStateFacade:
    """Final and progress delivery state on the HubState-owned connection."""

    def __init__(
        self,
        connection: sqlite3.Connection,
        *,
        transaction: TransactionFactory,
        write_transaction: TransactionFactory,
        state_error: StateErrorFactory,
    ) -> None:
        self._connection = connection
        self._transaction = transaction
        self._write_transaction = write_transaction
        self._state_error = state_error
        self._receipts = DeliveryReceipts(connection, state_error)
        self.recovery = TopicRecovery(connection, transaction, state_error)
        self.rescue = TopicRescue(connection, transaction, state_error)

    def is_claude_retry_notice(self, outbox_id: str) -> bool:
        from .claude_retry import REFUSED

        return (
            self._connection.execute(
                """SELECT 1 FROM telegram_outbox o JOIN provider_jobs j ON j.job_id=o.job_id
               JOIN provider_preexecution_retry_tickets t ON t.source_job_id=j.job_id
               WHERE o.outbox_id=? AND o.purpose='execution_notice'
               AND j.status='failed' AND j.error_class='pre_execution' AND j.error_code=?""",
                (outbox_id, REFUSED),
            ).fetchone()
            is not None
        )

    def choice_is_current(self, job_id: str, binding: str) -> bool:
        return current_choice(self._connection, job_id, binding)

    def prepare_delivery_wait_notices(
        self,
        notices: TaskLifecycleState,
        *,
        sender_agent_ids: tuple[str, ...],
        now: datetime,
        hub_owner_recovery_enabled: bool = False,
    ) -> int:
        if notices.db is not self._connection:
            raise self._state_error("delivery notices require the owning state connection")
        if not sender_agent_ids:
            return 0
        agents = tuple(
            self._bounded(agent, name="sender agent", maximum=64) for agent in sender_agent_ids
        )
        with self._transaction():
            return prepare_delivery_waits(
                self._connection,
                notices,
                agents,
                now=now,
                hub_owner_recovery_enabled=hub_owner_recovery_enabled,
            )

    def _bounded(self, value: str, *, name: str, maximum: int) -> str:
        normalized = value.strip()
        if not normalized or len(normalized) > maximum:
            raise self._state_error(f"invalid {name}")
        return normalized

    def _timestamp(self, value: datetime | None = None) -> str:
        current = value or datetime.now(timezone.utc)
        if current.tzinfo is None:
            raise self._state_error("timestamp must be timezone-aware")
        return current.astimezone(timezone.utc).isoformat()

    def _now(self) -> str:
        return datetime.now(timezone.utc).isoformat()

    def _utc_now(self, now: datetime | None = None) -> datetime:
        current = now or datetime.now(timezone.utc)
        if current.tzinfo is None:
            raise self._state_error("progress delivery time must include a timezone")
        return current.astimezone(timezone.utc)

    def _progress_html(self, text: str) -> str:
        source = text.strip()
        if not source:
            raise self._state_error("progress delivery requires visible text")
        rendered = escape(source)
        if len(rendered) <= TELEGRAM_HTML_LIMIT:
            return rendered
        # Cut the source, never an escaped entity, and prefer a word boundary.
        budget = TELEGRAM_HTML_LIMIT - len(PROGRESS_CUT_NOTICE)
        kept = used = 0
        for character in source:
            used += len(escape(character))
            if used > budget:
                break
            kept += 1
        prefix = source[:kept]
        boundary = max(prefix.rfind(space) for space in (" ", "\n", "\t"))
        if boundary > kept - _PROGRESS_BOUNDARY_SEARCH:
            prefix = prefix[:boundary]
        prefix = prefix.rstrip()
        if not prefix:
            raise self._state_error("progress delivery requires visible text")
        return escape(prefix) + PROGRESS_CUT_NOTICE

    @staticmethod
    def outbox_record(row: sqlite3.Row) -> TelegramOutboxRecord:
        return TelegramOutboxRecord(
            outbox_id=str(row["outbox_id"]),
            job_id=str(row["job_id"]),
            sender_agent_id=str(row["sender_agent_id"]),
            chat_id=int(row["chat_id"]),
            thread_id=int(row["thread_id"]),
            telegram_html=str(row["telegram_html"]),
            status=str(row["status"]),
            attempt_count=int(row["attempt_count"]),
            available_at=str(row["available_at"]),
            lease_owner=row["lease_owner"],
            lease_token=row["lease_token"],
            lease_expires_at=row["lease_expires_at"],
            telegram_message_id=row["telegram_message_id"],
            error_code=row["error_code"],
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
            delivered_at=row["delivered_at"],
            send_started_at=row["send_started_at"],
        )

    @staticmethod
    def outbox_part_record(row: sqlite3.Row) -> TelegramOutboxPartRecord:
        keys = row.keys() if hasattr(row, "keys") else ()
        return TelegramOutboxPartRecord(
            outbox_id=str(row["outbox_id"]),
            part_index=int(row["part_index"]),
            telegram_html=str(row["telegram_html"]),
            part_type=str(row["part_type"]) if "part_type" in keys else "text",
            file_path=(
                str(row["file_path"])
                if "file_path" in keys and row["file_path"] is not None
                else None
            ),
            file_name=(
                str(row["file_name"])
                if "file_name" in keys and row["file_name"] is not None
                else None
            ),
            file_size=(
                int(row["file_size"])
                if "file_size" in keys and row["file_size"] is not None
                else None
            ),
            file_sha256=(
                str(row["file_sha256"])
                if "file_sha256" in keys and row["file_sha256"] is not None
                else None
            ),
            telegram_message_id=row["telegram_message_id"],
            delivered_at=row["delivered_at"],
            receipt_validation_version=int(row["receipt_validation_version"]),
        )

    @staticmethod
    def progress_record(row: sqlite3.Row) -> ProgressDeliveryRecord:
        return ProgressDeliveryRecord(**dict(row))

    def insert_outbox_parts(
        self,
        outbox_id: str,
        telegram_html: str,
        artifacts: tuple[ValidatedArtifact, ...] = (),
    ) -> None:
        visible_html, choices = split_choice_suffix(telegram_html)
        handoff: tuple[str, ...] | None = None
        if not choices:
            visible_html, handoff = split_handoff_suffix(visible_html)
        if (choices or handoff is not None) and self._connection.execute(
            """SELECT 1 FROM telegram_outbox o JOIN provider_jobs j USING(job_id)
               WHERE o.outbox_id=? AND j.idempotency_key GLOB ?""",
            (outbox_id, CLOSE_PREFIX + "*"),
        ).fetchone():
            # A closeout report may never offer another productive control.
            choices, handoff = (), None
        parts = split_telegram_html(visible_html)
        for part_index, part in enumerate(parts, start=1):
            self._connection.execute(
                """INSERT INTO telegram_outbox_parts
                   (outbox_id, part_index, telegram_html, part_type, file_path, file_name,
                    file_size, file_sha256)
                   VALUES (?, ?, ?, 'text', NULL, NULL, NULL, NULL)""",
                (outbox_id, part_index, part),
            )
        start_index = len(parts) + 1
        for offset, artifact in enumerate(artifacts):
            idx = start_index + offset
            caption = f"📄 <b>{html.escape(artifact.name)}</b>"
            self._connection.execute(
                """INSERT INTO telegram_outbox_parts
                   (outbox_id, part_index, telegram_html, part_type, file_path, file_name,
                    file_size, file_sha256)
                   VALUES (?, ?, ?, 'document', ?, ?, ?, ?)""",
                (
                    outbox_id,
                    idx,
                    caption,
                    str(artifact.path),
                    artifact.name,
                    artifact.size,
                    artifact.sha256,
                ),
            )
        session = (
            self._connection.execute(
                """SELECT jobs.session_id FROM telegram_outbox outbox
                   JOIN provider_jobs jobs ON jobs.job_id = outbox.job_id
                   WHERE outbox.outbox_id = ?""",
                (outbox_id,),
            ).fetchone()
            if choices
            else None
        )
        if session is not None and session[0]:
            # Buttons follow every visible part, so they are pressed only after
            # the whole answer and its files are in the chat.
            self._connection.execute(
                """INSERT INTO telegram_outbox_parts
                   (outbox_id, part_index, telegram_html, part_type, file_path, file_name,
                    file_size, file_sha256)
                   VALUES (?, ?, ?, 'text', NULL, NULL, NULL, NULL)""",
                (
                    outbox_id,
                    start_index + len(artifacts),
                    choice_part_html(choices, session_binding(str(session[0]))),
                ),
            )
        if handoff is not None:
            control = self._handoff_control(outbox_id, handoff)
            if control is not None:
                # Like choices, the control follows every visible part and file.
                self._connection.execute(
                    """INSERT INTO telegram_outbox_parts
                       (outbox_id, part_index, telegram_html, part_type, file_path, file_name,
                        file_size, file_sha256)
                       VALUES (?, ?, ?, 'text', NULL, NULL, NULL, NULL)""",
                    (outbox_id, start_index + len(artifacts), control),
                )

    def _handoff_control(self, outbox_id: str, labels: tuple[str, ...]) -> str | None:
        """The bound handoff control part, a size notice, or nothing (ADR 0114)."""
        if not handoff_enabled(self):
            return None
        row = self._connection.execute(
            """SELECT outbox.job_id, results.visible_response FROM telegram_outbox outbox
               JOIN provider_job_results results ON results.job_id = outbox.job_id
               WHERE outbox.outbox_id = ?""",
            (outbox_id,),
        ).fetchone()
        # The press rebuilds the request from the saved answer, so the control
        # is offered only when that answer parses to the same options.
        extracted = extract_handoff(str(row[1])) if row is not None else None
        if row is None or extracted is None or extracted[1] != labels:
            return None
        if not handoff_fits(*extracted):
            return HANDOFF_TOO_LONG_NOTICE_HTML
        pair = snapshot(self._connection, str(row[0]), bool(labels))
        if pair is not None:
            return BRIDGE_NOTICE
        return handoff_part_html(labels, handoff_binding(str(row[0])))

    def get_outbox(self, outbox_id: str) -> TelegramOutboxRecord:
        row = self._connection.execute(
            "SELECT * FROM telegram_outbox WHERE outbox_id = ?", (outbox_id,)
        ).fetchone()
        if row is None:
            raise self._state_error(f"unknown Telegram outbox row: {outbox_id}")
        return self.outbox_record(row)

    def get_outbox_for_job(self, job_id: str) -> TelegramOutboxRecord:
        row = self._connection.execute(
            "SELECT * FROM telegram_outbox WHERE job_id = ?", (job_id,)
        ).fetchone()
        if row is None:
            raise self._state_error(f"provider job has no Telegram outbox row: {job_id}")
        return self.outbox_record(row)

    def get_outbox_parts(self, outbox_id: str) -> tuple[TelegramOutboxPartRecord, ...]:
        rows = self._connection.execute(
            """SELECT * FROM telegram_outbox_parts
               WHERE outbox_id = ? ORDER BY part_index""",
            (outbox_id,),
        ).fetchall()
        return tuple(self.outbox_part_record(row) for row in rows)

    def artifact_retired(self, outbox_id: str, part_index: int) -> bool:
        """Whether schema-owned proof permits cleanup of one delivered document."""
        return (
            self._connection.execute(
                """SELECT 1 FROM telegram_artifact_retirements
                   WHERE outbox_id=? AND part_index=?""",
                (outbox_id, part_index),
            ).fetchone()
            is not None
        )

    def next_outbox_part(
        self,
        outbox_id: str,
        lease_token: str,
        *,
        now: datetime | None = None,
    ) -> TelegramOutboxPartRecord:
        timestamp = self._timestamp(now)
        row = self._connection.execute(
            """SELECT parts.* FROM telegram_outbox_parts parts
               JOIN telegram_outbox outbox ON outbox.outbox_id = parts.outbox_id
               WHERE parts.outbox_id = ? AND parts.telegram_message_id IS NULL
                 AND outbox.status = 'sending' AND outbox.lease_token = ?
                 AND outbox.lease_expires_at > ?
               ORDER BY parts.part_index LIMIT 1""",
            (outbox_id, lease_token, timestamp),
        ).fetchone()
        if row is None:
            raise self._state_error("Telegram outbox has no sendable part for this lease")
        return self.outbox_part_record(row)

    def lease_outbox(
        self,
        sender_agent_id: str,
        worker_id: str,
        *,
        lease_seconds: int = 90,
        now: datetime | None = None,
    ) -> TelegramOutboxRecord | None:
        sender = self._bounded(sender_agent_id, name="sender agent id", maximum=64)
        worker = self._bounded(worker_id, name="worker id", maximum=128)
        if not 1 <= lease_seconds <= 3600:
            raise self._state_error("invalid Telegram outbox lease duration")
        current = now or datetime.now(timezone.utc)
        timestamp = self._timestamp(current)
        expires_at = self._timestamp(current + timedelta(seconds=lease_seconds))
        # An empty poll does not need the single SQLite writer. This is only a
        # hint: any candidate is selected and claimed again under the lock.
        if (
            not self._connection.in_transaction
            and self._connection.execute(
                "SELECT 1 FROM telegram_outbox WHERE sender_agent_id = ? AND status = 'pending' "
                "AND available_at <= ? AND attempt_count < 20 LIMIT 1",
                (sender, timestamp),
            ).fetchone()
            is None
        ):
            return None
        with self._transaction():
            row = self._connection.execute(
                f"""SELECT outbox.* FROM telegram_outbox outbox
                   JOIN provider_jobs job ON job.job_id = outbox.job_id
                   WHERE outbox.sender_agent_id = ? AND outbox.status = 'pending'
                     AND outbox.available_at <= ? AND outbox.attempt_count < 20
                     AND NOT EXISTS (
                       SELECT 1 FROM telegram_outbox earlier_outbox
                       JOIN provider_jobs earlier_job
                         ON earlier_job.job_id = earlier_outbox.job_id
                       WHERE earlier_job.topic_id = job.topic_id
                         AND earlier_job.topic_sequence < job.topic_sequence
                         AND (earlier_outbox.status NOT IN ('delivered', 'failed')
                              OR (earlier_outbox.status='failed' AND earlier_outbox.error_code='topic_unavailable'))
                         AND NOT ({outbox_delivery_hold_released("earlier_outbox")}
                                  OR {final_control_reconciled("earlier_outbox")}
                                  OR {nonblocking_execution_notice("earlier_outbox")})
                     )
                   ORDER BY outbox.created_at, outbox.outbox_id LIMIT 1""",
                (sender, timestamp),
            ).fetchone()
            if row is None:
                return None
            token = str(uuid.uuid4())
            cursor = self._connection.execute(
                """UPDATE telegram_outbox
                   SET status = 'sending', attempt_count = attempt_count + 1,
                       lease_owner = ?, lease_token = ?, lease_expires_at = ?,
                       error_code = NULL, send_started_at = NULL, updated_at = ?
                   WHERE outbox_id = ? AND status = 'pending'""",
                (worker, token, expires_at, timestamp, row["outbox_id"]),
            )
            if cursor.rowcount != 1:
                raise self._state_error("Telegram outbox lease race")
            leased = self._connection.execute(
                "SELECT * FROM telegram_outbox WHERE outbox_id = ?", (row["outbox_id"],)
            ).fetchone()
            if leased is None:
                raise self._state_error("leased Telegram outbox row disappeared")
            return self.outbox_record(leased)

    def heartbeat_outbox(
        self,
        outbox_id: str,
        lease_token: str,
        *,
        lease_seconds: int = 90,
        now: datetime | None = None,
    ) -> TelegramOutboxRecord:
        if not 1 <= lease_seconds <= 3600:
            raise self._state_error("invalid Telegram outbox lease duration")
        current = now or datetime.now(timezone.utc)
        timestamp = self._timestamp(current)
        expires_at = self._timestamp(current + timedelta(seconds=lease_seconds))
        with self._write_transaction():
            cursor = self._connection.execute(
                """UPDATE telegram_outbox SET lease_expires_at = ?, updated_at = ?
                   WHERE outbox_id = ? AND status = 'sending' AND lease_token = ?
                     AND lease_expires_at > ?""",
                (expires_at, timestamp, outbox_id, lease_token, timestamp),
            )
        if cursor.rowcount != 1:
            raise self._state_error("Telegram outbox lease is missing, expired, or invalid")
        return self.get_outbox(outbox_id)

    def release_outbox_lease(self, outbox_id: str, lease_token: str) -> None:
        timestamp = self._now()
        with self._write_transaction():
            cursor = self._connection.execute(
                """UPDATE telegram_outbox
                   SET status = 'pending', attempt_count = MAX(attempt_count - 1, 0),
                       lease_owner = NULL, lease_token = NULL, lease_expires_at = NULL,
                       error_code = NULL, available_at = ?, updated_at = ?
                   WHERE outbox_id = ? AND status = 'sending' AND lease_token = ?
                     AND send_started_at IS NULL""",
                (timestamp, timestamp, outbox_id, lease_token),
            )
        if cursor.rowcount != 1:
            raise self._state_error("Telegram outbox lease is missing or invalid")

    def retry_outbox(
        self,
        outbox_id: str,
        lease_token: str,
        *,
        error_code: str,
        delay_seconds: int,
        now: datetime | None = None,
    ) -> TelegramOutboxRecord:
        code = self._bounded(error_code, name="error code", maximum=128)
        if not 0 <= delay_seconds <= 86400:
            raise self._state_error("invalid Telegram outbox retry delay")
        current = now or datetime.now(timezone.utc)
        timestamp = self._timestamp(current)
        available_at = self._timestamp(current + timedelta(seconds=delay_seconds))
        with self._transaction():
            row = self._connection.execute(
                """SELECT job_id, attempt_count FROM telegram_outbox
                   WHERE outbox_id = ? AND status = 'sending' AND lease_token = ?
                     AND lease_expires_at > ?""",
                (outbox_id, lease_token, timestamp),
            ).fetchone()
            if row is None:
                raise self._state_error("Telegram outbox lease is missing, expired, or invalid")
            cursor = self._connection.execute(
                """UPDATE telegram_outbox
                   SET status = CASE WHEN attempt_count >= 20 THEN 'failed' ELSE 'pending' END,
                       available_at = ?, lease_owner = NULL, lease_token = NULL,
                       lease_expires_at = NULL, send_started_at = NULL, error_code = ?, updated_at = ?
                   WHERE outbox_id = ? AND status = 'sending' AND lease_token = ?
                     AND lease_expires_at > ?""",
                (available_at, code, timestamp, outbox_id, lease_token, timestamp),
            )
            if cursor.rowcount != 1:
                raise self._state_error("Telegram outbox lease is missing, expired, or invalid")
            if int(row["attempt_count"]) >= 20:
                self._connection.execute(
                    """UPDATE provider_jobs
                       SET status = 'failed', error_class = 'telegram_delivery',
                           error_code = ?, error_detail = NULL, updated_at = ?
                       WHERE job_id = ? AND status = 'result_ready'""",
                    (code, timestamp, row["job_id"]),
                )
        return self.get_outbox(outbox_id)

    def mark_outbox_delivered(
        self,
        outbox_id: str,
        lease_token: str,
        *,
        telegram_message_id: int,
        part_index: int | None = None,
        now: datetime | None = None,
    ) -> TelegramOutboxRecord:
        timestamp = self._timestamp(now)
        # Durable evidence commits before any mutable projection/bookkeeping.
        with self._transaction():
            self._receipts.record(
                "final", outbox_id, lease_token, part_index, telegram_message_id, timestamp
            )
        with self._transaction():
            self._receipts.settle(lease_token)
        return self.get_outbox(outbox_id)

    def begin_outbox_send(
        self,
        outbox_id: str,
        lease_token: str,
        part_index: int,
        *,
        now: datetime | None = None,
        expected_outbox: TelegramOutboxRecord | None = None,
        expected_part: TelegramOutboxPartRecord | None = None,
        lease_seconds: int | None = None,
    ) -> None:
        # A longer send, such as a large document upload, extends the lease in
        # the same transaction as the fence; the lease never shrinks here.
        if lease_seconds is not None and (
            type(lease_seconds) is not int or not 1 <= lease_seconds <= 3600
        ):
            raise self._state_error("invalid Telegram outbox lease duration")
        current_time = now or datetime.now(timezone.utc)
        timestamp = self._timestamp(current_time)
        extended = self._timestamp(current_time + timedelta(seconds=lease_seconds or 0))
        with self._transaction():
            if expected_outbox is not None:
                current = self.get_outbox(outbox_id)
                fields = ("outbox_id", "job_id", "sender_agent_id", "chat_id", "thread_id")
                if any(getattr(current, k) != getattr(expected_outbox, k) for k in fields):
                    raise self._state_error("Telegram send destination changed")
            if expected_part is not None:
                current_part = self.next_outbox_part(outbox_id, lease_token, now=now)
                if current_part != expected_part:
                    raise self._state_error("Telegram send payload changed")
            cursor = self._connection.execute(
                """UPDATE telegram_outbox SET send_started_at = ?, updated_at = ?,
                       lease_expires_at = CASE WHEN lease_expires_at < ? THEN ?
                           ELSE lease_expires_at END
                   WHERE outbox_id = ? AND status = 'sending' AND lease_token = ?
                     AND lease_expires_at > ? AND send_started_at IS NULL
                     AND ? = (SELECT MIN(part_index) FROM telegram_outbox_parts
                              WHERE outbox_id = ? AND telegram_message_id IS NULL)""",
                (
                    timestamp,
                    timestamp,
                    extended,
                    extended,
                    outbox_id,
                    lease_token,
                    timestamp,
                    part_index,
                    outbox_id,
                ),
            )
            if cursor.rowcount != 1:
                raise self._state_error("Telegram send fence or expected part changed")
            self._receipts.begin("final", outbox_id, lease_token, part_index, timestamp)

    def mark_outbox_unknown(
        self,
        outbox_id: str,
        lease_token: str,
        part_index: int,
        *,
        error_code: str,
        now: datetime | None = None,
    ) -> bool:
        code = self._bounded(error_code, name="error code", maximum=128)
        timestamp = self._timestamp(now)
        with self._transaction():
            cursor = self._connection.execute(
                """UPDATE telegram_outbox SET status = 'unknown',
                       lease_owner = NULL, lease_token = NULL, lease_expires_at = NULL,
                       error_code = ?, updated_at = ?
                   WHERE outbox_id = ? AND status = 'sending' AND lease_token = ?
                     AND send_started_at IS NOT NULL
                     AND ? = (SELECT MIN(part_index) FROM telegram_outbox_parts
                              WHERE outbox_id = ? AND telegram_message_id IS NULL)""",
                (code, timestamp, outbox_id, lease_token, part_index, outbox_id),
            )
            return cursor.rowcount == 1

    def recover_stale_outbox(
        self,
        *,
        sender_agent_ids: tuple[str, ...] | None = None,
        now: datetime | None = None,
    ) -> tuple[str, ...]:
        timestamp = self._timestamp(now)
        agent_filter = ""
        parameters: tuple[object, ...] = (timestamp,)
        if sender_agent_ids is not None:
            if not sender_agent_ids:
                return ()
            placeholders = ", ".join("?" for _ in sender_agent_ids)
            agent_filter = f" AND sender_agent_id IN ({placeholders})"
            parameters = (timestamp, *sender_agent_ids)
        if (
            not self._connection.in_transaction
            and self._connection.execute(
                "SELECT 1 FROM telegram_outbox WHERE status = 'sending' "
                f"AND lease_expires_at <= ?{agent_filter} LIMIT 1",
                parameters,
            ).fetchone()
            is None
        ):
            # Receipts may need settlement even when no sender lease expired.
            self.recover_receipts("final", sender_agent_ids)
            return ()
        with self._transaction():
            rows = self._connection.execute(
                f"""SELECT outbox_id FROM telegram_outbox
                   WHERE status = 'sending' AND lease_expires_at <= ?{agent_filter}
                   ORDER BY outbox_id""",
                parameters,
            ).fetchall()
            self._connection.execute(
                f"""UPDATE telegram_outbox
                   SET status = CASE WHEN send_started_at IS NULL THEN 'pending' ELSE 'unknown' END,
                       attempt_count = CASE WHEN send_started_at IS NULL
                           THEN MAX(attempt_count - 1, 0) ELSE attempt_count END,
                       lease_owner = NULL, lease_token = NULL, lease_expires_at = NULL,
                       error_code = CASE WHEN send_started_at IS NULL
                           THEN 'stale_sender_lease' ELSE 'send_attempt_unknown' END,
                       available_at = ?, updated_at = ?
                   WHERE status = 'sending' AND lease_expires_at <= ?{agent_filter}""",
                (timestamp, timestamp, timestamp, *parameters[1:]),
            )
        self.recover_receipts("final", sender_agent_ids)
        return tuple(str(row["outbox_id"]) for row in rows)

    def get_progress(self, progress_id: str) -> ProgressDeliveryRecord:
        row = self._connection.execute(
            "SELECT * FROM provider_progress_deliveries WHERE progress_id = ?",
            (progress_id,),
        ).fetchone()
        if row is None:
            raise self._state_error("unknown progress delivery")
        return self.progress_record(row)

    def progress_for_job(self, job_id: str) -> tuple[ProgressDeliveryRecord, ...]:
        rows = self._connection.execute(
            "SELECT * FROM provider_progress_deliveries WHERE job_id = ? ORDER BY created_at",
            (job_id,),
        ).fetchall()
        return tuple(self.progress_record(row) for row in rows)

    def pending_summary(self) -> sqlite3.Row:
        """Count parked results as outstanding, without raising a slow-sender alarm."""
        return self._connection.execute(
            """SELECT * FROM (
                 SELECT COUNT(*) AS finals, MIN(created_at) AS oldest_final
                 FROM telegram_outbox WHERE status IN ('pending','sending')
               ) CROSS JOIN (
                 SELECT COUNT(*) AS parked FROM telegram_outbox o
                 WHERE status='failed' AND error_code='topic_unavailable'
                   AND NOT EXISTS (SELECT 1 FROM telegram_delivery_control_dispositions dc
                                   WHERE dc.outbox_id=o.outbox_id)
               ) CROSS JOIN (
                 SELECT COUNT(*) AS progress, MIN(created_at) AS oldest_progress
                 FROM provider_progress_deliveries WHERE status IN ('pending','sending')
               )"""
        ).fetchone()

    def uncertain_counts(self) -> dict[str, int]:
        """Passive aggregate only; uncertainty is distinct from pending retries."""
        row = self._connection.execute(
            f"""SELECT (SELECT COUNT(*) FROM telegram_outbox WHERE status='unknown'),
                      (SELECT COUNT(*) FROM provider_progress_deliveries WHERE status='unknown'),
                      (SELECT COUNT(*) FROM telegram_outbox o WHERE o.status='unknown'
                       AND ({outbox_delivery_hold_released("o")} OR {final_control_reconciled("o")})),
                      (SELECT COUNT(*) FROM telegram_outbox o WHERE {final_control_reconciled("o")}),
                      (SELECT COUNT(*) FROM provider_progress_deliveries p WHERE {progress_control_reconciled("p")}),
                      (SELECT COUNT(*) FROM provider_progress_deliveries p WHERE p.status='unknown'
                       AND {progress_control_reconciled("p")}),
                      (SELECT COUNT(*) FROM telegram_outbox WHERE status='failed'),
                      (SELECT COUNT(*) FROM provider_progress_deliveries WHERE status='failed'),
                      (SELECT COUNT(*) FROM telegram_outbox o WHERE {nonblocking_execution_notice("o")}),
                      (SELECT COUNT(*) FROM telegram_outbox o WHERE o.status='unknown'
                       AND ({outbox_delivery_hold_released("o")} OR {final_control_reconciled("o")}
                            OR {nonblocking_execution_notice("o")})),
                      (SELECT COUNT(*) FROM telegram_outbox o
                       WHERE {standing_final_release("o")})"""
        ).fetchone()
        return {
            "unknown_delivery": int(row[0]),
            "unknown_progress_delivery": int(row[1]),
            "outstanding_delivery_holds": int(row[0]) - int(row[9]),
            "nonblocking_notice_delivery": int(row[8]),
            "released_delivery_holds": int(row[2]),
            "standing_policy_unknown_finals": int(row[10]),
            "reconciled_final_controls": int(row[3]),
            "reconciled_progress_controls": int(row[4]),
            "outstanding_progress_holds": int(row[1]) - int(row[5]),
            "failed_delivery": int(row[6]),
            "failed_progress_delivery": int(row[7]),
        }

    def topic_delivery_holds(self, topic_id: int) -> dict[str, int]:
        snapshot = self.topic_delivery_controls(topic_id)
        return {key: snapshot[key] for key in ("outstanding", "released")}

    def topic_delivery_controls(self, topic_id: int) -> dict[str, int]:
        row = self._connection.execute(
            f"""SELECT
                (SELECT COUNT(*) FROM telegram_outbox o JOIN provider_jobs j ON j.job_id=o.job_id
                 WHERE j.topic_id=? AND {final_control_reconciled("o")}),
                (SELECT COUNT(*) FROM provider_progress_deliveries p JOIN provider_jobs j ON j.job_id=p.job_id
                 WHERE j.topic_id=? AND {progress_control_reconciled("p")}),
                (SELECT COUNT(*) FROM telegram_outbox o JOIN provider_jobs j ON j.job_id=o.job_id
                 WHERE j.topic_id=? AND o.status='unknown' AND {final_control_reconciled("o")}),
                (SELECT COUNT(*) FROM telegram_outbox o JOIN provider_jobs j ON j.job_id=o.job_id
                 WHERE j.topic_id=? AND o.status='unknown'),
                (SELECT COUNT(*) FROM telegram_outbox o JOIN provider_jobs j ON j.job_id=o.job_id
                 WHERE j.topic_id=? AND o.status='unknown'
                 AND ({outbox_delivery_hold_released("o")} OR {final_control_reconciled("o")})),
                (SELECT COUNT(*) FROM telegram_outbox o JOIN provider_jobs j ON j.job_id=o.job_id
                 WHERE j.topic_id=? AND {nonblocking_execution_notice("o")}),
                (SELECT COUNT(*) FROM telegram_outbox o JOIN provider_jobs j ON j.job_id=o.job_id
                 WHERE j.topic_id=? AND o.status='unknown'
                 AND ({outbox_delivery_hold_released("o")} OR {final_control_reconciled("o")}
                      OR {nonblocking_execution_notice("o")})),
                (SELECT COUNT(*) FROM provider_jobs j JOIN provider_job_results r USING(job_id)
                 WHERE j.topic_id=? AND j.status='result_ready')""",
            (topic_id,) * 8,
        ).fetchone()
        # One SELECT pins every delivery count to the same SQLite snapshot.
        return {
            "final_reconciled": int(row[0]),
            "progress_reconciled": int(row[1]),
            "unknown_final_reconciled": int(row[2]),
            "unknown_final": int(row[3]),
            "outstanding": int(row[3]) - int(row[6]),
            "nonblocking_notices": int(row[5]),
            "saved_results_awaiting_delivery": int(row[7]),
            "released": int(row[4]),
            "queue_only": int(row[4]) - int(row[2]),
        }

    def topic_unknown_final_control_wait(
        self, topic_id: int
    ) -> Literal["outstanding", "queue_only"] | None:
        row = self._connection.execute(
            f"""SELECT CASE WHEN {outbox_delivery_hold_released("o")} THEN 1 ELSE 0 END
                FROM provider_jobs j JOIN provider_job_results r USING(job_id)
                JOIN topics t ON t.topic_id=j.topic_id
                JOIN telegram_outbox o ON o.job_id=j.job_id AND o.chat_id=j.chat_id
                    AND o.thread_id=t.thread_id AND o.sender_agent_id=j.agent_id
                WHERE j.topic_id=? AND j.status='result_ready' AND o.status='unknown'
                    AND NOT {final_control_reconciled("o")}
                ORDER BY 1 LIMIT 1""",
            (topic_id,),
        ).fetchone()
        if row is None:
            return None
        return "queue_only" if row[0] else "outstanding"

    def enqueue_progress(
        self,
        job_id: str,
        lease_token: str,
        item_sequence: int,
        text: str,
        *,
        now: datetime | None = None,
        min_interval_seconds: int = PROGRESS_INTERVAL_SECONDS,
    ) -> bool:
        if item_sequence <= 0 or min_interval_seconds < 0:
            raise self._state_error("invalid progress delivery boundary")
        with self._transaction():
            return self.enqueue_progress_in_transaction(
                job_id,
                lease_token,
                item_sequence,
                text,
                now=now,
                min_interval_seconds=min_interval_seconds,
            )

    def enqueue_progress_in_transaction(
        self,
        job_id: str,
        lease_token: str,
        item_sequence: int,
        text: str,
        *,
        now: datetime | None = None,
        min_interval_seconds: int = PROGRESS_INTERVAL_SECONDS,
    ) -> bool:
        if not self._connection.in_transaction:
            raise self._state_error("progress enqueue requires an active transaction")
        if item_sequence <= 0 or min_interval_seconds < 0:
            raise self._state_error("invalid progress delivery boundary")
        current = self._utc_now(now)
        current_text = current.isoformat()
        rendered = self._progress_html(text)
        job = self._connection.execute(
            "SELECT jobs.agent_id, jobs.chat_id, topics.thread_id "
            "FROM provider_jobs jobs JOIN topics ON topics.topic_id = jobs.topic_id "
            "WHERE jobs.job_id = ? AND jobs.status = 'executing' "
            "AND jobs.lease_token = ? AND jobs.lease_expires_at > ?",
            (job_id, lease_token, current_text),
        ).fetchone()
        if job is None:
            raise self._state_error("progress delivery requires a current invocation lease")
        item = self._connection.execute(
            "SELECT phase FROM provider_visible_items WHERE sequence = ? AND job_id = ?",
            (item_sequence, job_id),
        ).fetchone()
        if item is None or item["phase"] != "commentary":
            raise self._state_error("progress delivery requires a commentary journal item")
        if self._connection.execute(
            "SELECT 1 FROM provider_progress_deliveries WHERE item_sequence = ?",
            (item_sequence,),
        ).fetchone():
            return False
        latest = self._connection.execute(
            "SELECT created_at FROM provider_progress_deliveries "
            "WHERE job_id = ? ORDER BY created_at DESC LIMIT 1",
            (job_id,),
        ).fetchone()
        if latest is not None:
            earliest = datetime.fromisoformat(str(latest[0])) + timedelta(
                seconds=min_interval_seconds
            )
            if current < earliest:
                return False
        self._connection.execute(
            "INSERT INTO provider_progress_deliveries "
            "(progress_id, item_sequence, job_id, sender_agent_id, chat_id, thread_id, "
            "telegram_html, status, available_at, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?)",
            (
                str(uuid.uuid4()),
                item_sequence,
                job_id,
                str(job["agent_id"]),
                int(job["chat_id"]),
                int(job["thread_id"]),
                rendered,
                current_text,
                current_text,
                current_text,
            ),
        )
        return True

    def recover_stale_progress(
        self, sender_agent_ids: Sequence[str], *, now: datetime | None = None
    ) -> int:
        if not sender_agent_ids:
            return 0
        current = self._utc_now(now).isoformat()
        placeholders = ",".join("?" for _ in sender_agent_ids)
        if (
            not self._connection.in_transaction
            and self._connection.execute(
                "SELECT 1 FROM provider_progress_deliveries "
                f"WHERE sender_agent_id IN ({placeholders}) AND status = 'sending' "
                "AND lease_expires_at <= ? LIMIT 1",
                (*sender_agent_ids, current),
            ).fetchone()
            is None
        ):
            self.recover_receipts("progress", tuple(sender_agent_ids))
            return 0
        with self._transaction():
            changed = self._connection.execute(
                f"UPDATE provider_progress_deliveries SET "
                "status = CASE WHEN send_started_at IS NULL THEN 'pending' ELSE 'unknown' END, "
                "attempt_count = CASE WHEN send_started_at IS NULL "
                "THEN MAX(attempt_count - 1, 0) ELSE attempt_count END, "
                "error_code = CASE WHEN send_started_at IS NULL "
                "THEN 'stale_sender_lease' ELSE 'send_attempt_unknown' END, "
                "lease_owner = NULL, lease_token = NULL, lease_expires_at = NULL, updated_at = ? "
                f"WHERE sender_agent_id IN ({placeholders}) AND status = 'sending' "
                "AND lease_expires_at <= ?",
                (current, *sender_agent_ids, current),
            )
            count = changed.rowcount
        self.recover_receipts("progress", tuple(sender_agent_ids))
        return count

    def supersede_terminal_progress(
        self, sender_agent_ids: Sequence[str], *, now: datetime | None = None
    ) -> int:
        if not sender_agent_ids:
            return 0
        current = self._utc_now(now).isoformat()
        placeholders = ",".join("?" for _ in sender_agent_ids)
        if (
            not self._connection.in_transaction
            and self._connection.execute(
                "SELECT 1 FROM provider_progress_deliveries progress "
                "JOIN provider_jobs jobs ON jobs.job_id = progress.job_id "
                f"WHERE progress.sender_agent_id IN ({placeholders}) "
                "AND progress.status = 'pending' AND jobs.status != 'executing' LIMIT 1",
                tuple(sender_agent_ids),
            ).fetchone()
            is None
        ):
            return 0
        with self._transaction():
            changed = self._connection.execute(
                "UPDATE provider_progress_deliveries SET status = 'superseded', updated_at = ?, "
                "lease_owner = NULL, lease_token = NULL, lease_expires_at = NULL "
                "WHERE status = 'pending' "
                f"AND sender_agent_id IN ({placeholders}) "
                "AND EXISTS (SELECT 1 FROM provider_jobs jobs "
                "WHERE jobs.job_id = provider_progress_deliveries.job_id "
                "AND jobs.status != 'executing')",
                (current, *sender_agent_ids),
            )
            return changed.rowcount

    def lease_progress(
        self,
        sender_agent_id: str,
        lease_owner: str,
        *,
        now: datetime | None = None,
        lease_seconds: int = PROGRESS_LEASE_SECONDS,
    ) -> ProgressDeliveryRecord | None:
        if lease_seconds <= 0:
            raise self._state_error("progress lease must be positive")
        current_dt = self._utc_now(now)
        current = current_dt.isoformat()
        if (
            not self._connection.in_transaction
            and self._connection.execute(
                "SELECT 1 FROM provider_progress_deliveries "
                "WHERE sender_agent_id = ? AND status = 'pending' "
                "AND available_at <= ? AND attempt_count < ? LIMIT 1",
                (sender_agent_id, current, MAX_PROGRESS_ATTEMPTS),
            ).fetchone()
            is None
        ):
            return None
        with self._transaction():
            row = self._connection.execute(
                "SELECT progress.progress_id FROM provider_progress_deliveries progress "
                "JOIN provider_jobs jobs ON jobs.job_id = progress.job_id "
                "WHERE progress.sender_agent_id = ? AND progress.status = 'pending' "
                "AND progress.available_at <= ? AND progress.attempt_count < ? "
                "AND jobs.status = 'executing' ORDER BY progress.created_at LIMIT 1",
                (sender_agent_id, current, MAX_PROGRESS_ATTEMPTS),
            ).fetchone()
            if row is None:
                return None
            token = str(uuid.uuid4())
            self._connection.execute(
                "UPDATE provider_progress_deliveries SET status = 'sending', "
                "attempt_count = attempt_count + 1, lease_owner = ?, lease_token = ?, "
                "lease_expires_at = ?, send_started_at = NULL, updated_at = ? WHERE progress_id = ?",
                (
                    lease_owner,
                    token,
                    (current_dt + timedelta(seconds=lease_seconds)).isoformat(),
                    current,
                    str(row[0]),
                ),
            )
            return self.get_progress(str(row[0]))

    def release_progress(
        self, progress_id: str, lease_token: str, *, now: datetime | None = None
    ) -> None:
        current = self._utc_now(now).isoformat()
        with self._transaction():
            changed = self._connection.execute(
                "UPDATE provider_progress_deliveries SET status = 'pending', "
                "attempt_count = attempt_count - 1, lease_owner = NULL, lease_token = NULL, "
                "lease_expires_at = NULL, updated_at = ? "
                "WHERE progress_id = ? AND status = 'sending' AND lease_token = ? "
                "AND send_started_at IS NULL",
                (current, progress_id, lease_token),
            )
            if changed.rowcount != 1:
                raise self._state_error("progress delivery lease changed")

    def retry_progress(
        self,
        progress_id: str,
        lease_token: str,
        *,
        error_code: str,
        delay_seconds: float,
        now: datetime | None = None,
    ) -> None:
        if delay_seconds < 0:
            raise self._state_error("progress retry delay cannot be negative")
        current_dt = self._utc_now(now)
        current = current_dt.isoformat()
        with self._transaction():
            row = self._connection.execute(
                "SELECT attempt_count FROM provider_progress_deliveries "
                "WHERE progress_id = ? AND status = 'sending' AND lease_token = ? "
                "AND lease_expires_at > ?",
                (progress_id, lease_token, current),
            ).fetchone()
            if row is None:
                raise self._state_error("progress delivery lease changed")
            terminal = int(row[0]) >= MAX_PROGRESS_ATTEMPTS
            self._connection.execute(
                "UPDATE provider_progress_deliveries SET status = ?, available_at = ?, "
                "lease_owner = NULL, lease_token = NULL, lease_expires_at = NULL, "
                "send_started_at = NULL, error_code = ?, updated_at = ? WHERE progress_id = ?",
                (
                    "failed" if terminal else "pending",
                    (current_dt + timedelta(seconds=delay_seconds)).isoformat(),
                    error_code[:128],
                    current,
                    progress_id,
                ),
            )

    def mark_progress_delivered(
        self,
        progress_id: str,
        lease_token: str,
        *,
        telegram_message_id: int,
        now: datetime | None = None,
    ) -> None:
        current = self._timestamp(now)
        with self._transaction():
            self._receipts.record(
                "progress", progress_id, lease_token, 1, telegram_message_id, current
            )
        with self._transaction():
            self._receipts.settle(lease_token)

    def begin_progress_send(
        self,
        progress_id: str,
        lease_token: str,
        *,
        now: datetime | None = None,
        expected_progress: ProgressDeliveryRecord | None = None,
    ) -> None:
        current = self._timestamp(now)
        with self._transaction():
            if expected_progress is not None:
                saved = self.get_progress(progress_id)
                fields = (
                    "progress_id",
                    "job_id",
                    "item_sequence",
                    "sender_agent_id",
                    "chat_id",
                    "thread_id",
                    "telegram_html",
                )
                if any(getattr(saved, k) != getattr(expected_progress, k) for k in fields):
                    raise self._state_error("progress send payload or destination changed")
            cursor = self._connection.execute(
                """UPDATE provider_progress_deliveries SET send_started_at = ?, updated_at = ?
                   WHERE progress_id = ? AND status = 'sending' AND lease_token = ?
                     AND lease_expires_at > ? AND send_started_at IS NULL""",
                (current, current, progress_id, lease_token, current),
            )
            if cursor.rowcount != 1:
                raise self._state_error("progress send fence changed")
            self._receipts.begin("progress", progress_id, lease_token, 1, current)

    def mark_progress_unknown(
        self, progress_id: str, lease_token: str, *, error_code: str, now: datetime | None = None
    ) -> bool:
        code = self._bounded(error_code, name="error code", maximum=128)
        current = self._timestamp(now)
        with self._transaction():
            cursor = self._connection.execute(
                """UPDATE provider_progress_deliveries SET status = 'unknown',
                       lease_owner = NULL, lease_token = NULL, lease_expires_at = NULL,
                       error_code = ?, updated_at = ?
                   WHERE progress_id = ? AND status = 'sending' AND lease_token = ?
                     AND send_started_at IS NOT NULL""",
                (code, current, progress_id, lease_token),
            )
            return cursor.rowcount == 1

    def recover_receipts(self, kind: str, senders: tuple[str, ...] | None) -> None:
        if senders is None:
            table = "telegram_outbox" if kind == "final" else "provider_progress_deliveries"
            senders = tuple(
                str(r[0])
                for r in self._connection.execute(f"SELECT DISTINCT sender_agent_id FROM {table}")
            )
        for token in self._receipts.pending(kind, senders):
            with self._transaction():
                self._receipts.settle(token)
