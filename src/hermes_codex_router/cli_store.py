"""Shared filesystem, selection and evidence primitives for native CLI trees (ADR 0129)."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any

DIGEST = re.compile(r"[0-9a-f]{64}")
VERSION = re.compile(r"(?:0|[1-9][0-9]{0,5})(?:\.(?:0|[1-9][0-9]{0,5})){2}")
DIRECTORIES = ("objects", "candidates", "pairs", "quarantine", "runs", "selections")
DAY = 86400


def require(value: object, reason: str) -> None:
    if not value:
        raise ValueError(reason)


def stable(version: str) -> tuple[int, ...]:
    require(isinstance(version, str) and VERSION.fullmatch(version), "invalid_stable_version")
    return tuple(map(int, version.split(".")))


def choose(records, active: str, now: float, published) -> dict | None:
    """An unaged patch blocks its own minor train, not earlier trains."""
    releases = [stable(v) for v in published]
    eligible = []
    for record in records:
        version = stable(record["version"])
        if version <= stable(active) or record["admitted_at"] + DAY > now:
            continue
        if not any(v[:2] == version[:2] and v > version for v in releases):
            eligible.append(record)
    return max(eligible, key=lambda item: stable(item["version"]), default=None)


def decode(data: bytes) -> dict[str, Any]:
    def unique(pairs):
        result = dict(pairs)
        require(len(result) == len(pairs), "duplicate_key")
        return result

    result = json.loads(data, object_pairs_hook=unique)
    require(isinstance(result, dict), "invalid_record")
    return result


def read(path: Path) -> dict[str, Any]:
    info = path.lstat()
    require(
        path.is_absolute()
        and path.resolve() == path
        and stat.S_ISREG(info.st_mode)
        and info.st_uid == os.getuid()
        and info.st_nlink == 1
        and not info.st_mode & 0o077
        and info.st_size <= 65536,
        "unsafe_record",
    )
    return decode(path.read_bytes())


def sync(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write(path: Path, value: dict) -> None:
    data = json.dumps(value, sort_keys=True, allow_nan=False).encode() + b"\n"
    replace(path, data)


def replace(path: Path, data: bytes) -> None:
    require(len(data) <= 65536, "record_too_large")
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
        sync(path.parent)
    finally:
        Path(tmp).unlink(missing_ok=True)


def private_dir(path: Path) -> None:
    info = path.lstat()
    require(
        path.is_absolute()
        and path.resolve() == path
        and stat.S_ISDIR(info.st_mode)
        and info.st_uid == os.getuid()
        and not info.st_mode & 0o077,
        "unsafe_directory",
    )


def _location(store: Path) -> None:
    require(store.is_absolute() and store.resolve() == store, "unsafe_store_path")
    for parent in store.parents:
        info = parent.stat()
        require(
            info.st_uid in (0, os.getuid())
            and (not info.st_mode & 0o022 or (info.st_uid == 0 and info.st_mode & stat.S_ISVTX)),
            "unsafe_ancestor",
        )


def check(store: Path, name: str) -> None:
    _location(store)
    private_dir(store)
    require((store / "store.json").is_file(), "missing_store_marker")
    require(
        read(store / "store.json") == {"schema": 1, "component": name + "-cli-store"}, "wrong_store"
    )
    for child in DIRECTORIES:
        private_dir(store / child)


def initialize(store: Path, name: str) -> None:
    """The caller holds the installation's deploy lock. Never adopt an unknown tree."""
    _location(store)
    if store.exists():
        private_dir(store)
    if not store.exists() or not any(store.iterdir()):
        staging = Path(tempfile.mkdtemp(prefix=".cli-init-", dir=store.parent))
        try:
            for child in DIRECTORIES:
                (staging / child).mkdir(mode=0o700)
            (staging / "launch.lock").touch(mode=0o600, exist_ok=False)
            write(staging / "store.json", {"schema": 1, "component": name + "-cli-store"})
            staging.rename(store)
            sync(store.parent)
        finally:
            if staging.exists():
                shutil.rmtree(staging)
    check(store, name)


@contextmanager
def lock(store: Path, *, exclusive: bool = False, wait: float = 2.0):
    """The shared descriptor may be passed through exec. Never unlock a child's copy."""
    fd = os.open(store / "launch.lock", os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        require(
            stat.S_ISREG(info.st_mode)
            and info.st_nlink == 1
            and info.st_uid == os.getuid()
            and not info.st_mode & 0o077,
            "unsafe_lock",
        )
        deadline = time.monotonic() + wait
        while True:
            try:
                fcntl.flock(fd, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if exclusive or time.monotonic() >= deadline:
                    raise
                time.sleep(0.025)
        yield fd
    finally:
        os.close(fd)


def sha(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def tree_digest(root: Path, *, seal: bool = False) -> str:
    """Bind paths, file types, execute bits and contents, including every helper."""
    digest = hashlib.sha256()

    def visit(path):
        info = path.lstat()
        require(info.st_uid == os.getuid(), "foreign_owner")
        directory = stat.S_ISDIR(info.st_mode)
        require(directory or (stat.S_ISREG(info.st_mode) and info.st_nlink == 1), "unexpected_file")
        mode = 0o500 if directory or info.st_mode & 0o111 else 0o400
        if seal:
            path.chmod(mode)
        else:
            require(stat.S_IMODE(info.st_mode) == mode, "changed_mode")
        digest.update(os.fsencode(path.relative_to(root)) + b"\0")
        digest.update(b"d" if directory else b"x" if mode == 0o500 else b"f")
        if directory:
            for child in sorted(path.iterdir()):
                visit(child)
            if seal:
                sync(path)
        else:
            digest.update(bytes.fromhex(sha(path)))
            if seal:
                with path.open("rb") as stream:
                    os.fsync(stream.fileno())

    visit(root)
    return digest.hexdigest()
