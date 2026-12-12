"""Passive Linux change detection across one local listener observation.

Only a normal context exit completes the observation. Not a lease, exclusive
custody, a service identity check or permission to act on the listener.
"""

from __future__ import annotations

import ctypes
import os
import select
import stat
import sys
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path

from .unix_listener_custody import ProcessIdentity, process_identity, verify_listener

_IN_ATTRIB = 0x00000004
_IN_DELETE_SELF = 0x00000400
_IN_MOVE_SELF = 0x00000800


def _require_matching_pid_namespace(proc_root: Path, owner_pid: int) -> None:
    """Refuse if procfs numbers do not identify this process and its peer."""
    if int(os.readlink(proc_root / "self")) != os.getpid():
        raise ValueError("procfs PID numbering differs from this process")
    if os.readlink(proc_root / "self/ns/pid") != os.readlink(proc_root / str(owner_pid) / "ns/pid"):
        raise ValueError("listener PID namespace differs")


def _checked(result: int) -> int:
    if result < 0:
        number = ctypes.get_errno()
        raise OSError(number, os.strerror(number))
    return result


def _pidfd(pid: int) -> int:
    # Some Python builds omit the binding even on Linux with a recent libc.
    native = getattr(os, "pidfd_open", None)
    if native is not None:
        return native(pid, 0)
    try:
        acquire = ctypes.CDLL(None, use_errno=True).pidfd_open
    except AttributeError as error:
        raise ValueError("pidfd unavailable") from error
    acquire.argtypes = [ctypes.c_int, ctypes.c_uint]
    acquire.restype = ctypes.c_int
    return _checked(acquire(pid, 0))


def _events() -> int:
    try:
        init = ctypes.CDLL(None, use_errno=True).inotify_init1
    except AttributeError as error:
        raise ValueError("inotify unavailable") from error
    init.argtypes = [ctypes.c_int]
    init.restype = ctypes.c_int
    return _checked(init(os.O_NONBLOCK | os.O_CLOEXEC))


def _watch(fd: int, path: Path, *, directory: bool) -> None:
    # Watch the pinned inode, including a leaf symlink itself. Directory watches
    # cover movement of the directory, not other users' activity in e.g. /tmp.
    try:
        add = ctypes.CDLL(None, use_errno=True).inotify_add_watch
    except AttributeError as error:
        raise ValueError("inotify watch unavailable") from error
    add.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32]
    add.restype = ctypes.c_int
    mask = _IN_DELETE_SELF | _IN_MOVE_SELF
    if not directory:
        mask |= _IN_ATTRIB  # includes unlink while another name or FD survives
    item = os.open(path, os.O_PATH | os.O_NOFOLLOW | (os.O_DIRECTORY if directory else 0))
    try:
        _checked(add(fd, os.fsencode(f"/proc/self/fd/{item}"), mask))
        if not os.path.samestat(os.fstat(item), path.lstat()):
            raise ValueError("listener path changed while arming observation")
    finally:
        os.close(item)


def _watch_path(fd: int, path: Path) -> Path:
    for hop in range(2):
        if not path.is_absolute() or ".." in path.parts:
            raise ValueError("noncanonical listener path")
        for parent in reversed(path.parents):
            _watch(fd, parent, directory=True)
        _watch(fd, path, directory=False)
        mode = path.lstat().st_mode
        if stat.S_ISSOCK(mode):
            return path
        if hop or not stat.S_ISLNK(mode):
            raise ValueError("expected a socket or one direct socket alias")
        path = path.parent / path.readlink()
    raise ValueError("unresolved listener path")


@contextmanager
def observe_listener(path: Path, pid: int) -> Iterator[ProcessIdentity]:
    """Bracket a short passive check. Missing evidence or any event invalidates it."""
    if sys.platform != "linux" or not 0 < pid < 2**31:
        raise ValueError("unsupported listener observation")
    with ExitStack() as stack:
        death = _pidfd(pid)
        stack.callback(os.close, death)
        _require_matching_pid_namespace(Path("/proc"), pid)
        owner = process_identity(pid)
        if owner.uid != os.getuid():
            raise ValueError("foreign listener owner")
        events = _events()
        stack.callback(os.close, events)
        poll = select.poll()
        for descriptor in (death, events):
            poll.register(descriptor, select.POLLIN)
        resolved = _watch_path(events, path)
        inode = verify_listener(resolved, owner)
        # Never drain: moves, death, watch loss, overflow and poll errors all refuse.
        if poll.poll(0):
            raise ValueError("listener changed during setup")
        yield owner
        if verify_listener(resolved, owner) != inode or poll.poll(0):
            raise ValueError("listener changed during observation")
