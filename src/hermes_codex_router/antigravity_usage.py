"""Passive per-turn Antigravity token usage from stream-json or local transcript tail.

Only fixed numeric token counts of the latest model request are kept: no prompts,
tool payloads, hidden thoughts or provider errors. When no verified token count
is present, fields remain unavailable rather than estimated.
"""

from __future__ import annotations

import json
import os
import re
import stat
import time
from dataclasses import dataclass
from pathlib import Path

from .claude_usage import format_tokens, last_context_tokens, remaining_context_estimate
from .state import HubState

ANTIGRAVITY_USAGE_KEY = "antigravity_usage_v1"
_MAX_TOKENS = 100_000_000
_MAX_TRACKED_STEPS = 10_000
_TAIL_BYTES = 65_536
_SESSION_ID = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_IN_FLIGHT = ("queued", "leased", "executing", "retry_wait")


def _tokens(mapping: dict[str, object], name: str) -> int | None:
    value = mapping.get(name)
    if type(value) is int and 0 <= value <= _MAX_TOKENS:
        return value
    return None


def _extract_step_usage(item: dict[str, object]) -> dict[str, int | None] | None:
    nested = item.get("usage")
    source = nested if isinstance(nested, dict) else item
    inp = _tokens(source, "input_tokens")
    if inp is None:
        return None
    cache = _tokens(source, "cache_read_tokens")
    if cache is None:
        cache = _tokens(source, "cache_read_input_tokens") or 0
    return {
        "context": inp + cache,
        "output": _tokens(source, "output_tokens"),
        "context_window": _tokens(source, "context_window"),
    }


class AntigravityUsageObserver:
    """Collect per-step request usage while VisibleStream drains."""

    def __init__(self) -> None:
        self._steps: dict[int, dict[str, int | None] | None] = {}
        self._untracked = False
        self._result_window: int | None = None

    def observe_step(self, step_index: int, item: dict[str, object]) -> None:
        if item.get("step_type") != "agent_response":
            return
        parsed = _extract_step_usage(item)
        if parsed is None and step_index in self._steps and "usage" not in item:
            return
        if step_index not in self._steps and len(self._steps) >= _MAX_TRACKED_STEPS:
            self._untracked = True
            return
        self._steps[step_index] = parsed

    def observe_result(self, result: dict[str, object]) -> None:
        nested = result.get("usage")
        source = nested if isinstance(nested, dict) else result
        window = _tokens(source, "context_window")
        if window is not None:
            self._result_window = window
        # Result totals may span several model requests.

    def summary(self) -> dict[str, object] | None:
        if not self._steps or self._untracked:
            return None
        ordered = [self._steps[key] for key in sorted(self._steps)]
        last = ordered[-1]
        if last is None:
            return None
        window = last["context_window"] or self._result_window
        summary: dict[str, object] = {
            "requests": len(ordered),
            "last_context": last["context"],
            "last_output": last["output"],
        }
        if window is not None:
            summary["context_window"] = window
        return summary


def _transcript(home: Path, session: str) -> int:
    """Open only regular logs below the selected home, following no symlink."""
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    directory = os.open(home, flags | os.O_DIRECTORY)
    try:
        for name in (".gemini", "antigravity-cli", "brain", session, ".system_generated", "logs"):
            child = os.open(name, flags | os.O_DIRECTORY, dir_fd=directory)
            os.close(directory)
            directory = child
        return os.open("transcript.jsonl", flags, dir_fd=directory)
    finally:
        os.close(directory)


@dataclass(frozen=True)
class TranscriptBoundary:
    session: str | None
    started_ns: int
    previous: tuple[int, int, int] | None = None

    @classmethod
    def before(cls, home: Path | None, session: str | None) -> TranscriptBoundary | None:
        if home is None:
            return None
        started = time.time_ns()
        if session is None:
            return cls(None, started)
        if not _SESSION_ID.fullmatch(session):
            return None
        try:
            fd = _transcript(home, session)
            try:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    return None
                return cls(session, started, (info.st_dev, info.st_ino, info.st_size))
            finally:
                os.close(fd)
        except FileNotFoundError:
            return cls(session, started)
        except OSError:
            return None


def read_transcript_usage(
    runtime_home: Path | None,
    session_id: str | None,
    boundary: TranscriptBoundary | None = None,
) -> dict[str, object] | None:
    """Only the final planner response of this conversation's appended tail."""
    if runtime_home is None or not session_id or not _SESSION_ID.fullmatch(session_id):
        return None
    if boundary and boundary.session not in (None, session_id):
        return None
    try:
        fd = _transcript(runtime_home, session_id)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                return None
            start = 0
            if boundary is not None:
                if info.st_mtime_ns < boundary.started_ns:
                    return None
                if boundary.previous is not None:
                    device, inode, start = boundary.previous
                    if (device, inode) != (info.st_dev, info.st_ino) or info.st_size <= start:
                        return None
            offset = max(start, info.st_size - _TAIL_BYTES)
            raw = os.pread(fd, info.st_size - offset, offset)
        finally:
            os.close(fd)
    except OSError:
        return None
    if offset > start:
        raw = raw.partition(b"\n")[2]
    for line in reversed(raw.splitlines()):
        if not line.strip():
            continue
        try:
            entry = json.loads(line.decode("utf-8"))
        except (ValueError, RecursionError):
            return None
        if not isinstance(entry, dict) or entry.get("type") != "PLANNER_RESPONSE":
            continue
        if entry.get("status") != "DONE":
            return None
        usage = _extract_step_usage(entry)
        if usage is None:
            return None
        return bounded_usage(
            {
                "last_context": usage["context"],
                "last_output": usage["output"],
                "context_window": usage["context_window"],
            }
        )
    return None


def bounded_usage(value: object) -> dict[str, object] | None:
    if not isinstance(value, dict) or _tokens(value, "last_context") is None:
        return None
    return {
        key: count
        for key in ("last_context", "last_output", "context_window", "requests")
        if (count := _tokens(value, key)) is not None
    }


def antigravity_usage_metadata_json(summary: dict[str, object] | None) -> str | None:
    summary = bounded_usage(summary)
    if summary is None:
        return None
    return json.dumps({ANTIGRAVITY_USAGE_KEY: summary}, sort_keys=True, separators=(",", ":"))


def antigravity_usage_from_metadata(metadata_json: str | None) -> dict[str, object] | None:
    if not metadata_json:
        return None
    try:
        value = json.loads(metadata_json)
    except (ValueError, RecursionError):
        return None
    summary = value.get(ANTIGRAVITY_USAGE_KEY) if isinstance(value, dict) else None
    return bounded_usage(summary)


def antigravity_usage_footer_details(summary: dict[str, object] | None) -> dict[str, str]:
    context = last_context_tokens(summary)
    if context is None:
        return {}
    details = {"Context": f"{format_tokens(context)} (last request)"}
    if estimate := remaining_context_estimate(summary):
        details["Context remaining"] = estimate
    return details


class AntigravityUsageStatus:
    """Read the saved Antigravity usage summary of a session's latest finished turn."""

    def __init__(self, state: HubState) -> None:
        self.connection = state._connection

    def last_context(self, session_id: str) -> int | None:
        return last_context_tokens(self.last_usage(session_id))

    def last_usage(self, session_id: str) -> dict[str, object] | None:
        row = self.connection.execute(
            f"""SELECT jobs.status, results.safe_metadata_json
                FROM provider_jobs jobs
                LEFT JOIN provider_job_results results ON results.job_id = jobs.job_id
                WHERE jobs.topic_id = (
                        SELECT topic_id FROM agent_sessions
                        WHERE session_id = ? AND writer_mode = 'telegram'
                      )
                  AND jobs.session_id = ?
                  AND jobs.topic_sequence > COALESCE((
                        SELECT integer_value FROM runtime_checkpoints
                        WHERE checkpoint_key = 'antigravity-local-through:' || ?
                      ), 0)
                  AND jobs.status NOT IN ({",".join("?" for _ in _IN_FLIGHT)})
                ORDER BY jobs.topic_sequence DESC LIMIT 1""",
            (session_id, session_id, session_id, *_IN_FLIGHT),
        ).fetchone()
        if row is None or row["status"] not in {"result_ready", "completed"}:
            return None
        return antigravity_usage_from_metadata(row["safe_metadata_json"])
