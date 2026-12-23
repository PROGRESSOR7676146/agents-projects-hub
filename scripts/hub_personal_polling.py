"""Passive cursor and polling checks for a supervised personal chat transition.

The supervisor owns systemd identity, stopping, the barrier and queue checks. It
captures a cohort *before* stopping and a separate cohort under the opening
barrier. No polling, configuration changes or release of holds here.
"""

from __future__ import annotations

import os
import re
import stat
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from hermes_codex_router.maintenance_ingress import poll_digest
from hermes_codex_router.runtime_health import CONTROLLER_INSTANCE_ID
from hermes_codex_router.state import HubState
from scripts.hub_deploy import need

LEGACY = ("opencode", "antigravity")


@dataclass(frozen=True)
class Cohort:
    shared: Path
    personal: bool
    sha: str
    files: tuple[tuple[str, Path, int, int], ...]
    readers: tuple[tuple[str, int, str], ...]


def _files(shared):
    pins = []
    for agent in ("shared", *LEGACY):
        path = (
            shared
            if agent == "shared"
            else shared.with_name(f"{shared.stem}-{agent}-dm{shared.suffix}")
        )
        info = path.lstat()
        need(
            path.resolve() == path
            and stat.S_ISREG(info.st_mode)
            and info.st_uid == os.geteuid()
            and info.st_nlink == 1
            and stat.S_IMODE(info.st_mode) == 0o600,
            "unsafe polling database",
        )
        pins.append((agent, path, info.st_dev, info.st_ino))
    return tuple(pins)


@contextmanager
def _databases(shared, files):
    need(files == _files(shared), "polling database replaced")
    with ExitStack() as stack:
        yield {key: stack.enter_context(_open(path)) for key, path, _, _ in files}
    need(files == _files(shared), "polling database changed during inspection")


@contextmanager
def _open(path):
    db = HubState.open_read_only(path)
    try:
        db._connection.execute("BEGIN")
        yield db
    finally:
        db.close()


def _health(databases, personal, agent, pid, sha):
    separate = not personal and agent in LEGACY
    db = databases[agent if separate else "shared"]
    instance = CONTROLLER_INSTANCE_ID if agent == "hub" else f"external-ingress-{agent}-dm"
    row = db.get_runtime_health("controller", instance)
    need(
        row
        and row.pid == pid
        and row.release_clean
        and row.release_git_sha == sha
        and row.agent_id == (None if agent == "hub" else agent)
        and row.runtime == (None if agent == "hub" else agent)
        and re.fullmatch("[a-f0-9]{32}", row.process_start_marker),
        "unconfirmed polling process",
    )
    return db, row


def _inventory(personal, pids, sha):
    agents = ("hub", "codex", *LEGACY) + (("claude",) if personal else ())
    need(
        type(personal) is bool
        and set(pids) == set(agents)
        and all(type(p) is int and p > 0 for p in pids.values())
        and len(set(pids.values())) == len(agents)
        and re.fullmatch("[a-f0-9]{40}", sha),
        "unexpected polling inventory",
    )
    return agents


def pin(shared: Path, *, personal: bool, pids: dict[str, int], sha: str) -> Cohort:
    """Use supervisor-verified PIDs keyed by ingress identity, including hub."""
    agents = _inventory(personal, pids, sha)
    files = _files(shared)
    with _databases(shared, files) as dbs:
        readers = []
        for agent in agents:
            pid = pids[agent]
            _, row = _health(dbs, personal, agent, pid, sha)
            readers.append((agent, pid, row.process_start_marker))
        need(len({marker for _, _, marker in readers}) == len(agents), "duplicate polling process")
    return Cohort(shared, personal, sha, files, tuple(readers))


def _check(cohort, since, *, stopped):
    pids = {agent: pid for agent, pid, _ in cohort.readers}
    agents = _inventory(cohort.personal, pids, cohort.sha)
    need(tuple(agent for agent, _, _ in cohort.readers) == agents, "incomplete polling cohort")
    need(
        since.tzinfo is not None and since <= datetime.now(timezone.utc), "invalid polling boundary"
    )
    with _databases(cohort.shared, cohort.files) as dbs:
        for agent, pid, marker in cohort.readers:
            db, row = _health(dbs, cohort.personal, agent, pid, cohort.sha)
            separate = not cohort.personal and agent in LEGACY
            stamp = row.success_at if separate else row.transport_success_at
            need(
                row.process_start_marker == marker
                and stamp
                and not row.transport_consecutive_failures
                and (
                    not row.error_code
                    or (stopped and separate and row.error_code == "external_service_stopped")
                ),
                "unconfirmed Telegram poll",
            )
            success = datetime.fromisoformat(stamp)
            now = datetime.now(timezone.utc)
            need(
                datetime.fromisoformat(row.started_at)
                <= success
                <= datetime.fromisoformat(row.heartbeat_at)
                <= now
                and now - timedelta(seconds=60) <= success,
                "stale Telegram poll",
            )
            if not stopped:
                need(success > since, "no fresh poll after release")
                continue
            offset = db.get_bot_offset(agent)
            if cohort.personal and agent in LEGACY:
                # Match controller_input.initial_offset, including a never-advanced private bot.
                offset = max(offset or 0, dbs[agent].get_bot_offset(agent) or 0) or None
            event = db.latest_runtime_event(agent, "telegram_poll_stopped")
            need(
                event
                and event["level"] == "info"
                and event["detail"] == poll_digest(agent, pid, marker, offset, stamp)
                and max(since, success) <= datetime.fromisoformat(str(event["created_at"])) <= now,
                "missing or mismatched stopped poll receipt",
            )


def require_stopped(cohort: Cohort, *, since: datetime) -> None:
    """After all units stopped, verify the last empty poll against the durable cursors."""
    _check(cohort, since, stopped=True)


def require_polling(cohort: Cohort, *, pids: dict[str, int], since: datetime) -> None:
    """After the exact holds are gone, every original process must have polled."""
    need(pids == {agent: pid for agent, pid, _ in cohort.readers}, "polling processes changed")
    _check(cohort, since, stopped=False)
