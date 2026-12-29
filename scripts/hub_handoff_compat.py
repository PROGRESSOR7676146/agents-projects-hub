"""Read-only guard for the schema-63 through schema-69 handoff transitions (ADR 0131–0134, 0137).

Standalone: a stopped or broken candidate cannot be our state inspector.
No provider input, session text or deployment path is returned to the journal.
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
from contextlib import closing
from pathlib import Path

PROJECT = "project-reader"
TOPIC = "topic-reader"


def mode(info: dict) -> str:
    """Only after checking the release's exact clean runtime identity."""
    version = info.get("package_version")
    if "paired_handoff" not in info:
        # These published releases predate the capability field.
        if version in ("0.11.54", "0.11.55"):
            return "writer"
        if version in ("0.11.50", "0.11.51", "0.11.52", "0.11.53"):
            return "legacy"
    value = info.get("paired_handoff")
    if value not in ("reader", "writer", PROJECT, TOPIC):
        raise ValueError("unknown paired handoff capability")
    return value


def require_transition(
    path: Path,
    previous: str,
    candidate: str,
    *,
    migrating: bool = False,
    installed: str | None = None,
) -> None:
    # In a migration previous denotes the rollback build, not the live source.
    # Never infer that routing has already changed from that build's capability.
    # Only the verified installed runtime proves the routing in effect (ADR 0137).
    if installed is not None and not migrating:
        raise ValueError("installed routing evidence applies only to a migration")
    if migrating and TOPIC in (installed, previous, candidate):
        if installed == previous == candidate == TOPIC:
            return
        raise ValueError("topic routing requires a separate same-schema transition")
    if migrating and PROJECT in (installed, previous, candidate):
        raise ValueError("project routing requires a separate same-schema transition")
    if previous == PROJECT and candidate not in (PROJECT, TOPIC):
        raise ValueError("use the verified rollback window to leave project routing")
    if previous == TOPIC and candidate != TOPIC:
        raise ValueError("use the verified rollback window to leave topic routing")
    if candidate == "writer" and previous == "legacy":
        raise ValueError("paired handoff writer needs a compatible rollback reader")
    if candidate == PROJECT and previous != PROJECT:
        _require_clear(path, legacy=previous == "legacy", project_entry=True)
    elif "legacy" in (previous, candidate):
        require_readable(path, "legacy")


def require_readable(path: Path, reader: str) -> None:
    if reader == PROJECT:
        _require_clear(path, legacy=False, project_entry=True, returning=True)
        return
    if reader in ("reader", "writer", TOPIC):
        return
    if reader != "legacy":
        raise ValueError("unknown paired handoff capability")
    _require_clear(path, legacy=True, project_entry=False)


def _require_clear(
    path: Path, *, legacy: bool, project_entry: bool, returning: bool = False
) -> None:
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=3)) as db:
            db.execute("PRAGMA query_only=ON")
            db.execute("BEGIN")
            if db.execute("PRAGMA user_version").fetchone() in (
                (63,),
                (64,),
                (65,),
                (66,),
                (67,),
                (68,),
                (69,),
            ):
                if _clear(db, legacy=legacy, project_entry=project_entry, returning=returning):
                    return
    except (sqlite3.Error, TypeError, ValueError, OverflowError):
        pass
    if project_entry:
        raise ValueError(
            "pending or unverified handoff before project routing; settle on the previous reader"
        )
    raise ValueError("pending or unverified paired handoff; compatible reader required")


def _clear(db: sqlite3.Connection, *, legacy: bool, project_entry: bool, returning: bool) -> bool:
    if (
        db.execute(
            "SELECT 1 FROM runtime_checkpoints WHERE checkpoint_key GLOB 'handoff-close:*' LIMIT 1"
        ).fetchone()
        or db.execute(
            """SELECT 1 FROM provider_jobs WHERE (idempotency_key GLOB 'handoff-close:*'
        OR idempotency_key GLOB 'handoff-start:*')
        AND status NOT IN ('completed','cancelled','failed','indeterminate') LIMIT 1"""
        ).fetchone()
    ):
        return False
    # The project reader can process ordinary text waits if selections still
    # agree and no outstanding closeout can switch a single topic on restart.
    if (
        returning
        and not db.execute(
            """SELECT 1 FROM topics WHERE chat_id<0 GROUP BY project_id
           HAVING COUNT(DISTINCT active_agent_id)>1 LIMIT 1"""
        ).fetchone()
    ):
        return True
    rows = dict(
        db.execute(
            "SELECT checkpoint_key,integer_value FROM runtime_checkpoints WHERE checkpoint_key GLOB 'pair-choice:*'"
        )
    )
    # Match pending_card: a newer opening supersedes all older ones in that
    # topic, even if it has itself closed. No timeout is an implicit withdrawal.
    seen = set()
    historical = set()
    for (key,) in db.execute(
        "SELECT callback_id FROM observed_callbacks WHERE callback_id LIKE 'hwait:%' ORDER BY rowid DESC"
    ):
        match = re.fullmatch(
            r"hwait:(-?[1-9][0-9]*):(0|[1-9][0-9]*):([1-9][0-9]*):(0|[1-9][0-9]*)", key
        )
        if not match:
            return False
        chat, thread, card, _ = match.groups()
        topic = chat, thread
        pair = f"pair-choice:{chat}:{card}"
        if (
            topic in seen
            or db.execute(
                "SELECT 1 FROM observed_callbacks WHERE callback_id=?", ("hwend:" + key[6:],)
            ).fetchone()
        ):
            historical.add(pair)
        elif project_entry or pair in rows or not _ordinary(db, chat, thread, card):
            return False
        seen.add(topic)
    for key, value in rows.items():
        if key.endswith(":owner"):
            if key[:-6] not in rows or type(value) is not int or value <= 0:
                return False
            continue
        if not re.fullmatch(r"pair-choice:-?[0-9]+:[0-9]+", key) or key + ":owner" not in rows:
            return False
        # A side selection (0/1) alone is not a text wait. It only bars a
        # legacy fallback: both readers refuse the obsolete second button.
        if type(value) is not int:
            return False
        if value in (0, 1):
            _, chat, card = key.split(":")
            if legacy and not _archived_source(db, chat, card):
                return False
        elif value not in (2, 3) or key not in historical:
            return False
    return True


def _archived_source(db: sqlite3.Connection, chat: str, card: str) -> bool:
    # A side selection can outlive the satellite. Never infer retirement
    # from age, a different current primary or the absence of a queue entry.
    rows = db.execute(
        """SELECT s.status FROM telegram_outbox_parts p JOIN telegram_outbox o USING(outbox_id)
        JOIN provider_jobs j ON j.job_id=o.job_id JOIN agent_sessions s ON s.session_id=j.session_id
        WHERE o.chat_id=? AND p.telegram_message_id=? AND p.delivered_at IS NOT NULL
        AND substr(p.telegram_html,1,17)='[[hub-handoff:v1:' LIMIT 2""",
        (chat, card),
    ).fetchall()
    return rows == [("archived",)]


def _ordinary(db: sqlite3.Connection, chat: str, thread: str, card: str) -> bool:
    # A missing pair-choice alone cannot authorize fallback to ordinary text.
    # Verify the v1 binding without reading the answer or its option labels.
    rows = db.execute(
        """SELECT o.job_id,substr(p.telegram_html,1,32) FROM telegram_outbox_parts p
        JOIN telegram_outbox o USING(outbox_id) WHERE o.chat_id=? AND o.thread_id=?
        AND p.telegram_message_id=? AND p.delivered_at IS NOT NULL
        AND substr(p.telegram_html,1,17)='[[hub-handoff:v1:' LIMIT 2""",
        (chat, thread, card),
    ).fetchall()
    if len(rows) != 1:
        return False
    job, prefix = rows[0]
    binding = hashlib.sha256(f"session-handoff:{job}".encode()).hexdigest()[:12]
    return prefix.split("\n", 1)[0] == f"[[hub-handoff:v1:{binding}]]"
