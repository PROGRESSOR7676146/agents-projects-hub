"""Versioned handoff between the evening publisher and the external backup runner."""

from __future__ import annotations

import fcntl
import json
import os
import re
import stat
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

HEX = re.compile(r"[a-f0-9]{64}")
TAG = re.compile(r"v(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)")
COMMON = {
    "format",
    "state",
    "reason",
    "night_date",
    "issued_at",
    "valid_from",
    "expires_at",
    "toolchain_sha256",
}
PLAN = {"tag", "git_sha", "plan_dir", "plan_sha256", "ticket_sha256"}


def _require(value, message):
    if not value:
        raise ValueError(message)


def _instant(day: date, hour: int, minute: int, zone: ZoneInfo) -> int:
    wall = datetime.combine(day, time(hour, minute))
    first = wall.replace(tzinfo=zone)
    _require(first.utcoffset() == first.replace(fold=1).utcoffset(), "ambiguous or missing window")
    return int(first.timestamp())


def for_evening(now: datetime, zone: ZoneInfo, toolchain: str) -> dict:
    _require(now.tzinfo is not None, "timezone required")
    local = now.astimezone(zone)
    _require(local.hour >= 18, "outside evening preparation period")
    day = local.date() + timedelta(days=1)
    _require(isinstance(toolchain, str) and HEX.fullmatch(toolchain), "invalid toolchain digest")
    return {
        "format": 2,
        "night_date": day.isoformat(),
        "issued_at": int(now.timestamp()),
        "valid_from": _instant(day, 3, 0, zone),
        "expires_at": _instant(day, 5, 20, zone),
        "toolchain_sha256": toolchain,
        "state": "skip",
        "reason": "preparation_incomplete",
    }


def validate(record: dict, now: float, zone: ZoneInfo, toolchain: str) -> None:
    """Validate the snapshot against the runner's own date, clock and qualified kit."""
    _require(
        isinstance(record, dict) and type(record.get("format")) is int and record["format"] == 2,
        "unknown selection",
    )
    _require(
        all(type(record.get(k)) is int for k in ("issued_at", "valid_from", "expires_at")),
        "invalid selection time",
    )
    _require(record["valid_from"] <= now < record["expires_at"], "outside selection window")
    # Derive both ends from the independently observed date. A publisher cannot extend the window.
    local = datetime.fromtimestamp(now, zone)
    _require(record.get("night_date") == local.date().isoformat(), "different backup night")
    issued = record["issued_at"]
    prev = local.date() - timedelta(days=1)
    _require(
        _instant(prev, 18, 0, zone) <= issued < _instant(local.date(), 0, 0, zone),
        "invalid evening issuance",
    )
    expected = for_evening(datetime.fromtimestamp(issued, zone), zone, toolchain)
    _require(
        all(record.get(k) == expected[k] for k in COMMON - {"reason", "state"}),
        "different selection window or toolchain",
    )
    reason = record.get("reason")
    _require(
        isinstance(reason, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,63}", reason), "invalid reason"
    )
    if record.get("state") == "skip":
        _require(set(record) == COMMON, "skip contains unexpected fields")
        return
    _require(
        set(record) == COMMON | PLAN and record.get("state") == "ready" and reason == "qualified",
        "invalid ready selection",
    )
    _require(isinstance(record["tag"], str) and TAG.fullmatch(record["tag"]), "invalid release tag")
    _require(
        isinstance(record["git_sha"], str) and re.fullmatch(r"[a-f0-9]{40}", record["git_sha"]),
        "invalid release revision",
    )
    for k in ("plan_sha256", "ticket_sha256"):
        _require(isinstance(record[k], str) and HEX.fullmatch(record[k]), "invalid plan binding")
    _require(isinstance(record["plan_dir"], str), "invalid plan directory")
    path = Path(record["plan_dir"])
    _require(
        path.is_absolute() and ".." not in path.parts and path.name.startswith("plan-"),
        "invalid plan directory",
    )


@contextmanager
def lock(path: Path) -> Iterator[None]:
    fd = os.open(path, os.O_NOFOLLOW | os.O_CREAT | os.O_RDWR | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        _require(
            stat.S_ISREG(info.st_mode)
            and info.st_uid == os.getuid()
            and stat.S_IMODE(info.st_mode) == 0o600,
            "unsafe lock",
        )
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def publish(path: Path, record: dict) -> None:
    """Short stable-inode lock, durable replacement, no preparation under the handoff lock."""
    with lock(path.with_name(path.name + ".lock")):
        fd, name = tempfile.mkstemp(dir=path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(record, stream, sort_keys=True)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(name, path)
            parent = os.open(path.parent, os.O_DIRECTORY | os.O_RDONLY)
            try:
                os.fsync(parent)
            finally:
                os.close(parent)
        finally:
            Path(name).unlink(missing_ok=True)


def verify_kit(script, name, digest):
    from .runtime_release import UserRuntimeRelease

    root = Path(sys.prefix).parent
    _require(
        Path(script).resolve(strict=True) == root / "ops" / name
        and Path(sys.executable).resolve(strict=True).is_relative_to(root)
        and Path(__file__).resolve(strict=True).is_relative_to(root),
        "operation outside qualified toolchain",
    )
    UserRuntimeRelease(root, digest).verify()
