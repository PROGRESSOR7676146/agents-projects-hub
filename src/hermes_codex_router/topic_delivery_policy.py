"""Owner-set standing delivery policy for one topic (ADR 0126).

The policy only widens a read predicate. It never edits a delivery, job, result
or receipt, and it never resends anything.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone

MODE = "continue_past_unknown_final"
AUTHORITY = "local_owner_cli"


@dataclass(frozen=True, slots=True)
class TopicDeliveryPolicy:
    topic_id: int
    enabled: bool
    mode: str
    authority: str
    set_at: str


class TopicDeliveryPolicyState:
    """Small helper on a caller-owned connection; HubState owns the transaction."""

    def __init__(self, connection: sqlite3.Connection, error: Callable[[str], Exception]) -> None:
        self.db = connection
        self.error = error

    def get(self, topic_id: int) -> TopicDeliveryPolicy | None:
        row = self.db.execute(
            "SELECT topic_id,enabled,mode,authority,set_at FROM topic_delivery_policies "
            "WHERE topic_id=?",
            (topic_id,),
        ).fetchone()
        if row is None:
            return None
        return TopicDeliveryPolicy(
            topic_id=int(row["topic_id"]),
            enabled=bool(row["enabled"]),
            mode=str(row["mode"]),
            authority=str(row["authority"]),
            set_at=str(row["set_at"]),
        )

    def set_in_transaction(
        self, topic_id: int, enabled: bool, moment: datetime | None
    ) -> TopicDeliveryPolicy:
        """Local owner action: one setting and its log, never a delivery record."""
        stamp = moment or datetime.now(timezone.utc)
        if stamp.tzinfo is None:
            raise self.error("topic delivery policy time must be timezone-aware")
        now = stamp.astimezone(timezone.utc).isoformat()
        if not self.db.in_transaction:
            raise self.error("topic delivery policy change requires a state-owned transaction")
        if not isinstance(enabled, bool):
            raise self.error("topic delivery policy needs an explicit boolean")
        if self.db.execute("SELECT 1 FROM topics WHERE topic_id=?", (topic_id,)).fetchone() is None:
            raise self.error("unknown topic")
        current = self.get(topic_id)
        if current is not None and current.enabled == enabled:
            return current
        if current is None and not enabled:
            return TopicDeliveryPolicy(topic_id, False, MODE, AUTHORITY, now)
        self.db.execute(
            """INSERT INTO topic_delivery_policies(topic_id,enabled,mode,authority,set_at)
               VALUES (?,?,?,?,?)
               ON CONFLICT(topic_id) DO UPDATE SET enabled=excluded.enabled,
                   set_at=excluded.set_at""",
            (topic_id, int(enabled), MODE, AUTHORITY, now),
        )
        self.db.execute(
            "INSERT INTO topic_delivery_policy_changes(topic_id,enabled,authority,changed_at) "
            "VALUES (?,?,?,?)",
            (topic_id, int(enabled), AUTHORITY, now),
        )
        result = self.get(topic_id)
        assert result is not None
        return result
