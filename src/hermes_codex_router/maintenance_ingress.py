"""Local startup barrier for an attended change with a separate archive owner."""

from __future__ import annotations

import os
import stat
import threading
from pathlib import Path
from typing import Callable


def wait_before_polling(
    db: Path | None, stop: threading.Event, heartbeat: Callable[[], None]
) -> bool:
    """Hold an observable descriptor until the operator removes this exact startup marker."""
    if db is None:
        return not stop.is_set()  # No marker for an in-memory state.
    state_path = db.resolve()
    path = state_path.with_name(state_path.name + ".hold-ingress")
    try:
        fd = os.open(path, os.O_NOFOLLOW | os.O_RDONLY | os.O_NONBLOCK)
    except FileNotFoundError:
        return not stop.is_set()
    try:
        original = os.fstat(fd)
        if (
            not stat.S_ISREG(original.st_mode)
            or original.st_uid != os.geteuid()
            or original.st_nlink != 1
            or stat.S_IMODE(original.st_mode) != 0o600
        ):
            raise RuntimeError("unsafe ingress hold")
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
