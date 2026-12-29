"""Per-message capabilities for one disputed source attempt. No Telegram I/O."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from .delivery_wait import queued_delivery_target
from .session_handoff import parse_handoff_part

if TYPE_CHECKING:
    from .topic_recovery_state import TopicRecovery


@dataclass(frozen=True)
class Offer:
    token: str
    first: int
    last: int
    document: bool
    text_prefix: bool
    blocked: bool
    private: bool
    handoff_tail: bool
    legacy: bool


# A reminder can arrive before the primary warning, or be the only one receipted.
# It is independently bound to the waiting input and the earlier saved answer.
REMINDER = """n.kind='queued' AND n.event_key='job:'||n.job_id||':queued:delivery_unknown'
    AND n.chat_id=tr.chat_id AND n.thread_id=tr.thread_id
    AND EXISTS (SELECT 1 FROM provider_jobs q JOIN provider_jobs j ON j.job_id=tr.job_id
        WHERE q.job_id=n.job_id AND q.topic_id=j.topic_id AND q.chat_id=tr.chat_id
        AND q.topic_sequence>j.topic_sequence AND q.message_id=n.reply_to_message_id)"""
RECEIPTED = "n.status='delivered' AND n.telegram_message_id>0"

# A retry after a proven rejection may render a later gap. Only the newest
# attempt offered on that notice can use its eventual receipt or edit it.
CURRENT_CARD = """NOT EXISTS (
    SELECT 1 FROM telegram_recovery_cards newer
    JOIN telegram_send_attempts later ON later.attempt_id=newer.source
    JOIN telegram_send_attempts old ON old.attempt_id=rc.source
    WHERE newer.notice_id=rc.notice_id AND later.sequence>old.sequence)"""


class RecoveryCards:
    def __init__(self, recovery: TopicRecovery) -> None:
        self.recovery = recovery
        self.db = recovery.db

    def target(self, job_id: str | None) -> sqlite3.Row | None:
        return queued_delivery_target(self.db, job_id)

    def warning(self, outbox: str) -> sqlite3.Row | None:
        return self.db.execute(
            """SELECT notice_id,telegram_message_id FROM task_lifecycle_notices
            WHERE kind='delivery_wait' AND event_key IN ('delivery-repair:'||?,
            'delivery-wait:'||?, 'delivery-gap:'||?)
            ORDER BY status='delivered' DESC,created_at DESC LIMIT 1""",
            (outbox, outbox, outbox),
        ).fetchone()

    def offer(self, row: sqlite3.Row, notice: str, now: datetime) -> Offer | None:
        """Caller owns the transaction and has verified the immutable source snapshot."""
        if row["state"] != "offer" or row["expires"] <= now.isoformat():
            return None
        if notice != row["notice_id"]:
            n = self.db.execute(
                f"""SELECT n.job_id FROM task_lifecycle_notices n,telegram_topic_recoveries tr
                    WHERE n.notice_id=? AND tr.source=? AND {REMINDER}""",
                (notice, row["source"]),
            ).fetchone()
            target = self.target(n[0]) if n else None
            if not target or target["outbox_id"] != row["outbox_id"]:
                return None
        args = (row["source"], notice)
        card = self.db.execute(
            "SELECT epoch,token FROM telegram_recovery_cards WHERE source=? AND notice_id=?", args
        ).fetchone()
        # Existing cards keep exactly their receipt and epoch. Issuing a second
        # grant for the same delivery would change the owner's available choices.
        if card is not None:
            if card["epoch"] != row["token"]:
                return None
            token = card["token"]
        elif (
            notice == row["notice_id"]
            and not self.db.execute(
                "SELECT 1 FROM telegram_recovery_cards WHERE source=?", (row["source"],)
            ).fetchone()
        ):
            token = row["token"]
        else:
            return None
        _, target_data = self.recovery.holds._target(row["outbox_id"])
        first = row["first_part"]
        parts = target_data["parts"]
        return Offer(
            token,
            first,
            row["last_part"],
            parts[first - 1]["part_type"] == "document",
            first == 2 and parts[0]["part_type"] == "text",
            self.recovery.blocked(row["job_id"]),
            bool(target_data["result"]["visible_response"].strip()),
            len(parts) == first + 1 and parse_handoff_part(parts[-1]["telegram_html"]) is not None,
            legacy=card is None,
        )

    def received(self, source: str) -> bool:
        return (
            self.db.execute(
                f"""SELECT 1 FROM telegram_recovery_cards rc JOIN telegram_topic_recoveries tr USING(source)
                JOIN task_lifecycle_notices n ON n.notice_id=rc.notice_id
                WHERE rc.source=? AND {CURRENT_CARD} AND {RECEIPTED} AND {REMINDER}""",
                (source,),
            ).fetchone()
            is not None
        )

    def resolve(self, token: str, message: int) -> sqlite3.Row | None:
        return self.db.execute(
            f"""SELECT tr.* FROM telegram_recovery_cards rc JOIN telegram_topic_recoveries tr USING(source)
                JOIN task_lifecycle_notices n ON n.notice_id=rc.notice_id
                WHERE rc.token=? AND rc.epoch=tr.token AND rc.decision IS NULL AND {CURRENT_CARD}
                  AND {RECEIPTED} AND n.telegram_message_id=? AND n.chat_id=tr.chat_id
                  AND n.thread_id=tr.thread_id AND ((n.notice_id=tr.notice_id AND tr.message_id=n.telegram_message_id)
                    OR ({REMINDER}))""",
            (token, message),
        ).fetchone()

    def decision(self, source: str) -> str | None:
        row = self.db.execute(
            "SELECT decision FROM telegram_recovery_cards WHERE source=? AND decision IS NOT NULL",
            (source,),
        ).fetchone()
        return row[0] if row else None

    def reserve(self, row: sqlite3.Row, now: datetime) -> sqlite3.Row | None:
        """Lease one cosmetic reminder edit. Primary edits use the existing warning lease."""
        with self.recovery.transaction():
            if self.recovery._read(row["source"]) != row:
                return None
            card = self.db.execute(
                f"""SELECT rc.*,n.telegram_message_id FROM telegram_recovery_cards rc
                JOIN task_lifecycle_notices n USING(notice_id)
                WHERE rc.source=? AND rc.notice_id!=? AND {RECEIPTED} AND {CURRENT_CARD}
                AND rc.dirty=1 AND rc.edits<5 AND rc.edit_due<=? ORDER BY rc.edit_due LIMIT 1""",
                (row["source"], row["notice_id"], now.isoformat()),
            ).fetchone()
            if card:
                self.db.execute(
                    """UPDATE telegram_recovery_cards SET edits=edits+1,edit_due=?
                    WHERE source=? AND notice_id=?""",
                    ((now + timedelta(seconds=60)).isoformat(), row["source"], card["notice_id"]),
                )
            return card

    def finish(self, card: sqlite3.Row, due: datetime, retry: bool) -> None:
        with self.recovery.transaction():
            self.db.execute(
                """UPDATE telegram_recovery_cards SET dirty=?,edit_due=?
                WHERE source=? AND notice_id=? AND edits=?""",
                (int(retry), due.isoformat(), card["source"], card["notice_id"], card["edits"] + 1),
            )
