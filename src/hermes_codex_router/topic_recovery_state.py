"""One source attempt, one owner decision, separate evidence for each recovered part."""

from __future__ import annotations

import json
import secrets
import sqlite3
from contextlib import AbstractContextManager
from datetime import datetime, timedelta
from typing import Any, Callable

from .delivery_hold_predicates import job_blocks_topic_fifo
from .delivery_hold_state import DeliveryHoldState
from .delivery_receipts import DeliveryReceipts
from .recovery_cards import CURRENT_CARD, Offer, RecoveryCards
from .reply_choices import session_binding
from .state_errors import StateError

PREFIX = "repair:"
_NOTICES = """n.kind='delivery_wait' AND n.status='delivered' AND n.telegram_message_id>0
    AND n.job_id=o.job_id AND n.chat_id=o.chat_id AND n.thread_id=o.thread_id
    AND n.event_key IN ('delivery-wait:'||o.outbox_id,'delivery-gap:'||o.outbox_id,
                        'delivery-repair:'||o.outbox_id)"""


def owners_key(owners: tuple[int, ...]) -> str:
    return json.dumps(sorted(owners))


def current_choice(db: sqlite3.Connection, job_id: str, binding: str) -> bool:
    active = db.execute(
        """SELECT s.session_id FROM provider_jobs j JOIN agent_sessions s USING(session_id)
           WHERE j.job_id=? AND s.status='active' AND s.writer_mode='telegram' AND s.topic_id=j.topic_id
           AND s.generation=j.session_generation AND j.agent_id=s.agent_id""",
        (job_id,),
    ).fetchone()
    return active is not None and session_binding(active[0]) == binding


class TopicRecovery:
    def __init__(
        self,
        db: sqlite3.Connection,
        transaction: Callable[[], AbstractContextManager[None]],
        error: Callable[[str], Exception],
    ) -> None:
        self.db, self.transaction, self.error = db, transaction, error
        self.holds = DeliveryHoldState(db, error)
        self.receipts = DeliveryReceipts(db, error)
        self.cards = RecoveryCards(self)
        self._cursor = 0
        self._action_cursor = 0

    def _snapshot(
        self, outbox: str, source: str
    ) -> tuple[dict[str, Any], str, int, int, bool] | None:
        """Verify prefix, current fence and untouched suffix under the owning transaction."""
        try:
            binding, target = self.holds._target(outbox)
        except StateError:
            return None
        parts = target["parts"]
        attempts = target["send_evidence"]
        if not attempts or not parts:
            return None
        current = attempts[-1]
        first = current["part_index"]
        if (
            binding["chat_id"] >= 0
            or binding["thread_id"] <= 0
            or target["outbox"]["purpose"] != "provider_result"
            or target["job"]["status"] != "result_ready"
            or current["attempt_id"] != source
            or current["started_at"] != target["outbox"]["send_started_at"]
            or not 1 <= first <= len(parts)
            or self.receipts._binding("final", outbox, first) != current["binding_hash"]
            or any(
                a["part_index"] > first
                or (a["part_index"] == first and a["telegram_message_id"] is not None)
                for a in attempts[:-1]
            )
        ):
            return None
        for i, p in enumerate(parts, 1):
            if i != p["part_index"]:
                return None
            if i < first:
                if p["receipt_validation_version"] != 1 or not self.receipts._exact_final_attempt(
                    outbox, i, p["telegram_message_id"], p["delivered_at"]
                ):
                    return None
            elif p["telegram_message_id"] is not None or p["delivered_at"] is not None:
                return None
        # This exact late receipt is the only permitted evidence change. It cancels
        # copy authority, including when earlier consent froze the source projection.
        late = current["telegram_message_id"] is not None
        current["telegram_message_id"] = current["recorded_at"] = None
        return binding, self.holds._digest(target), first, len(parts), late

    def initial_offer(
        self, notice: str, outbox: str, bot: int, owners: tuple[int, ...], now: datetime
    ) -> Offer | None:
        with self.transaction():
            latest = self.db.execute(
                """SELECT attempt_id FROM telegram_send_attempts
               WHERE target_kind='final' AND target_id=? ORDER BY sequence DESC LIMIT 1""",
                (outbox,),
            ).fetchone()
            snap = self._snapshot(outbox, latest[0]) if latest else None
            warning = self.cards.warning(outbox)
            if snap is None or snap[4] or not warning:
                return None
            self._register(snap, latest[0], outbox, warning[0], warning[1], bot, owners, now)
            row = self._read(latest[0])
            if (
                row["bot"] != bot
                or row["owners"] != owners_key(owners)
                or row["snapshot"] != snap[1]
            ):
                return None
            return self.cards.offer(row, notice, now)

    def edit_offer(self, row: sqlite3.Row, notice: str, now: datetime) -> Offer | None:
        with self.transaction():
            current = self._read(row["source"])
            if current["token"] != row["token"] or not self._valid(current) or self._late(current):
                return None
            return self.cards.offer(current, notice, now)

    def discover(self, bot: int, owners: tuple[int, ...], now: datetime) -> None:
        # Bind even if a late final receipt settled while the warning was
        # in flight. Only the latest gap rendered on a retried warning can
        # own the receipt. Older provisional rows must never edit that message.
        confirm = """SELECT tr.source,n.telegram_message_id FROM telegram_topic_recoveries tr
            JOIN task_lifecycle_notices n USING(notice_id)
            WHERE tr.message_id IS NULL AND n.status='delivered' AND n.telegram_message_id>0
              AND NOT EXISTS (
                SELECT 1 FROM telegram_topic_recoveries newer
                JOIN telegram_send_attempts later ON later.attempt_id=newer.source
                JOIN telegram_send_attempts old ON old.attempt_id=tr.source
                WHERE newer.notice_id=tr.notice_id AND later.sequence>old.sequence)
              AND n.job_id=tr.job_id AND n.chat_id=tr.chat_id AND n.thread_id=tr.thread_id
            LIMIT 32"""
        if self.db.execute(confirm).fetchone():
            with self.transaction():
                for source, message in self.db.execute(confirm).fetchall():
                    self.db.execute(
                        """UPDATE telegram_topic_recoveries SET message_id=?,
                            dirty=CASE WHEN state='offer' THEN dirty ELSE 1 END,
                            edits=0,edit_due=? WHERE source=?""",
                        (message, now.isoformat(), source),
                    )
        rows = self.db.execute(
            f"""SELECT a.sequence,a.attempt_id,o.outbox_id,n.notice_id,n.telegram_message_id
            FROM telegram_outbox o JOIN task_lifecycle_notices n ON n.job_id=o.job_id
            JOIN telegram_send_attempts a ON a.target_kind='final' AND a.target_id=o.outbox_id
            AND a.started_at=o.send_started_at
            LEFT JOIN telegram_topic_recoveries tr ON tr.source=a.attempt_id
            WHERE o.status='unknown' AND o.purpose='provider_result' AND o.chat_id<0
            AND {_NOTICES} AND (tr.source IS NULL OR (
                tr.message_id IS NULL AND tr.actor IS NULL AND tr.state='offer'
                AND tr.notice_id!=n.notice_id AND EXISTS (
                    SELECT 1 FROM task_lifecycle_notices initial
                    WHERE initial.notice_id=tr.notice_id AND initial.status IN ('unknown','superseded')
                    AND initial.event_key='delivery-repair:'||o.outbox_id)))
            AND a.sequence=(SELECT MAX(sequence) FROM telegram_send_attempts
              WHERE target_kind='final' AND target_id=o.outbox_id)
            AND a.sequence>? ORDER BY a.sequence,n.updated_at DESC LIMIT 32""",
            (self._cursor,),
        ).fetchall()
        self._cursor = rows[-1][0] if len(rows) == 32 else 0
        for _, source, outbox, notice, message in rows:
            with self.transaction():
                snap = self._snapshot(outbox, source)
                if snap is None:
                    continue
                self._register(snap, source, outbox, notice, message, bot, owners, now)

    def _register(
        self,
        snap: tuple[dict[str, Any], str, int, int, bool],
        source: str,
        outbox: str,
        notice: str,
        message: int | None,
        bot: int,
        owners: tuple[int, ...],
        now: datetime,
    ) -> None:
        b, digest, first, last, late = snap
        inserted = self.db.execute(
            """INSERT OR IGNORE INTO telegram_topic_recoveries
            (source,outbox_id,job_id,result_id,project_id,scope,topic_id,session_id,
             generation,agent,chat_id,thread_id,notice_id,message_id,bot,owners,
             token,expires,snapshot,first_part,last_part,next_part,due,state,edit_due,dirty)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                source,
                outbox,
                b["job_id"],
                b["result_id"],
                b["project_id"],
                b["execution_scope"],
                b["topic_id"],
                b["session_id"],
                b["session_generation"],
                b["sender_agent_id"],
                b["chat_id"],
                b["thread_id"],
                notice,
                message,
                bot,
                owners_key(owners),
                secrets.token_urlsafe(18),
                (now + timedelta(days=7)).isoformat(),
                digest,
                first,
                last,
                first,
                now.isoformat(),
                "ready" if late else "offer",
                now.isoformat(),
                int(message is not None),
            ),
        )

        if not inserted.rowcount and message is not None:
            # The rollback may have delivered a different wait notice after
            # the first warning lost its receipt. Rotate the inert offer in
            # the same transaction as its first positive message binding.
            inserted = self.db.execute(
                """UPDATE telegram_topic_recoveries SET notice_id=?,message_id=?,token=?,
                   expires=?,dirty=1,edits=0,edit_due=?
                   WHERE source=? AND outbox_id=? AND notice_id!=? AND message_id IS NULL
                   AND state='offer' AND actor IS NULL AND snapshot=? AND bot=? AND owners=?
                   AND NOT EXISTS (SELECT 1 FROM telegram_recovery_attempts WHERE source=?)
                   AND EXISTS (SELECT 1 FROM task_lifecycle_notices initial
                     WHERE initial.notice_id=telegram_topic_recoveries.notice_id
                     AND initial.status IN ('unknown','superseded')
                     AND initial.event_key='delivery-repair:'||telegram_topic_recoveries.outbox_id)""",
                (
                    notice,
                    message,
                    secrets.token_urlsafe(18),
                    (now + timedelta(days=7)).isoformat(),
                    now.isoformat(),
                    source,
                    outbox,
                    notice,
                    digest,
                    bot,
                    owners_key(owners),
                    source,
                ),
            )
        if inserted.rowcount:
            # A late original receipt can move the normal outbox to a
            # new gap. Only the newest gap may edit the shared warning.
            self.db.execute(
                """UPDATE telegram_topic_recoveries
                SET dirty=0,state='obsolete'
                WHERE notice_id=? AND source!=? AND state!='complete'""",
                (notice, source),
            )

    def _valid(self, row: sqlite3.Row) -> bool:
        notice = self.db.execute(
            f"""SELECT 1 FROM task_lifecycle_notices n JOIN telegram_outbox o
            ON n.job_id=o.job_id WHERE {_NOTICES} AND n.notice_id=? AND n.telegram_message_id=?
            AND o.outbox_id=?""",
            (row["notice_id"], row["message_id"], row["outbox_id"]),
        ).fetchone()
        snap = self._snapshot(row["outbox_id"], row["source"])
        return bool(
            (notice or self.cards.received(row["source"])) and snap and snap[1] == row["snapshot"]
        )

    def accept(
        self,
        token: str,
        *,
        actor: int,
        owners: tuple[int, ...],
        bot: int,
        chat: int,
        thread: int,
        message: int,
        project: str,
        scope: str,
        now: datetime,
        action: str = "legacy",
    ) -> bool | tuple[str, str, bool]:
        if actor not in owners or action not in ("legacy", "continue", "resend", "private"):
            return False
        with self.transaction():
            if action == "legacy":
                row = self.db.execute(
                    "SELECT * FROM telegram_topic_recoveries WHERE token=? AND message_id=?",
                    (token, message),
                ).fetchone()
            else:
                row = self.cards.resolve(token, message)
            if (
                row is None
                or row["state"] != "offer"
                or row["actor"] is not None
                or row["expires"] <= now.isoformat()
                or row["bot"] != bot
                or row["owners"] != owners_key(owners)
                or row["chat_id"] != chat
                or row["thread_id"] != thread
                or row["project_id"] != project
                or row["scope"] != scope
                or not self._valid(row)
                or self._late(row)
            ):
                return False
            if action == "private":
                _, target = self.holds._target(row["outbox_id"])
                title = self.db.execute(
                    "SELECT title FROM topics WHERE topic_id=?", (row["topic_id"],)
                ).fetchone()
                text = target["result"]["visible_response"]
                if not text.strip() or not title:
                    return False
                return text, str(title[0]), any(p["part_type"] != "text" for p in target["parts"])
            if action != "legacy":
                self.db.execute(
                    "UPDATE telegram_recovery_cards SET decision=?,message_id=? WHERE token=?",
                    (action, message, token),
                )
            self.db.execute(
                """UPDATE telegram_topic_recoveries SET actor=?,authorized_at=?,
              state=?,due=?,dirty=1,edits=0,edit_due=? WHERE source=?""",
                (
                    actor,
                    now.isoformat(),
                    "obsolete" if action == "continue" else "ready",
                    now.isoformat(),
                    now.isoformat(),
                    row["source"],
                ),
            )
            return True

    def _late(self, row: sqlite3.Row) -> bool:
        return (
            self.db.execute(
                "SELECT 1 FROM telegram_send_receipts WHERE attempt_id=?", (row["source"],)
            ).fetchone()
            is not None
        )

    def _move(self, row: sqlite3.Row, state: str, now: datetime, *, advance: bool = False) -> None:
        part = row["next_part"] + int(advance)
        if part > row["last_part"]:
            state = "complete"
        self.db.execute(
            """UPDATE telegram_topic_recoveries SET state=?,next_part=?,due=?,
            dirty=1,edits=0 WHERE source=?""",
            (state, part, now.isoformat(), row["source"]),
        )

    def _read(self, source: str) -> sqlite3.Row:
        return self.db.execute(
            "SELECT * FROM telegram_topic_recoveries WHERE source=?", (source,)
        ).fetchone()

    def next_action(self, now: datetime) -> sqlite3.Row | None:
        """Read hint only. Both send and edit compare again under BEGIN IMMEDIATE."""
        candidate = self.db.execute(
            f"""SELECT tr.rowid AS position, tr.* FROM telegram_topic_recoveries tr
            JOIN telegram_outbox o USING(outbox_id)
            WHERE (tr.message_id IS NOT NULL OR EXISTS (
                SELECT 1 FROM telegram_recovery_cards rc JOIN task_lifecycle_notices n USING(notice_id)
                WHERE rc.source=tr.source AND {CURRENT_CARD} AND n.status='delivered' AND n.telegram_message_id>0))
              AND ((tr.state='ready' AND tr.due<=?)
               OR EXISTS (SELECT 1 FROM telegram_recovery_cards rc
                   JOIN task_lifecycle_notices n USING(notice_id)
                   WHERE rc.source=tr.source AND {CURRENT_CARD} AND rc.dirty=1 AND rc.edits<5 AND rc.edit_due<=?
                     AND n.status='delivered' AND n.telegram_message_id>0)
               OR (tr.dirty=1 AND tr.edit_due<=? AND tr.edits<5)
               OR (tr.state='offer' AND (tr.expires<=? OR o.status!='unknown'
                    OR o.send_started_at IS NOT (SELECT started_at FROM telegram_send_attempts WHERE attempt_id=tr.source)))
               OR (tr.state IN ('offer','unknown','failed') AND tr.next_part=tr.first_part
                    AND EXISTS(SELECT 1 FROM telegram_send_receipts WHERE attempt_id=tr.source))
               OR (tr.state='original' AND o.status IN ('delivered','failed','unknown')))
            ORDER BY (tr.rowid<=?),tr.rowid LIMIT 1""",
            (now.isoformat(),) * 4 + (self._action_cursor,),
        ).fetchone()
        if candidate is not None:
            self._action_cursor = candidate["position"]
        return candidate

    def reconcile(self, row: sqlite3.Row, now: datetime) -> sqlite3.Row:
        with self.transaction():
            row = self._read(row["source"])
            source = self.db.execute(
                "SELECT status FROM telegram_outbox WHERE outbox_id=?", (row["outbox_id"],)
            ).fetchone()[0]
            if row["state"] in ("complete", "obsolete", "confirmed"):
                return row
            if source != "unknown" or row["state"] == "original":
                state = {
                    "pending": "original",
                    "sending": "original",
                    "delivered": "confirmed",
                }.get(source, "obsolete")
                if state != row["state"]:
                    self._move(row, state, now)
            elif not self._valid(row):
                self._move(row, "obsolete", now)
            elif row["next_part"] == row["first_part"] and self._late(row):
                self._move(row, "ready", now, advance=True)
            elif row["state"] == "offer" and now.isoformat() >= row["expires"]:
                self.db.execute(
                    """UPDATE telegram_topic_recoveries SET token=?,expires=?,dirty=1,
                    edits=0 WHERE source=?""",
                    (
                        secrets.token_urlsafe(18),
                        (now + timedelta(days=7)).isoformat(),
                        row["source"],
                    ),
                )
            return self._read(row["source"])

    def fence(
        self,
        row: sqlite3.Row,
        sender: str,
        kind: str,
        payload_hash: str,
        now: datetime,
        choice_binding: str | None,
    ) -> str | None:
        with self.transaction():
            current = self._read(row["source"])
            if (
                current["state"] != "ready"
                or current["next_part"] != row["next_part"]
                or current["due"] > now.isoformat()
                or not self._valid(current)
                or (choice_binding and not current_choice(self.db, row["job_id"], choice_binding))
            ):
                return None
            if row["next_part"] == row["first_part"] and (not row["actor"] or self._late(row)):
                return None
            attempt = secrets.token_hex(16)
            self.db.execute(
                "INSERT INTO telegram_recovery_attempts VALUES(?,?,?,?,?,?,?)",
                (
                    attempt,
                    row["source"],
                    row["next_part"],
                    sender,
                    kind,
                    payload_hash,
                    now.isoformat(),
                ),
            )
            # Crash at any point after this commit leaves an unknown, never a free retry.
            self._move(current, "unknown", now)
            return attempt

    def finish(
        self,
        attempt: str,
        message: int | None,
        now: datetime,
        *,
        failure: str | None = None,
        retry_after: int = 0,
    ) -> None:
        if failure is None and (type(message) is not int or message <= 0):
            return
        with self.transaction():
            a = self.db.execute(
                "SELECT * FROM telegram_recovery_attempts WHERE id=?", (attempt,)
            ).fetchone()
            row = self._read(a["source"])
            if self.db.execute(
                "SELECT 1 FROM telegram_recovery_outcomes WHERE id=?", (attempt,)
            ).fetchone():
                return
            self.db.execute(
                "INSERT INTO telegram_recovery_outcomes VALUES(?,?,?,?)",
                (attempt, failure or "delivered", message, now.isoformat()),
            )
            if row["state"] != "unknown" or row["next_part"] != a["part"]:
                return
            if not self._valid(row):
                self._move(row, "obsolete", now)
            elif failure is None:
                self._move(row, "ready", now, advance=True)
            else:
                count = self.db.execute(
                    "SELECT COUNT(*) FROM telegram_recovery_attempts WHERE source=? AND part=?",
                    (row["source"], a["part"]),
                ).fetchone()[0]
                if a["kind"] != "copy" and count < 5:
                    self._move(
                        row, "ready", now + timedelta(seconds=max(retry_after, 2 ** (count - 1)))
                    )
                else:
                    self._move(row, "failed", now)

    def fail(self, row: sqlite3.Row, now: datetime) -> None:
        with self.transaction():
            current = self._read(row["source"])
            if current["state"] == "ready" and current["next_part"] == row["next_part"]:
                self._move(current, "failed", now)

    def blocked(self, job_id: str) -> bool:
        return bool(
            self.db.execute(
                f"SELECT {job_blocks_topic_fifo('j')} FROM provider_jobs j WHERE job_id=?",
                (job_id,),
            ).fetchone()[0]
        )

    def reserve_edit(self, row: sqlite3.Row, now: datetime) -> bool:
        with self.transaction():
            if (
                self._read(row["source"]) != row
                or not row["dirty"]
                or row["edit_due"] > now.isoformat()
                or row["edits"] >= 5
            ):
                return False
            self.db.execute(
                """UPDATE telegram_topic_recoveries SET edit_due=?,edits=edits+1
                WHERE source=?""",
                ((now + timedelta(seconds=60)).isoformat(), row["source"]),
            )
            return True

    def finish_edit(self, row: sqlite3.Row, due: datetime, *, retry: bool = False) -> None:
        with self.transaction():
            self.db.execute(
                """UPDATE telegram_topic_recoveries SET dirty=?,edit_due=?
                WHERE source=? AND state=? AND edits=?""",
                (int(retry), due.isoformat(), row["source"], row["state"], row["edits"] + 1),
            )
