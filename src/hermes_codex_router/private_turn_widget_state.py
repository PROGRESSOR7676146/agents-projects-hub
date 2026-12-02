"""Durable ownership, shown versions and Telegram attempts for the owner's DM card."""

from __future__ import annotations

import hashlib
import sqlite3
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Literal

from .private_turn_widget_view import private_widget_caption
from .state import HubState
from .topic_panel_state import PANEL_SEND_LEASE_SECONDS, panel_time

WidgetKind = Literal["create", "edit", "caption", "pin"]


@dataclass(frozen=True, slots=True)
class PrivateWidget:
    owner_id: int
    bot_id: int
    project_id: str
    chat_id: int
    generation: int
    message_id: int | None


@dataclass(frozen=True, slots=True)
class WidgetCandidate(PrivateWidget):
    # Set only when creation, caption and pin all have positive receipts.
    unchanged_data: str | None


@dataclass(frozen=True, slots=True)
class WidgetOperation(PrivateWidget):
    kind: WidgetKind
    token: str
    data: str


# One outstanding operation per owner, including a superseded selection. A
# second sender cannot overtake a request while the first result is unknown.
_DUE = """
    FROM private_turn_widgets w
    WHERE stopped_reason IS NULL AND due_at<=?
      AND NOT EXISTS (SELECT 1 FROM private_widget_operations o
                      WHERE o.owner_id=w.owner_id AND o.state='sending')
      AND NOT EXISTS (SELECT 1 FROM topic_panel_pause WHERE paused_until>?)
"""


def _digest(data: str) -> str:
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def _kind(row: sqlite3.Row, data: str | None) -> WidgetKind | None:
    if row["message_id"] is None:
        return "create"
    confirmed = row["confirmed_data"]
    if confirmed is None:
        # The card belongs to the same DM but its selection has changed.
        return "edit"
    if row["caption_digest"] != _digest(private_widget_caption(confirmed)):
        return "caption"
    if not row["pinned"]:
        return "pin"
    if confirmed != data:
        return "edit"
    return None


class PrivateWidgetStore:
    def __init__(self, state: HubState) -> None:
        self.db = state._connection
        self._transaction = state._immediate_transaction

    def select(
        self,
        owner_id: int,
        project_id: str,
        chat_id: int,
        *,
        bot_id: int,
        now: datetime | None = None,
    ) -> None:
        at = panel_time(now or datetime.now(timezone.utc))
        with self._transaction():
            old = self.db.execute(
                "SELECT * FROM private_turn_widgets WHERE owner_id=?", (owner_id,)
            ).fetchone()
            if old is None:
                self.db.execute(
                    """INSERT INTO private_turn_widgets(owner_id,bot_id,project_id,chat_id,due_at)
                       VALUES(?,?,?,?,?)""",
                    (owner_id, bot_id, project_id, chat_id, at),
                )
                return
            if (old["bot_id"], old["project_id"], old["chat_id"], old["stopped_reason"]) == (
                bot_id,
                project_id,
                chat_id,
                None,
            ):
                return
            # An explicit re-open after a stopped/unknown request starts a
            # fresh card. Message IDs are scoped to the sending bot's dialog.
            reuse = old["bot_id"] == bot_id and old["stopped_reason"] in (None, "disabled")
            self.db.execute(
                """UPDATE private_turn_widgets SET bot_id=?,project_id=?,chat_id=?,due_at=?,
                   generation=generation+1,stopped_reason=NULL,message_id=?,pinned=?,
                   confirmed_data=NULL,caption_digest=NULL WHERE owner_id=?""",
                (
                    bot_id,
                    project_id,
                    chat_id,
                    at,
                    old["message_id"] if reuse else None,
                    old["pinned"] if reuse else 0,
                    owner_id,
                ),
            )

    def disable(self, owner_id: int) -> None:
        with self._transaction():
            self.db.execute(
                """UPDATE private_turn_widgets SET stopped_reason='disabled',generation=generation+1
                   WHERE owner_id=? AND stopped_reason IS NULL""",
                (owner_id,),
            )

    def due(self, now: datetime) -> tuple[WidgetCandidate, ...]:
        at = panel_time(now)
        expired = self.db.execute(
            "SELECT token FROM private_widget_operations WHERE state='sending' AND expires_at<=?",
            (at,),
        ).fetchall()
        for row in expired:
            with self._transaction():
                self._failure(row["token"], "expired", now, retry_after=None)
        rows = self.db.execute("SELECT w.* " + _DUE + " ORDER BY due_at,owner_id", (at, at))
        return tuple(
            WidgetCandidate(
                row["owner_id"],
                row["bot_id"],
                row["project_id"],
                row["chat_id"],
                row["generation"],
                row["message_id"],
                row["confirmed_data"] if _kind(row, row["confirmed_data"]) is None else None,
            )
            for row in rows
        )

    def begin(self, candidate: PrivateWidget, data: str, now: datetime) -> WidgetOperation | None:
        encoded = data.encode("utf-8")
        if len(encoded) > 1024:
            raise ValueError("private widget data exceeds Telegram limit")
        at = panel_time(now)
        with self._transaction():
            row = self.db.execute(
                "SELECT w.* " + _DUE + " AND owner_id=? AND generation=?",
                (at, at, candidate.owner_id, candidate.generation),
            ).fetchone()
            if row is None:
                return None
            kind = _kind(row, data)
            if kind is None:
                return None
            if kind == "caption":
                data = row["confirmed_data"]
            op = WidgetOperation(
                row["owner_id"],
                row["bot_id"],
                row["project_id"],
                row["chat_id"],
                row["generation"],
                row["message_id"],
                kind,
                uuid.uuid4().hex,
                data,
            )
            self.db.execute(
                """INSERT INTO private_widget_operations(token,owner_id,bot_id,generation,project_id,
                   chat_id,kind,target,digest,started_at,expires_at,state)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,'sending')""",
                (
                    op.token,
                    op.owner_id,
                    op.bot_id,
                    op.generation,
                    op.project_id,
                    op.chat_id,
                    op.kind,
                    op.message_id,
                    _digest(data),
                    at,
                    panel_time(now + timedelta(seconds=PANEL_SEND_LEASE_SECONDS)),
                ),
            )
        return op

    def confirm(self, op: WidgetOperation, message_id: int, now: datetime) -> bool:
        if (
            type(message_id) is not int
            or message_id <= 0
            or (op.kind != "create" and op.message_id != message_id)
        ):
            raise ValueError("private widget receipt mismatches target")
        at = panel_time(now)
        with self._transaction():
            saved = self._settle(op.token, "confirmed", at, receipt=message_id)
            if saved is None:
                return False
            # A switch in the same dialog reuses the same card. This records
            # only what actually reached its target, never what the new
            # selection should show. begin() reconciles it before pinning.
            self.db.execute(
                """UPDATE private_turn_widgets SET message_id=?,
                   confirmed_data=CASE WHEN project_id<>? OR chat_id<>? THEN NULL
                       WHEN ? IN ('create','edit') THEN ? ELSE confirmed_data END,
                   caption_digest=CASE WHEN ? IN ('create','caption') THEN ? ELSE caption_digest END,
                   pinned=CASE WHEN ?='pin' THEN 1 ELSE pinned END,
                   due_at=?,generation=generation+1
                   WHERE owner_id=? AND bot_id=? AND message_id IS ?""",
                (
                    message_id,
                    saved["project_id"],
                    saved["chat_id"],
                    saved["kind"],
                    op.data,
                    saved["kind"],
                    _digest(private_widget_caption(op.data))
                    if op.kind in ("create", "caption")
                    else None,
                    saved["kind"],
                    at,
                    saved["owner_id"],
                    saved["bot_id"],
                    saved["target"],
                ),
            )
        return True

    def stop(self, candidate: PrivateWidget, reason: str, now: datetime) -> None:
        with self._transaction():
            self.db.execute(
                """UPDATE private_turn_widgets SET stopped_reason=?,generation=generation+1
                   WHERE owner_id=? AND generation=? AND stopped_reason IS NULL""",
                (reason[:64], candidate.owner_id, candidate.generation),
            )

    def fail(
        self, op: WidgetOperation, reason: str, now: datetime, *, retry_after: int | None = None
    ) -> bool:
        with self._transaction():
            return self._failure(op.token, reason, now, retry_after=retry_after)

    def _failure(self, token: str, reason: str, now: datetime, *, retry_after: int | None) -> bool:
        at = panel_time(now)
        # Only proven rejection/non-send may be retried. Ambiguous attempts
        # stay as evidence even after an explicit fresh selection.
        state = "rejected" if reason.startswith("api_") or retry_after is not None else "unknown"
        saved = self._settle(token, state, at, reason=reason[:64])
        if saved is None:
            return False
        retry_at = panel_time(now + timedelta(seconds=max(1, retry_after or 0)))
        if reason == "api_429":
            self.db.execute(
                """INSERT INTO topic_panel_pause(singleton,paused_until,updated_at) VALUES(1,?,?)
                   ON CONFLICT(singleton) DO UPDATE SET
                   paused_until=MAX(paused_until,excluded.paused_until),updated_at=excluded.updated_at""",
                (retry_at, at),
            )
        # An ambiguous operation on the current card can have reached Telegram
        # even after a project switch. Freeze that card until an owner re-opens.
        # The result says whether this owner's card actually changed: a stale
        # operation settles without touching a replacement card.
        changed = self.db.execute(
            """UPDATE private_turn_widgets SET stopped_reason=?,due_at=?,generation=generation+1
               WHERE owner_id=? AND bot_id=? AND message_id IS ?
                 AND ((generation=? AND stopped_reason IS NULL) OR
                      (? AND (stopped_reason IS NULL OR stopped_reason='disabled')))""",
            (
                reason[:64] if retry_after is None else None,
                retry_at,
                saved["owner_id"],
                saved["bot_id"],
                saved["target"],
                saved["generation"],
                retry_after is None,
            ),
        )
        return changed.rowcount > 0

    def _settle(
        self,
        token: str,
        state: str,
        at: str,
        *,
        reason: str | None = None,
        receipt: int | None = None,
    ) -> sqlite3.Row | None:
        op = self.db.execute(
            "SELECT * FROM private_widget_operations WHERE token=? AND state='sending'", (token,)
        ).fetchone()
        if op is not None:
            self.db.execute(
                """UPDATE private_widget_operations SET state=?,finished_at=?,reason=?,receipt=?
                   WHERE token=?""",
                (state, at, reason, receipt, token),
            )
            self.db.execute(
                """DELETE FROM private_widget_operations WHERE owner_id=?
                   AND state IN ('rejected','confirmed') AND token NOT IN (
                       SELECT token FROM private_widget_operations WHERE owner_id=?
                       AND state IN ('rejected','confirmed') ORDER BY started_at DESC,rowid DESC LIMIT 20)""",
                (op["owner_id"], op["owner_id"]),
            )
        return op
