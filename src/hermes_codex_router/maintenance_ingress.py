"""Local startup barrier for an attended change with a separate archive owner."""

from __future__ import annotations

import hashlib
import json
import os
import stat
import threading
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Callable

from .diagnostic_log import survived

if TYPE_CHECKING:
    from .state import HubState


def wait_before_polling(
    db: Path | None,
    stop: threading.Event,
    heartbeat: Callable[[], None],
    *,
    on_hold: Callable[[], None] | None = None,
) -> bool:
    """Hold an observable descriptor until the operator removes this exact startup marker."""
    if db is None:
        return not stop.is_set()  # No marker for an in-memory state.
    state_path = db.resolve()
    path = state_path.with_name(state_path.name + ".hold-ingress")
    try:
        original = path.lstat()
    except FileNotFoundError:
        return not stop.is_set()
    if stat.S_ISLNK(original.st_mode):
        raise OSError("symlink ingress hold")
    if (
        not stat.S_ISREG(original.st_mode)
        or original.st_uid != os.geteuid()
        or original.st_nlink != 1
        or stat.S_IMODE(original.st_mode) != 0o600
    ):
        raise RuntimeError("unsafe ingress hold")
    # The supervisor can release as soon as this descriptor is visible.
    if on_hold is not None:
        on_hold()
    fd = os.open(path, os.O_NOFOLLOW | os.O_RDONLY | os.O_NONBLOCK)
    try:
        opened = os.fstat(fd)
        if not os.path.samestat(original, opened) or original.st_ctime_ns != opened.st_ctime_ns:
            raise RuntimeError("ingress hold changed")
        while not stop.is_set():
            try:
                current = path.lstat()
            except FileNotFoundError:
                if os.fstat(fd).st_nlink != 0:
                    raise RuntimeError("ingress hold moved") from None
                return not stop.is_set()
            if (
                not os.path.samestat(original, current)
                or original.st_ctime_ns != current.st_ctime_ns
            ):
                raise RuntimeError("ingress hold changed")
            heartbeat()
            stop.wait(1)
        return False
    finally:
        os.close(fd)


def poll_digest(identity: str, pid: int, marker: str, offset: int | None, success: str) -> str:
    """Bind the actual getUpdates argument, including an absent cursor, to one process."""
    fields = ["poll-stop-v1", identity, pid, marker, offset, success]
    return hashlib.sha256(json.dumps(fields, separators=(",", ":")).encode()).hexdigest()


def record_poll_stop(
    state: HubState, identity: str, marker: str | None, offset: int | None, success: datetime | None
) -> None:
    """Best effort on normal loop exit only. Absence or eviction blocks a transition."""
    if not marker or success is None:
        return
    try:
        detail = poll_digest(identity, os.getpid(), marker, offset, success.isoformat())
        state.record_runtime_event(identity, "info", "telegram_poll_stopped", detail)
    except Exception as error:
        survived("maintenance_ingress.stop_receipt", error)
