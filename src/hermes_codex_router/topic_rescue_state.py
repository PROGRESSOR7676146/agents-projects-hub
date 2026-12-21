"""Park a rejected result and fence its private notice under HubState transactions."""

from __future__ import annotations

import secrets
import sqlite3
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable

from .delivery_hold_state import DeliveryHoldState
from .state_errors import StateError


@dataclass(frozen=True)
class Rescue:
    token: str
    owner: int
    bot: int
    chat: int
    topic: int
    project: str
    title: str
    text: str
    attachments: bool
    snapshot: str


class TopicRescue:
    def __init__(
        self,
        db: sqlite3.Connection,
        transaction: Callable[[], AbstractContextManager[None]],
        error: Callable[[str], Exception],
    ) -> None:
        self.db, self.transaction = db, transaction
        self.holds = DeliveryHoldState(db, error)

    def _read(self, outbox: str, token: str) -> Rescue | None:
        row = self.db.execute(
            """SELECT * FROM telegram_outbox WHERE outbox_id=? AND status='failed'
               AND error_code='topic_unavailable' AND purpose='provider_result' AND chat_id<0
               AND lease_token IS NULL AND send_started_at IS NULL
               AND NOT EXISTS (SELECT 1 FROM telegram_delivery_control_dispositions dc
                               WHERE dc.outbox_id=telegram_outbox.outbox_id)""",
            (outbox,),
        ).fetchone()
        if row is None:
            return None
        recipient = self.db.execute(
            """SELECT r.owner,r.bot,t.title FROM telegram_request_owners r
               JOIN provider_jobs j ON j.job_id=r.job_id JOIN topics t ON t.topic_id=j.topic_id
               WHERE r.job_id=? AND j.status='result_ready'""",
            (row["job_id"],),
        ).fetchone()
        if not recipient:
            return None
        try:
            binding, target = self.holds._snapshot_for_outbox(row)
        except StateError:
            return None
        target["recipient"] = [recipient["owner"], recipient["bot"]]
        return Rescue(
            token,
            recipient["owner"],
            recipient["bot"],
            binding["chat_id"],
            binding["topic_id"],
            binding["project_id"],
            recipient["title"],
            target["result"]["visible_response"],
            any(part["part_type"] == "document" for part in target["parts"]),
            self.holds._digest(target),
        )

    def park(self, outbox: str, lease: str, now: datetime) -> bool:
        """Keep result_ready as the FIFO barrier. This rejection is not an unknown send."""
        now = now.astimezone(timezone.utc)
        with self.transaction():
            row = self.db.execute(
                """UPDATE telegram_outbox SET status='failed', error_code='topic_unavailable',
                   lease_owner=NULL,lease_token=NULL,lease_expires_at=NULL,send_started_at=NULL,updated_at=?
                   WHERE outbox_id=? AND status='sending' AND lease_token=? AND lease_expires_at>?
                   AND purpose='provider_result' AND chat_id<0 AND send_started_at IS NOT NULL
                   AND EXISTS (SELECT 1 FROM provider_job_results WHERE job_id=telegram_outbox.job_id)
                   RETURNING job_id""",
                (now.isoformat(), outbox, lease, now.isoformat()),
            ).fetchone()
            if not row:
                return False
            rescue = self._read(outbox, secrets.token_urlsafe(24))
            if rescue:
                self.db.execute(
                    """INSERT INTO telegram_private_rescues(outbox_id,job_id,token,snapshot,created,expires)
                       VALUES(?,?,?,?,?,?) ON CONFLICT(outbox_id) DO NOTHING""",
                    (
                        outbox,
                        row["job_id"],
                        rescue.token,
                        rescue.snapshot,
                        now.isoformat(),
                        (now + timedelta(days=7)).isoformat(),
                    ),
                )
            return True

    def claim(self, now: datetime) -> Rescue | None:
        """At most one attempt, including crash after commit and missing API receipt."""
        stamp = now.astimezone(timezone.utc).isoformat()
        if not self.db.execute(
            "SELECT 1 FROM telegram_private_rescues WHERE started IS NULL LIMIT 1"
        ).fetchone():
            return None
        with self.transaction():
            row = self.db.execute(
                """UPDATE telegram_private_rescues SET started=? WHERE outbox_id=(
                   SELECT outbox_id FROM telegram_private_rescues WHERE started IS NULL
                   ORDER BY created LIMIT 1) AND started IS NULL RETURNING *""",
                (stamp,),
            ).fetchone()
            if not row or row["expires"] <= stamp:
                return None
            rescue = self._read(row["outbox_id"], row["token"])
            return rescue if rescue and rescue.snapshot == row["snapshot"] else None

    def receipt(self, token: str, message: int) -> None:
        if type(message) is not int or message <= 0:
            return
        with self.transaction():
            self.db.execute(
                """UPDATE telegram_private_rescues SET message_id=? WHERE token=?
                   AND started IS NOT NULL AND message_id IS NULL""",
                (message, token),
            )

    def copy(self, token: str, message: int, owner: int, bot: int, now: datetime) -> Rescue | None:
        with self.transaction():
            row = self.db.execute(
                """SELECT * FROM telegram_private_rescues
                   WHERE token=? AND message_id=? AND expires>?""",
                (token, message, now.astimezone(timezone.utc).isoformat()),
            ).fetchone()
            if not row:
                return None
            rescue = self._read(row["outbox_id"], token)
            if (
                rescue
                and rescue.owner == owner
                and rescue.bot == bot
                and rescue.snapshot == row["snapshot"]
            ):
                return rescue
            return None

    def reopen(self, chat: int, thread: int, message: int, now: datetime) -> bool:
        """Only a positively rejected send can resume on Telegram's reopen event."""
        with self.transaction():
            if not self.db.execute(
                "INSERT OR IGNORE INTO observed_messages VALUES (?,?, 'hub',?)",
                (chat, message, now.astimezone(timezone.utc).isoformat()),
            ).rowcount:
                return False
            return (
                self.db.execute(
                    """UPDATE telegram_outbox SET status='pending',error_code=NULL,available_at=?,
                       attempt_count=MIN(attempt_count,19)
                   WHERE chat_id=? AND thread_id=? AND status='failed' AND purpose='provider_result'
                   AND error_code='topic_unavailable' AND send_started_at IS NULL
                   AND NOT EXISTS (SELECT 1 FROM telegram_delivery_control_dispositions dc
                                   WHERE dc.outbox_id=telegram_outbox.outbox_id)""",
                    (now.astimezone(timezone.utc).isoformat(), chat, thread),
                ).rowcount
                > 0
            )
