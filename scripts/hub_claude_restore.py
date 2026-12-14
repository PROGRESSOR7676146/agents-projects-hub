"""Restore of the Claude CLI store from an archive capture (ADR 0130); standard library only.

The caller holds the deploy lock, has checked the installation and injects the
active release's post-check. Nothing here changes the capture directory: the
slice is verified, copied into a private sibling of the store path while the
copy is hashed, checked with the store's own rules, given its restore boundary
and published with one rename. Before that rename every failure removes only
the directory this call created; the store path stays as it was.
"""

from __future__ import annotations

import hashlib
import os
import re
import stat
import tempfile
from pathlib import Path
from typing import Any

try:
    from scripts import hub_claude_store as claude_store
except ImportError:  # loaded by scripts/hub_deploy.py, which registers the store module first
    import hub_claude_store as claude_store  # type: ignore[no-redef]

need = claude_store.need
StoreRefused = claude_store.StoreRefused

RECORD = "capture.json"
SLICE = "store"
MAX_RECORD_BYTES = 16 << 20
MAX_ENTRIES = 2 * claude_store.MAX_CAPTURE_RECORDS
_HEX = re.compile(r"[0-9a-f]{64}")
_RECORD_KEYS = {
    "kind",
    "schema",
    "capture_id",
    "captured_at",
    "store",
    "marker",
    "hub_git_sha",
    "rules",
    "current",
    "rollback",
    "boundary",
    "hold_ms",
    "inventory",
    "inventory_sha256",
}
_BRIEF_KEYS = {"id", "version", "sha256", "reason", "selected_at"}


def _canonical_path(path: Path, label: str) -> None:
    need(
        path.is_absolute()
        and str(path) == os.path.normpath(path)
        and str(path.resolve()) == str(path),
        label + " must be canonical",
    )


def check_destination(store: Path) -> None:
    """The store path is absent or an empty private directory, under safe ancestors."""
    need(
        store.is_absolute() and str(store) == os.path.normpath(store) and store.name,
        "store path must be canonical",
    )
    _canonical_path(store.parent, "store parent")
    claude_store._safe_ancestors(store, "store")  # the parent and every ancestor
    if not claude_store._absent(store):
        info = store.lstat()
        need(
            stat.S_ISDIR(info.st_mode)
            and info.st_uid == os.geteuid()
            and stat.S_IMODE(info.st_mode) & 0o022 == 0
            and next(store.iterdir(), None) is None,
            "restore needs an absent or empty store path",
        )


def check_source(source: Path, store: Path) -> None:
    _canonical_path(source, "capture directory")
    claude_store._safe_ancestors(source, "capture directory")
    info = source.lstat()
    need(
        stat.S_ISDIR(info.st_mode)
        and info.st_uid == os.geteuid()
        and stat.S_IMODE(info.st_mode) & 0o022 == 0,
        "capture directory must be owned and not writable by others",
    )
    need(
        source != store and store not in source.parents and source not in store.parents,
        "capture directory and store path overlap",
    )
    need(sorted(os.listdir(source)) == [RECORD, SLICE], "capture directory holds other entries")
    need(stat.S_ISDIR((source / SLICE).lstat().st_mode), "capture slice is not a directory")


def _brief(value: object, label: str) -> dict[str, Any]:
    need(
        isinstance(value, dict)
        and set(value) == _BRIEF_KEYS
        and claude_store._SELECTION.fullmatch(str(value["id"]))
        and _HEX.fullmatch(str(value["sha256"])),
        "invalid capture record: " + label,
    )
    assert isinstance(value, dict)
    return value


def read_record(source: Path) -> dict[str, Any]:
    """The capture record, with exactly the fields of schema 1 and today's store rules."""
    # Nonblocking: a FIFO in its place must not hang the restore under the lock.
    fd = os.open(source / RECORD, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        need(stat.S_ISREG(os.fstat(stream.fileno()).st_mode), "invalid capture record")
        data = stream.read(MAX_RECORD_BYTES + 1)
    need(len(data) <= MAX_RECORD_BYTES, "capture record is too large")
    try:
        record = claude_store.strict_json(data)
    except ValueError:
        raise StoreRefused("capture record is not valid JSON") from None
    need(isinstance(record, dict) and set(record) == _RECORD_KEYS, "invalid capture record")
    canonical = claude_store._canonical  # exact types: JSON true is not 1
    need(
        record["kind"] == claude_store.CAPTURE_KIND
        and canonical(record["schema"]) == canonical(claude_store.CAPTURE_SCHEMA)
        and canonical(record["marker"]) == canonical(claude_store.MARKER)
        and canonical(record["rules"]) == canonical(claude_store.RULES),
        "capture uses another record kind or store rules",
    )
    need(
        isinstance(record["capture_id"], str)
        and claude_store._CAPTURE_ID.fullmatch(record["capture_id"])
        and claude_store._GIT.fullmatch(str(record["hub_git_sha"]))
        and type(record["captured_at"]) is int
        and type(record["hold_ms"]) is int
        and isinstance(record["store"], str)
        and isinstance(record["inventory"], list)
        and isinstance(record["inventory_sha256"], str),
        "invalid capture record",
    )
    _brief(record["current"], "current")
    rollback = record["rollback"]
    need(
        isinstance(rollback, dict)
        and set(rollback) == {"previous", "disposition", "target"}
        and (
            rollback["previous"] is None
            or claude_store._SELECTION.fullmatch(str(rollback["previous"]))
        ),
        "invalid capture record: rollback",
    )
    if rollback["target"] is not None:
        _brief(rollback["target"], "rollback target")
    claude_store.check_boundary(record["boundary"])
    inventory_sha256 = hashlib.sha256(claude_store._canonical(record["inventory"])).hexdigest()
    need(inventory_sha256 == record["inventory_sha256"], "capture inventory digest mismatch")
    return record


def _shape(path: str, kind: str, entry: dict[str, Any]) -> None:
    """Only the store's own layout: fixed names, digests, selection IDs, record files."""
    parts = path.split("/")
    need(
        all(part not in {"", ".", ".."} and "\x00" not in part for part in parts),
        "invalid inventory path",
    )
    head, depth = parts[0], len(parts)
    name = parts[-1]
    record = name.endswith(".json") and not name.startswith(".")
    selection_id = (
        depth > 1 and head == "selections" and claude_store._SELECTION.fullmatch(parts[1])
    )
    digest = depth > 1 and head == "objects" and _HEX.fullmatch(parts[1])
    allowed = {
        1: (path in {"store.json", claude_store.BOUNDARY} and kind == "file")
        or (path == "current" and kind == "link")
        or (
            path in claude_store.SLICE_TOP - {"store.json", claude_store.BOUNDARY, "current"}
            and kind == "dir"
        ),
        2: (head == "candidates" and kind == "file" and _HEX.fullmatch(name.removesuffix(".json")))
        or (head in {"pairs", "quarantine"} and kind == "file" and record)
        or ((digest or selection_id) and kind == "dir"),
        3: (digest and name == "claude" and kind == "file")
        or (selection_id and name == "selection.json" and kind == "file")
        or (selection_id and name == "claude" and kind == "link"),
    }.get(depth, False)
    need(bool(allowed), "unexpected inventory path: " + path)
    if kind == "link":
        target = entry.get("target")
        expected = (
            claude_store._SELECTION.fullmatch(str(target).removeprefix("selections/"))
            and str(target).startswith("selections/")
            if path == "current"
            else re.fullmatch(r"\.\./\.\./objects/[0-9a-f]{64}/claude", str(target))
        )
        need(bool(expected) and set(entry) == {"path", "type", "target"}, "invalid link: " + path)
        return
    mode = entry.get("mode")
    need(type(mode) is int, "invalid mode in inventory: " + path)
    claude_store.check_mode(path, kind, mode)  # the policy capture applied
    if kind == "dir":
        need(set(entry) == {"path", "type", "mode"}, "invalid dir: " + path)
    else:
        need(
            set(entry) == {"path", "type", "mode", "size", "sha256"}
            and type(entry["size"]) is int
            and entry["size"] >= 0
            and _HEX.fullmatch(str(entry["sha256"])),
            "invalid file: " + path,
        )
    if digest:  # the object hashes to its name
        need(depth == 2 or entry["sha256"] == parts[1], "object does not match its digest")


def check_inventory(record: dict[str, Any]) -> dict[str, dict[str, Any]]:
    inventory = record["inventory"]
    need(len(inventory) <= MAX_ENTRIES, "capture inventory is too large")
    entries: dict[str, dict[str, Any]] = {}
    for entry in inventory:
        need(isinstance(entry, dict) and isinstance(entry.get("path"), str), "invalid inventory")
        path, kind = entry["path"], entry.get("type")
        need(kind in {"dir", "file", "link"}, "invalid inventory type: " + path)
        _shape(path, kind, entry)
        parent = path.rpartition("/")[0]
        need(not parent or entries.get(parent, {}).get("type") == "dir", "orphan path: " + path)
        entries[path] = entry
    need(
        list(entries) == sorted(set(entries)) == [e["path"] for e in inventory],
        "unsorted inventory",
    )
    return entries


def check_tree(root: Path, entries: dict[str, dict[str, Any]]) -> None:
    """The slice holds exactly the inventory; links are compared, never followed."""
    found = set()
    for parent, directories, names in os.walk(root, onerror=claude_store.walk_error):
        for name in directories + names:
            path = Path(parent) / name
            relative = str(path.relative_to(root))
            entry = entries.get(relative)
            need(entry is not None, "capture slice holds an unlisted path: " + relative)
            assert entry is not None
            info = path.lstat()
            if entry["type"] == "link":
                ok = stat.S_ISLNK(info.st_mode) and os.readlink(path) == entry["target"]
            else:
                kind = stat.S_ISDIR if entry["type"] == "dir" else stat.S_ISREG
                ok = kind(info.st_mode) and stat.S_IMODE(info.st_mode) == entry["mode"]
                if entry["type"] == "file":
                    ok = ok and info.st_size == entry["size"]
            need(ok, "capture slice does not match its inventory: " + relative)
            found.add(relative)
    need(found == set(entries), "capture slice misses inventory paths")


def _open_beneath(root_fd: int, relative: str) -> int:
    """Open a regular file below ``root_fd`` without following any link on the way."""
    parts = relative.split("/")
    current = root_fd
    try:
        for part in parts[:-1]:
            directory = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=current)
            if current != root_fd:
                os.close(current)
            current = directory
        # Nonblocking: a FIFO swapped in after checking cannot hang the restore.
        return os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=current)
    finally:
        if current != root_fd:
            os.close(current)


def _copy(root_fd: int, entry: dict[str, Any], target: Path) -> None:
    """Copy one file and hash the copy: a source changed after checking cannot enter."""
    digest = hashlib.sha256()
    size = 0
    fd = _open_beneath(root_fd, entry["path"])
    with os.fdopen(fd, "rb") as source:
        need(stat.S_ISREG(os.fstat(source.fileno()).st_mode), "not a file: " + entry["path"])
        out = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(out, "wb") as copy:
            for block in iter(lambda: source.read(1 << 20), b""):
                size += len(block)
                need(size <= entry["size"], "restored file does not match: " + entry["path"])
                digest.update(block)
                copy.write(block)
            copy.flush()
            os.fchmod(copy.fileno(), entry["mode"])  # synced with the content
            os.fsync(copy.fileno())
    need(
        size == entry["size"] and digest.hexdigest() == entry["sha256"],
        "restored file does not match: " + entry["path"],
    )


def _abandoned(store: Path, own: Path, source: Path) -> list[str]:
    """Possibly staging left by an interrupted restore: named, never removed here."""
    prefix = "." + store.name + ".restore-"
    source_identity = _directory_identity(source)
    return sorted(
        item.name
        for item in store.parent.iterdir()
        if item.name.startswith(prefix)
        and item.name != own.name
        # lstat only: a link is neither followed nor named.
        and _directory_identity(item) not in {None, source_identity}
    )


def _directory_identity(path: Path) -> tuple[int, int] | None:
    info = path.lstat()
    return (info.st_dev, info.st_ino) if stat.S_ISDIR(info.st_mode) else None


def check_disjoint(source: Path, store: Path) -> None:
    """By identity, not by name: a bind mount can alias the capture directory."""
    inside = {
        (info.st_dev, info.st_ino)
        for info in (
            Path(parent).lstat()
            for parent, _, _ in os.walk(source, onerror=claude_store.walk_error)
        )
    }
    for path in (store.parent, *store.parent.parents):
        info = path.stat()
        need((info.st_dev, info.st_ino) not in inside, "capture directory and store path overlap")


def restore(
    store: Path,
    source: Path,
    *,
    hub_git_sha: str,
    post_check: claude_store.PostCheck,
    now: float,
    as_baseline: bool = False,
) -> dict[str, Any]:
    """Verify, build beside the store path and publish with one rename (ADR 0130)."""
    need(type(as_baseline) is bool, "invalid restore mode")
    check_destination(store)
    check_source(source, store)
    record = read_record(source)
    need(
        record["hub_git_sha"] == hub_git_sha,
        "capture belongs to another Hub release than the active one",
    )
    entries = check_inventory(record)
    check_tree(source / SLICE, entries)
    check_disjoint(source, store)
    staging = Path(tempfile.mkdtemp(prefix="." + store.name + ".restore-", dir=store.parent))
    identity = _directory_identity(staging)
    try:
        _copy_slice(staging, source, record, entries)
        result = _build(
            staging, store, record, post_check=post_check, now=now, as_baseline=as_baseline
        )
        result["abandoned_staging"] = _abandoned(store, staging, source)
        check_destination(store)  # nothing appeared meanwhile
        need(_directory_identity(staging) == identity, "staging directory changed")
        os.rename(staging, store)  # the commit point
    except BaseException:
        try:
            if _directory_identity(staging) == identity:  # never a replacement
                claude_store._remove_tree(staging)
        except OSError:
            pass  # a later restore names it in `abandoned_staging`
        raise
    try:
        claude_store._fsync_dir(store.parent)
    except OSError as exc:
        # Published: workers can run it, and a second restore would refuse.
        return dict(
            result,
            outcome="needs_inspection",
            published=True,
            reason="restored store is in place, but syncing its parent failed: " + str(exc),
        )
    return result


def _copy_slice(
    staging: Path,
    source: Path,
    record: dict[str, Any],
    entries: dict[str, dict[str, Any]],
) -> None:
    """Both modes validate the complete copy before deciding which history to publish."""
    root_fd = os.open(source / SLICE, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for relative, entry in entries.items():  # sorted: parents first
            target = staging / relative
            if entry["type"] == "dir":
                target.mkdir(mode=0o700)
            elif entry["type"] == "link":
                os.symlink(entry["target"], target)
            else:
                _copy(root_fd, entry, target)
    finally:
        os.close(root_fd)
    directories = [relative for relative, entry in entries.items() if entry["type"] == "dir"]
    for relative in reversed(directories):
        os.chmod(staging / relative, entries[relative]["mode"])
        if "/" in relative:  # immutable object and selection directories
            claude_store._fsync_dir(staging / relative)
    try:
        claude_store.check_slice(staging, record)
    except OSError as exc:
        raise StoreRefused("capture slice does not match its record: " + str(exc)) from None


def _baseline(staging: Path, record: dict[str, Any], now: float) -> dict[str, Any]:
    """Re-root only the verified private copy; never run a gate to replace missing evidence."""
    active = record["current"]
    hub, digest = record["hub_git_sha"], active["sha256"]
    need(
        not claude_store.quarantined(staging, hub, digest),
        "active CLI is quarantined for this release",
    )
    pair = claude_store.pair(staging, hub, digest)
    need(
        pair is not None and pair.get("version") == active["version"],
        "missing matching Hub/CLI pair evidence",
    )

    # Never reuse an archived identity, even on a second restore in the same second.
    retired = {active["id"]}
    target = record["rollback"]["target"]
    if target is not None:
        retired.add(target["id"])
    limit = record["boundary"]
    boundary = claude_store.check_boundary(
        dict(limit, unproven=sorted(retired.union(limit["unproven"])))
    )
    claude_store._write_json(staging / claude_store.BOUNDARY, boundary)
    identifier = claude_store.write_selection(
        staging,
        active,
        previous=None,
        reason="baseline",
        hub_git_sha=hub,
        now=now,
    )
    claude_store._point(staging, identifier)
    for old in retired:
        claude_store._remove_tree(staging / "selections" / old)
    if target is not None:
        # Not even a candidate: pruning would retain recent admissions. Quarantine is independent.
        previous = target["sha256"]
        claude_store._remove_tree(staging / "objects" / previous)
        (staging / "candidates" / (previous + ".json")).unlink()
        for path in list((staging / "pairs").iterdir()):
            if path.name.endswith("-" + previous + ".json"):
                path.unlink()
    return dict(
        mode="baseline",
        source_current=active["id"],
        source_rollback=record["rollback"]["disposition"],
        current=identifier,
        rollback="none",
        boundary=boundary,
        sha256=digest,
        version=active["version"],
    )


def _build(
    staging: Path,
    store: Path,
    record: dict[str, Any],
    *,
    post_check: claude_store.PostCheck,
    now: float,
    as_baseline: bool,
) -> dict[str, Any]:
    active = record["current"]
    if as_baseline:
        history = _baseline(staging, record, now)
    else:
        history = dict(
            current=active["id"],
            rollback=record["rollback"]["disposition"],
            boundary=record["boundary"],
        )
        claude_store._write_json(staging / claude_store.BOUNDARY, record["boundary"])
    executable = claude_store.stable_path(staging)
    need(
        os.path.realpath(executable) == str(claude_store.object_path(staging, active["sha256"])),
        "restored current selection does not resolve to its object",
    )
    need(
        post_check(executable, active["version"]),
        "restored Claude CLI fails the active release's post-check",
    )
    (staging / "results").mkdir(mode=0o700)
    result = claude_store._result(
        "restored",
        store=str(store),
        capture_id=record["capture_id"],
        hub_git_sha=record["hub_git_sha"],
        **history,
    )
    claude_store.save_result(staging, result, now=now)
    for name in claude_store._DIRS:
        claude_store._fsync_dir(staging / name)
    claude_store._fsync_dir(staging)
    return result
