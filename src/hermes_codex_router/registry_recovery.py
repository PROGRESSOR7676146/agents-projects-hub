"""Owner-local, narrowly scoped recovery of a registry with missing paths."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import secrets
import stat
import sys
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .project_admin import registry_lock
from .registry import PROJECT_ID, RegistryError, load_registry


@dataclass
class _RecoveryState:
    replaced: bool = False
    sync_error: RegistryError | None = None


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise RegistryError("duplicate JSON object key")
        result[key] = value
    return result


def _absolute_path(value: object) -> Path:
    if not isinstance(value, str) or not value or value != value.strip():
        raise RegistryError("path must be an exact absolute path")
    path = Path(value)
    if not path.is_absolute() or str(path) != value or path.resolve(strict=False) != path:
        raise RegistryError("path must be canonical and absolute, without symlinks")
    return path


def _require_missing(path: Path) -> None:
    # Walk from pinned directory descriptors: no existing component is followed.
    flags = getattr(os, "O_PATH", os.O_RDONLY) | os.O_DIRECTORY | os.O_NOFOLLOW
    with ExitStack() as stack:
        parent = os.open("/", flags)
        stack.callback(_close, parent)
        chain = []
        for index, part in enumerate(path.parts[1:]):
            try:
                info = os.stat(part, dir_fd=parent, follow_symlinks=False)
            except FileNotFoundError:
                for ancestor, name, fd in chain:
                    try:
                        entry = os.stat(name, dir_fd=ancestor, follow_symlinks=False)
                    except FileNotFoundError as exc:
                        raise RegistryError("selected path ancestry changed") from exc
                    if not stat.S_ISDIR(entry.st_mode) or _identity(entry) != _identity(
                        os.fstat(fd)
                    ):
                        raise RegistryError("selected path ancestry changed")
                return
            if stat.S_ISLNK(info.st_mode):
                raise RegistryError("selected path has a symlink component")
            if index == len(path.parts) - 2:
                raise RegistryError("selected path exists; recovery refuses")
            if not stat.S_ISDIR(info.st_mode):
                raise RegistryError("selected path ancestor is not a directory")
            child = os.open(part, flags, dir_fd=parent)
            stack.callback(_close, child)
            if _identity(info) != _identity(os.fstat(child)):
                raise RegistryError("selected path ancestry changed")
            chain.append((parent, part, child))
            parent = child
    raise RegistryError("selected path exists; recovery refuses")


def _close(fd: int) -> None:
    active = sys.exception()
    try:
        os.close(fd)
    except Exception:
        if active is None:
            raise


def _identity(info: os.stat_result) -> tuple[int, int]:
    return info.st_dev, info.st_ino


def _regular(fd: int) -> os.stat_result:
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise RegistryError("file must be regular and without hard links")
    return info


def _check_entry(directory: int, name: str, fd: int) -> None:
    info = _regular(fd)
    entry = os.stat(name, dir_fd=directory, follow_symlinks=False)
    if (
        not stat.S_ISREG(entry.st_mode)
        or entry.st_nlink != 1
        or _identity(entry) != _identity(info)
    ):
        raise RegistryError("file identity changed")


def _read_fd(fd: int) -> bytes:
    before = _regular(fd)
    os.lseek(fd, 0, os.SEEK_SET)
    chunks = []
    while chunk := os.read(fd, 1024 * 1024):
        chunks.append(chunk)
    after = _regular(fd)
    if (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
        after.st_size,
        after.st_mtime_ns,
        after.st_ctime_ns,
    ):
        raise RegistryError("file changed while reading")
    return b"".join(chunks)


@contextmanager
def _pinned_parent(path: Path):
    if ".." in path.parts:
        raise RegistryError("registry path must be canonical")
    path = Path(os.path.abspath(path))
    if not path.name:
        raise RegistryError("registry path must name a file")
    directory_flags = os.O_DIRECTORY | os.O_NOFOLLOW
    search_flags = getattr(os, "O_PATH", os.O_RDONLY) | directory_flags
    read_flags = os.O_RDONLY | directory_flags
    with ExitStack() as stack:
        parts = path.parent.parts[1:]
        root = os.open("/", search_flags if parts else read_flags)
        stack.callback(_close, root)
        chain = []
        parent = root
        for index, part in enumerate(parts):
            fd = os.open(
                part, read_flags if index == len(parts) - 1 else search_flags, dir_fd=parent
            )
            stack.callback(_close, fd)
            chain.append((parent, part, fd))
            parent = fd

        def check() -> None:
            for ancestor, name, fd in chain:
                entry = os.stat(name, dir_fd=ancestor, follow_symlinks=False)
                if not stat.S_ISDIR(entry.st_mode) or _identity(entry) != _identity(os.fstat(fd)):
                    raise RegistryError("registry directory ancestry changed")

        check()
        yield path, parent, check


def _candidate(
    source: bytes, project_id: str, allowed_root: str
) -> tuple[dict[str, Any], Path, Path]:
    try:
        document = json.loads(source, object_pairs_hook=_unique_object)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RegistryError("cannot parse registry JSON") from exc
    if not isinstance(document, dict):
        raise RegistryError("registry must be an object")
    projects = document.get("projects")
    roots = document.get("allowed_roots")
    if not isinstance(projects, list) or not isinstance(roots, list):
        raise RegistryError("registry arrays are invalid")
    if PROJECT_ID.fullmatch(project_id) is None:
        raise RegistryError("invalid project_id")
    selected = [
        p
        for p in projects
        if isinstance(p, dict)
        and isinstance(p.get("project_id"), str)
        and p["project_id"].strip() == project_id
    ]
    removed_root = _absolute_path(allowed_root)
    canonical_roots = [_absolute_path(root) for root in roots]
    equivalent_roots = [root for root in canonical_roots if root == removed_root]
    if (
        len(selected) != 1
        or selected[0]["project_id"] != project_id
        or roots.count(allowed_root) != 1
        or len(equivalent_roots) != 1
    ):
        raise RegistryError("project and allowed root must each match exactly once")
    selected_project = selected[0]
    project_path = _absolute_path(selected_project.get("root"))
    _require_missing(project_path)
    _require_missing(removed_root)
    for project in projects:
        if project is selected_project:
            continue
        if not isinstance(project, dict):
            raise RegistryError("invalid remaining project")
        if _absolute_path(project.get("root")).is_relative_to(removed_root):
            raise RegistryError("selected root contains a remaining project")
    document["projects"] = [p for p in projects if p is not selected_project]
    document["allowed_roots"] = [root for root in roots if root != allowed_root]
    return document, project_path, removed_root


def _recover_registry(
    registry_path: Path,
    *,
    project_id: str,
    allowed_root: str,
    snapshot: str | None = None,
    state: _RecoveryState,
) -> dict[str, Any]:
    """Preview, or apply only the exact preview under the shared registry lock."""
    with _pinned_parent(registry_path) as (registry_path, directory, check_parent):
        # Reject an unsafe source before creating the lock sidecar; re-open under lock.
        for attempt in range(3):
            initial_fd = os.open(
                registry_path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory
            )
            try:
                try:
                    _regular(initial_fd)
                except RegistryError:
                    info = os.fstat(initial_fd)
                    if stat.S_ISREG(info.st_mode) and info.st_nlink == 0 and attempt < 2:
                        continue
                    raise
                break
            finally:
                _close(initial_fd)
        with registry_lock(registry_path, dir_fd=directory) as lock_fd:
            check_parent()
            lock_name = f".{registry_path.name}.lock"
            source_fd = os.open(
                registry_path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory
            )
            try:
                _check_entry(directory, registry_path.name, source_fd)
                source_info = _regular(source_fd)
                source = _read_fd(source_fd)
                digest = hashlib.sha256()
                digest.update(b"hub-registry-recovery-v2\0")
                parent_info = os.fstat(directory)
                digest.update(
                    json.dumps(
                        [
                            str(registry_path),
                            project_id,
                            allowed_root,
                            parent_info.st_dev,
                            parent_info.st_ino,
                            source_info.st_dev,
                            source_info.st_ino,
                            source_info.st_size,
                            source_info.st_mtime_ns,
                            source_info.st_ctime_ns,
                        ],
                        ensure_ascii=False,
                    ).encode("utf-8")
                )
                digest.update(b"\0")
                digest.update(source)
                token = digest.hexdigest()
                if snapshot is not None and snapshot != token:
                    raise RegistryError("stale or mismatched snapshot")
                document, project_path, removed_root = _candidate(source, project_id, allowed_root)
                payload = (json.dumps(document, ensure_ascii=False, indent=2) + "\n").encode(
                    "utf-8"
                )
                if snapshot is None:
                    load_registry(registry_path, source=payload)
                    check_parent()
                    _check_entry(directory, lock_name, lock_fd)
                    _check_entry(directory, registry_path.name, source_fd)
                    current_info = _regular(source_fd)
                    if (current_info.st_mtime_ns, current_info.st_ctime_ns) != (
                        source_info.st_mtime_ns,
                        source_info.st_ctime_ns,
                    ) or _read_fd(source_fd) != source:
                        raise RegistryError("registry changed after snapshot")
                else:
                    name = f".{registry_path.name}.{secrets.token_hex(16)}"
                    candidate_fd = os.open(
                        name,
                        os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_NOFOLLOW,
                        0o600,
                        dir_fd=directory,
                    )
                    replaced = False
                    try:
                        view = memoryview(payload)
                        while view:
                            written = os.write(candidate_fd, view)
                            if not written:
                                raise OSError("short candidate write")
                            view = view[written:]
                        os.fchmod(candidate_fd, 0o600)
                        os.fsync(candidate_fd)
                        _check_entry(directory, name, candidate_fd)
                        candidate = _read_fd(candidate_fd)
                        if candidate != payload:
                            raise RegistryError("candidate changed before validation")
                        load_registry(registry_path.parent / name, source=candidate)
                        check_parent()
                        _check_entry(directory, lock_name, lock_fd)
                        _check_entry(directory, registry_path.name, source_fd)
                        current_info = _regular(source_fd)
                        if (current_info.st_mtime_ns, current_info.st_ctime_ns) != (
                            source_info.st_mtime_ns,
                            source_info.st_ctime_ns,
                        ) or _read_fd(source_fd) != source:
                            raise RegistryError("registry changed after snapshot")
                        _check_entry(directory, name, candidate_fd)
                        if _read_fd(candidate_fd) != candidate:
                            raise RegistryError("candidate changed after validation")
                        check_parent()
                        _check_entry(directory, lock_name, lock_fd)
                        _check_entry(directory, registry_path.name, source_fd)
                        _check_entry(directory, name, candidate_fd)
                        _require_missing(project_path)
                        _require_missing(removed_root)
                        os.replace(
                            name, registry_path.name, src_dir_fd=directory, dst_dir_fd=directory
                        )
                        replaced = True
                        state.replaced = True
                        try:
                            os.fsync(directory)
                        except OSError as exc:
                            state.sync_error = RegistryError(
                                "registry replaced, but directory sync failed; outcome uncertain"
                            )
                            raise state.sync_error from exc
                    finally:
                        active = sys.exception()
                        try:
                            try:
                                if not replaced:
                                    _check_entry(directory, name, candidate_fd)
                                    os.unlink(name, dir_fd=directory)
                            finally:
                                os.close(candidate_fd)
                        except Exception:
                            if active is None:
                                raise

            finally:
                _close(source_fd)
            return {
                "ok": True,
                "applied": snapshot is not None,
                "snapshot": token,
                "project_id": project_id,
                "allowed_root": allowed_root,
                "notice": "Bindings and sessions remain; no data was deleted or archived and no work was replayed.",
            }


def recover_registry(
    registry_path: Path, *, project_id: str, allowed_root: str, snapshot: str | None = None
) -> dict[str, Any]:
    state = _RecoveryState()
    try:
        return _recover_registry(
            registry_path,
            project_id=project_id,
            allowed_root=allowed_root,
            snapshot=snapshot,
            state=state,
        )
    except Exception as exc:
        if state.replaced and exc is not state.sync_error:
            raise RegistryError("registry replaced; cleanup failed, check the result") from exc
        if isinstance(exc, RegistryError):
            raise
        if isinstance(exc, (OSError, RuntimeError, ValueError)):
            raise RegistryError("filesystem refused registry recovery") from exc
        raise


def add_parser(commands: Any) -> None:
    parser = commands.add_parser(
        "registry-recover", help="preview or apply owner-local missing registry entry recovery"
    )
    parser.add_argument("registry", type=Path)
    parser.add_argument("--project-id", required=True)
    parser.add_argument("--allowed-root", required=True)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--snapshot")


def run(args: argparse.Namespace) -> int:
    if args.apply != (args.snapshot is not None):
        raise RegistryError("--apply and --snapshot must be provided together")
    result = recover_registry(
        args.registry,
        project_id=args.project_id,
        allowed_root=args.allowed_root,
        snapshot=args.snapshot,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0
