"""Claude CLI store for host-profile Hub workers (ADR 0113); standard library only.

One read-only object per digest, immutable selections and one ``current``
pointer. Callers hold the deploy lock and inject the release gate, the
post-switch check, the clock and the manifest fetch, so every decision here is
deterministic and testable without a network or a CLI.

A switch is journaled in ``pending.json`` with the quarantine records that its
success or its revert must leave, so a crash at any point is completed or
reverted by ``recover`` with the same effect as an uninterrupted run.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import stat
import subprocess
import time
import urllib.request
from pathlib import Path
from typing import Any, Callable

SCHEMA = 1
MARKER = {"schema": SCHEMA, "component": "claude-cli-store"}
SOAK_SECONDS = 24 * 3600
# Nightly runs start minutes apart; last night's candidate must be eligible tonight.
JITTER_SECONDS = 3600
FRESH_CANDIDATE_SECONDS = 3 * 24 * 3600
KEPT_SELECTIONS = 4
KEPT_SELECTION_SECONDS = 7 * 24 * 3600
KEPT_ANCESTORS = 3
KEPT_RESULTS = 100
MANIFEST_BASE = "https://downloads.claude.ai/claude-code-releases"
PLATFORM = "linux-x64"
MAX_MANIFEST = 64 * 1024
GATE_TIMEOUT = 300
_HEX = re.compile(r"[0-9a-f]{64}")
_GIT = re.compile(r"[0-9a-f]{40}")
_VERSION = re.compile(r"([0-9]{1,4})\.([0-9]{1,4})\.([0-9]{1,6})")
_SELECTION = re.compile(r"[0-9]{8}T[0-9]{6}Z-[0-9a-f]{12}(?:-[0-9]{1,3})?")
_DIRS = ("objects", "candidates", "pairs", "quarantine", "selections", "results")

Gate = Callable[[Path, str, "Path | None"], dict[str, Any]]
PostCheck = Callable[[Path, str], bool]
Fetch = Callable[[str], bytes]

EXIT = {
    "restored": 0,
    "promoted": 0,
    "rolled_back": 0,
    "current": 0,
    "skipped": 0,
    "gate_failed": 1,
    "failed_rolled_back": 1,
    "needs_inspection": 2,
    "refused": 3,
}


class StoreRefused(Exception):
    """Nothing changed; exit code 3."""


class NeedsInspection(Exception):
    """The state cannot be decided; nothing more is changed (exit code 2)."""


def need(condition: object, message: str) -> None:
    if not condition:
        raise StoreRefused(message)


def version_key(version: str) -> tuple[int, int, int]:
    match = _VERSION.fullmatch(version)
    need(match is not None, "invalid version")
    assert match is not None
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def stable_path(store: Path) -> Path:
    return store / "current" / "claude"


def _stamp(now: float) -> str:
    return time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(now))


def _fsync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _write_json(path: Path, value: object) -> None:
    """Atomically replace one private JSON file."""
    temporary = path.with_name(path.name + ".tmp")
    if temporary.exists() or temporary.is_symlink():
        temporary.unlink()
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        json.dump(value, stream, sort_keys=True, indent=2)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)
    _fsync_dir(path.parent)


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError("duplicate JSON member")  # a reader could keep either one
    return value


def strict_json(data: str | bytes) -> Any:
    """Records are read one way: no duplicate members, no unbounded nesting."""
    try:
        return json.loads(data, object_pairs_hook=_unique)
    except RecursionError:
        raise ValueError("JSON nests too deeply") from None


def _read_json(path: Path) -> dict[str, Any]:
    info = path.lstat()
    need(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid(), "unsafe store record")
    value = strict_json(path.read_text(encoding="utf-8"))
    need(isinstance(value, dict), "invalid store record")
    return value


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _private_dir(path: Path, label: str) -> None:
    info = path.lstat()
    need(
        stat.S_ISDIR(info.st_mode)
        and info.st_uid == os.geteuid()
        and stat.S_IMODE(info.st_mode) & 0o022 == 0,
        "unsafe store directory: " + label,
    )


def check_store(store: Path) -> Path:
    """Read-only validation: a dedicated store, or an empty directory to initialize."""
    need(
        store.is_absolute() and str(store) == os.path.normpath(store),
        "store path must be canonical",
    )
    need(str(store.resolve()) == str(store), "store path must be canonical")
    _private_dir(store, "store")
    for parent in store.parents:
        info = parent.stat()
        need(
            info.st_uid in {0, os.geteuid()}
            and (not info.st_mode & 0o022 or info.st_mode & stat.S_ISVTX),
            "unsafe store ancestor",
        )
    marker = store / "store.json"
    if marker.exists() or marker.is_symlink():
        need(_read_json(marker) == MARKER, "directory is not a Claude CLI store")
        for name in _DIRS:
            if (store / name).exists() or (store / name).is_symlink():
                _private_dir(store / name, name)
    else:
        need(not any(store.iterdir()), "directory is not a Claude CLI store")
    return store


def open_store(store: Path) -> Path:
    """Validate the store and create its marker and fixed directories (under the lock)."""
    check_store(store)
    for name in _DIRS:
        path = store / name
        if not path.exists():
            path.mkdir(mode=0o700)
        _private_dir(path, name)
    if not (store / "store.json").exists():
        # The boundary comes first: a marked store without one is damaged (ADR 0130).
        _write_json(store / BOUNDARY, EMPTY_BOUNDARY)
        _write_json(store / "store.json", MARKER)
    return store


def object_path(store: Path, digest: str) -> Path:
    need(_HEX.fullmatch(digest) is not None, "invalid digest")
    return store / "objects" / digest / "claude"


def verify_object(store: Path, digest: str) -> Path:
    """The object must be a read-only regular file whose content has this digest."""
    path = safe_object(store, digest)
    need(sha256_file(path) == digest, "stored Claude CLI is corrupt")
    return path


def safe_object(store: Path, digest: str) -> Path:
    """Metadata only: a read-only regular file in a read-only directory, no hashing."""
    path = object_path(store, digest)
    try:
        info = path.lstat()
        parent = path.parent.lstat()
    except OSError:
        raise StoreRefused("stored Claude CLI is missing") from None
    need(
        stat.S_ISREG(info.st_mode)
        and stat.S_ISDIR(parent.st_mode)
        and info.st_uid == os.geteuid()
        and parent.st_uid == os.geteuid()
        and stat.S_IMODE(info.st_mode) == 0o555
        and stat.S_IMODE(parent.st_mode) == 0o555,
        "stored Claude CLI is unsafe",
    )
    return path


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        raise StoreRefused("manifest redirected")


def fetch_url(url: str) -> bytes:
    need(url.startswith(MANIFEST_BASE + "/"), "unexpected manifest origin")
    opener = urllib.request.build_opener(_NoRedirect())
    request = urllib.request.Request(url, headers={"User-Agent": "agents-projects-hub"})
    with opener.open(request, timeout=30) as response:
        data: bytes = response.read(MAX_MANIFEST + 1)
    need(len(data) <= MAX_MANIFEST, "manifest too large")
    return data


def publisher_entry(version: str, fetch: Fetch) -> dict[str, Any]:
    """Return the publisher's checksum and size for this platform and version."""
    version_key(version)
    url = MANIFEST_BASE + "/" + version + "/manifest.json"
    try:
        manifest = json.loads(fetch(url))
    except StoreRefused:
        raise
    except Exception:
        raise StoreRefused("publisher manifest unavailable") from None
    need(
        isinstance(manifest, dict) and manifest.get("version") == version,
        "manifest version mismatch",
    )
    entry = (manifest.get("platforms") or {}).get(PLATFORM)
    need(
        isinstance(entry, dict)
        and isinstance(entry.get("checksum"), str)
        and _HEX.fullmatch(entry["checksum"])
        and type(entry.get("size")) is int,
        "manifest has no entry for this platform",
    )
    return {"url": url, "sha256": entry["checksum"], "size": entry["size"]}


def _copy_in(store: Path, source: Path) -> tuple[Path, str, int]:
    """Copy one regular file into a private temporary file and hash the copy."""
    resolved = source.resolve(strict=True)
    info = resolved.stat()
    need(stat.S_ISREG(info.st_mode), "candidate is not a regular file")
    need(info.st_uid in {0, os.geteuid()} and not info.st_mode & 0o022, "unsafe candidate file")
    temporary = store / "objects" / (".incoming-%d" % os.getpid())
    if temporary.exists():
        temporary.unlink()
    digest = hashlib.sha256()
    size = 0
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with open(resolved, "rb") as reader, os.fdopen(fd, "wb") as writer:
        for block in iter(lambda: reader.read(1 << 20), b""):
            digest.update(block)
            size += len(block)
            writer.write(block)
        writer.flush()
        os.fsync(writer.fileno())
    return temporary, digest.hexdigest(), size


def _publish(store: Path, temporary: Path, digest: str) -> None:
    target = object_path(store, digest)
    if target.exists() or target.is_symlink():
        os.unlink(temporary)
        verify_object(store, digest)
        return
    directory = target.parent
    if directory.exists():
        need(directory.is_dir() and not any(directory.iterdir()), "unexpected object directory")
        os.chmod(directory, 0o700)
    else:
        directory.mkdir(mode=0o700)
    os.chmod(temporary, 0o555)
    os.rename(temporary, target)
    os.chmod(directory, 0o555)
    _fsync_dir(directory)
    _fsync_dir(directory.parent)


def _admitted(store: Path, digest: str, version: str) -> dict[str, Any] | None:
    path = store / "candidates" / (digest + ".json")
    if not path.exists():
        return None
    receipt = _read_json(path)
    need(
        receipt.get("sha256") == digest and receipt.get("version") == version,
        "digest admitted under another version",
    )
    verify_object(store, digest)
    return receipt


def admit(
    store: Path, source: Path, version: str, *, now: float, fetch: Fetch = fetch_url
) -> dict[str, Any]:
    """Admit a host-installed candidate only when it matches the publisher manifest."""
    version_key(version)
    temporary, digest, size = _copy_in(store, source)
    try:
        entry = publisher_entry(version, fetch)
        need(
            entry["sha256"] == digest and entry["size"] == size,
            "candidate does not match manifest",
        )
        existing = _admitted(store, digest, version)
    except BaseException:
        os.unlink(temporary)
        raise
    if existing is not None:
        os.unlink(temporary)
        return existing  # the admission time never restarts
    _publish(store, temporary, digest)
    receipt = {
        "schema": SCHEMA,
        "version": version,
        "sha256": digest,
        "size": size,
        "source": "publisher-manifest",
        "manifest_url": entry["url"],
        "admitted_at": int(now),
    }
    _write_json(store / "candidates" / (digest + ".json"), receipt)
    return receipt


def seed(store: Path, source: Path, version: str, origin: str, *, now: float) -> dict[str, Any]:
    """Admit the binary sealed in the active release; it is what production runs today."""
    version_key(version)
    temporary, digest, size = _copy_in(store, source)
    try:
        existing = _admitted(store, digest, version)
    except BaseException:
        os.unlink(temporary)
        raise
    if existing is not None:
        os.unlink(temporary)
        return existing
    _publish(store, temporary, digest)
    receipt = {
        "schema": SCHEMA,
        "version": version,
        "sha256": digest,
        "size": size,
        "source": "sealed-release:" + origin,
        "admitted_at": int(now),
    }
    _write_json(store / "candidates" / (digest + ".json"), receipt)
    return receipt


# ---------------------------------------------------------------------------
# Selections and the current pointer


def selection(store: Path, identifier: str) -> dict[str, Any]:
    need(_SELECTION.fullmatch(identifier) is not None, "invalid selection id")
    directory = store / "selections" / identifier
    info = directory.lstat()
    need(stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid(), "unsafe selection directory")
    record = _read_json(directory / "selection.json")
    digest = record.get("sha256")
    need(
        record.get("id") == identifier
        and isinstance(digest, str)
        and _HEX.fullmatch(digest)
        and isinstance(record.get("version"), str)
        and _VERSION.fullmatch(record["version"])
        and (record.get("previous") is None or _SELECTION.fullmatch(str(record["previous"])))
        and type(record.get("selected_at")) is int,
        "invalid selection record",
    )
    link = directory / "claude"
    need(
        link.is_symlink() and os.readlink(link) == "../../objects/" + digest + "/claude",
        "selection link mismatch",
    )
    return record


def current_id(store: Path) -> str | None:
    pointer = store / "current"
    if not pointer.exists() and not pointer.is_symlink():
        return None
    need(pointer.is_symlink(), "current is not a link")
    target = os.readlink(pointer)
    need(target.startswith("selections/"), "current points outside selections")
    return target.removeprefix("selections/")


def current(store: Path) -> dict[str, Any] | None:
    identifier = current_id(store)
    return None if identifier is None else selection(store, identifier)


# ---------------------------------------------------------------------------
# Restore boundary (ADR 0130)

BOUNDARY = "boundary.json"
EMPTY_BOUNDARY = {"schema": 1, "captures": [], "unproven": []}
MAX_BOUNDARY = 1000
_CAPTURE_ID = re.compile(r"[0-9a-f]{32}")


def check_boundary(value: object) -> dict[str, Any]:
    """Exactly ``{schema, captures, unproven}``: restores oldest first, sorted unique IDs."""
    need(
        isinstance(value, dict)
        and set(value) == {"schema", "captures", "unproven"}
        and type(value["schema"]) is int
        and value["schema"] == 1,
        "invalid restore boundary",
    )
    assert isinstance(value, dict)
    captures, unproven = value["captures"], value["unproven"]
    need(
        isinstance(captures, list)
        and len(captures) <= MAX_BOUNDARY
        and all(isinstance(c, str) and _CAPTURE_ID.fullmatch(c) for c in captures)
        and len(set(captures)) == len(captures)
        and isinstance(unproven, list)
        and len(unproven) <= MAX_BOUNDARY
        and all(isinstance(i, str) and _SELECTION.fullmatch(i) for i in unproven)
        and unproven == sorted(set(unproven)),
        "invalid restore boundary",
    )
    return value


def boundary(store: Path) -> dict[str, Any]:
    """Every initialized store has one; a missing record is damage, not an empty boundary."""
    try:
        return check_boundary(_read_json(store / BOUNDARY))
    except (OSError, ValueError):
        raise StoreRefused("restore boundary is missing or unreadable") from None


def restore_boundary(
    inherited: dict[str, Any], capture_id: str, selections: list[dict[str, Any]]
) -> dict[str, Any]:
    """The boundary a restore of these captured selections writes; it never narrows."""
    ids = {record["id"] for record in selections}
    own = {
        record["previous"]
        for record in selections
        if record.get("previous") is not None and record["previous"] not in ids
    }
    unproven = sorted(set(inherited["unproven"]) | own)
    need(not ids & set(unproven), "a captured selection is beyond the restore boundary")
    return check_boundary(
        {"schema": 1, "captures": [*inherited["captures"], capture_id], "unproven": unproven}
    )


def write_selection(
    store: Path,
    candidate: dict[str, Any],
    *,
    previous: str | None,
    reason: str,
    hub_git_sha: str,
    now: float,
) -> str:
    """``previous`` is the rollback target, not merely the last switch."""
    digest = candidate["sha256"]
    verify_object(store, digest)
    # An ID beyond the restore boundary is never reused: a `previous` naming it
    # must not come to mean another selection.
    banned = set(boundary(store)["unproven"])
    base = _stamp(now) + "-" + digest[:12]
    for identifier in (base, *(base + "-" + str(index) for index in range(1, 1000))):
        if identifier not in banned and not (store / "selections" / identifier).exists():
            break
    else:
        raise StoreRefused("no free selection ID")
    directory = store / "selections" / identifier
    staging = store / "selections" / ("." + identifier)
    if staging.exists():
        _remove_tree(staging)
    staging.mkdir(mode=0o700)
    record = {
        "schema": SCHEMA,
        "id": identifier,
        "component": "claude",
        "version": candidate["version"],
        "sha256": digest,
        "previous": previous,
        "reason": reason,
        "hub_git_sha": hub_git_sha,
        "selected_at": int(now),
    }
    _write_json(staging / "selection.json", record)
    os.symlink("../../objects/" + digest + "/claude", staging / "claude")
    os.chmod(staging / "selection.json", 0o444)
    _fsync_dir(staging)
    os.rename(staging, directory)
    os.chmod(directory, 0o555)
    _fsync_dir(directory.parent)
    return identifier


def _point(store: Path, identifier: str) -> None:
    temporary = store / ".current.tmp"
    if temporary.exists() or temporary.is_symlink():
        temporary.unlink()
    os.symlink("selections/" + identifier, temporary)
    os.replace(temporary, store / "current")
    _fsync_dir(store)


def _pending(store: Path) -> dict[str, Any] | None:
    path = store / "pending.json"
    if not path.exists() and not path.is_symlink():
        return None
    try:
        pending = _read_json(path)
        need(
            pending.get("phase") in {"switching", "reverting"}
            and pending.get("outcome") in {None, "success", "revert", "none"}
            and _SELECTION.fullmatch(str(pending.get("to")))
            and (pending.get("from") is None or _SELECTION.fullmatch(str(pending["from"])))
            and _GIT.fullmatch(str(pending.get("hub_git_sha")))
            and all(
                isinstance(pending.get(key), list)
                and all(isinstance(d, str) and _HEX.fullmatch(d) for d in pending[key])
                for key in ("on_success", "on_revert")
            ),
            "invalid pending switch",
        )
    except (OSError, ValueError, StoreRefused) as exc:
        raise NeedsInspection("unfinished switch record is unreadable: " + str(exc)) from None
    return pending


def first_switch_pending(store: Path) -> bool:
    """An unfinished first switch: workers still run the release's own CLI."""
    pending = _pending(store)
    return pending is not None and pending["from"] is None


def switch(
    store: Path,
    identifier: str,
    *,
    hub_git_sha: str,
    now: float,
    on_success: tuple[str, ...] = (),
    on_revert: tuple[str, ...] = (),
) -> None:
    """Journal the switch and its quarantine effects, then move ``current`` once."""
    selection(store, identifier)
    need(_pending(store) is None, "an unfinished switch exists")
    _write_json(
        store / "pending.json",
        {
            "phase": "switching",
            "from": current_id(store),
            "to": identifier,
            "hub_git_sha": hub_git_sha,
            "on_success": list(on_success),
            "on_revert": list(on_revert),
            "at": int(now),
        },
    )
    _point(store, identifier)


def _revert(store: Path, pending: dict[str, Any]) -> None:
    _write_json(store / "pending.json", dict(pending, phase="reverting"))
    _point(store, pending["from"])


def _finish(store: Path, pending: dict[str, Any], outcome: str | None, *, now: float) -> None:
    """Commit the outcome, leave its quarantine records, then close the transaction.

    Once the outcome is committed, recovery only replays its effects.
    """
    outcome = outcome or "none"
    if pending.get("outcome") != outcome:
        pending = dict(pending, outcome=outcome)
        _write_json(store / "pending.json", pending)
    digests = {"success": pending["on_success"], "revert": pending["on_revert"]}.get(outcome, [])
    for digest in digests:
        _record(
            store,
            "quarantine",
            pending["hub_git_sha"],
            digest,
            {
                "schema": SCHEMA,
                "failure": "abandoned_by_switch",
                "outcome": outcome,
                "at": int(now),
            },
        )
    (store / "pending.json").unlink()
    _fsync_dir(store)


def recover(store: Path, post_check: PostCheck, *, now: float) -> str | None:
    """Complete or revert an unfinished switch before anything else."""
    pending = _pending(store)
    if pending is None:
        return None
    if pending.get("outcome") is not None:
        _finish(store, pending, pending["outcome"], now=now)
        return "switch_closed"
    source, target = pending["from"], pending["to"]
    try:
        active = current_id(store)
    except StoreRefused as exc:
        raise NeedsInspection(str(exc)) from None
    if source is None and active is None:
        _finish(store, pending, None, now=now)  # the first pointer was never written
        return "switch_not_started"
    if active == target and pending["phase"] == "reverting" and source is not None:
        _point(store, source)  # the revert was journaled but the pointer had not moved
        active = source
    if active == target and pending["phase"] == "switching":
        if _checked(store, target, post_check):
            _finish(store, pending, "success", now=now)
            return "switch_completed"
        if source is None:
            raise NeedsInspection("unfinished first switch failed its check")
        _revert(store, pending)
        active = source
        pending = dict(pending, phase="reverting")
    if active == source and source is not None:
        if not _checked(store, source, post_check):
            raise NeedsInspection("the selection before the unfinished switch fails its check")
        # A switch that never moved the pointer leaves no quarantine.
        reverted = pending["phase"] == "reverting"
        _finish(store, pending, "revert" if reverted else None, now=now)
        return "switch_reverted" if reverted else "switch_not_started"
    raise NeedsInspection("current matches neither side of the unfinished switch")


def _checked(store: Path, identifier: str, post_check: PostCheck) -> bool:
    try:
        record = selection(store, identifier)
        path = stable_path(store)
        return os.path.realpath(path) == str(verify_object(store, record["sha256"])) and post_check(
            path, record["version"]
        )
    except (OSError, ValueError, StoreRefused):
        return False


# ---------------------------------------------------------------------------
# Pair evidence, quarantine and candidates


def _pair_name(hub_git_sha: str, digest: str) -> str:
    need(_GIT.fullmatch(hub_git_sha) is not None, "invalid Hub revision")
    need(_HEX.fullmatch(digest) is not None, "invalid digest")
    return hub_git_sha + "-" + digest + ".json"


def pair(store: Path, hub_git_sha: str, digest: str) -> dict[str, Any] | None:
    path = store / "pairs" / _pair_name(hub_git_sha, digest)
    if not path.exists():
        return None
    record = _read_json(path)
    need(
        record.get("hub_git_sha") == hub_git_sha
        and record.get("sha256") == digest
        and record.get("passed") is True,
        "invalid pair evidence",
    )
    return record


def has_pair(store: Path, hub_git_sha: str, digest: str) -> bool:
    return pair(store, hub_git_sha, digest) is not None


def _quarantine_verdict(
    store: Path, hub_git_sha: str, digest: str, *, after: str | None
) -> bool | None:
    """True or False for a readable verdict; None for a damaged record."""
    path = store / "quarantine" / _pair_name(hub_git_sha, digest)
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    except OSError:
        return None  # a lookup that failed is no evidence of absence
    try:
        record = _read_json(path)
    except (OSError, ValueError, StoreRefused):
        return None
    if "scope" not in record:
        return True if _release_wide(record, hub_git_sha, digest) else None
    if record["scope"] != "predecessor":
        return None
    previous = record.get("previous_sha256")
    if not isinstance(previous, str) or _HEX.fullmatch(previous) is None:
        return None
    return previous == after


def _release_wide(record: dict[str, Any], hub_git_sha: str, digest: str) -> bool:
    """Only the two writers of unscoped records: an abandoned switch, an ADR 0113 gate."""
    if record.get("failure") == "abandoned_by_switch":
        return record.get("outcome") in ("success", "revert")
    failure = record.get("failure")
    # An ADR 0129 verdict that lost its scope still carries its baseline run.
    return (
        "baseline" not in record
        and "confirmation" not in record
        and record.get("passed") is False
        and isinstance(failure, str)
        and bool(failure)
        and record.get("hub_git_sha") == hub_git_sha
        and record.get("sha256") == digest
    )


def quarantined(store: Path, hub_git_sha: str, digest: str, *, after: str | None = None) -> bool:
    """Whether this release refuses the CLI when it would follow ``after``.

    A gate verdict binds only the predecessor it was measured against (ADR 0129);
    an unscoped record of an abandoned switch or a failed ADR 0113 gate refuses
    for the release. Any other shape is damaged: it is not evidence that the
    refusal is absent, so it refuses, but it is no verdict for ``prune`` to
    delete a build on.
    """
    return _quarantine_verdict(store, hub_git_sha, digest, after=after) is not False


MAX_LISTED_DAMAGE = 20


def damaged_quarantine(store: Path) -> dict[str, Any]:
    """Records that refuse a release without a readable verdict; repair is an owner decision."""
    names = []
    for path in sorted((store / "quarantine").glob("*.json")):
        release, _, digest = path.name.removesuffix(".json").partition("-")
        try:
            damaged = _quarantine_verdict(store, release, digest, after=None) is None
        except StoreRefused:
            damaged = True  # an unparsable name
        if damaged:
            names.append(path.name)
    return {"count": len(names), "names": names[:MAX_LISTED_DAMAGE]}


def _record(store: Path, kind: str, hub_git_sha: str, digest: str, value: dict[str, Any]) -> None:
    _write_json(store / kind / _pair_name(hub_git_sha, digest), value)


# Failures that say nothing about the candidate: the run did not finish, or the
# predecessor could not write the session the candidate was to resume.
_NO_VERDICT = frozenset({"gate_timeout", "previous_session_failed", "previous_session_invalid"})
_REVERSE = "reverse_resume_"


def _outcome(report: dict[str, Any]) -> dict[str, Any]:
    return {
        "passed": report.get("passed") is True,
        "failure": report.get("failure"),
        "checks": report.get("checks"),
    }


def run_pair_gate(
    store: Path,
    gate: Gate,
    hub_git_sha: str,
    candidate: dict[str, Any],
    previous: dict[str, Any] | None,
    *,
    now: float,
    reverse: bool = True,
) -> dict[str, Any]:
    """Run the release gate for the pair and record its verdict (ADR 0129).

    ``previous`` wrote the session the candidate must resume. When the
    candidate fails, the predecessor runs the same scenarios against itself and
    the candidate runs once more: the pair is quarantined for that predecessor
    only when the baseline passes and the candidate fails the same way twice.
    Anything else is inconclusive and records nothing, so a later run tries
    again. ``reverse=False`` (rollback) accepts a candidate that passed every
    forward scenario; the predecessor need not reopen what the candidate writes.
    A gate that could not run raises ``StoreRefused``.
    """
    writer = (
        previous if previous is not None and previous["sha256"] != candidate["sha256"] else None
    )
    after = None if writer is None else writer["sha256"]
    need(
        not quarantined(store, hub_git_sha, candidate["sha256"], after=after),
        "Claude CLI pair is quarantined for this release",
    )
    path = verify_object(store, candidate["sha256"])
    writer_path = None if writer is None else verify_object(store, writer["sha256"])
    report = gate(path, candidate["version"], writer_path)
    summary = {
        "schema": SCHEMA,
        "hub_git_sha": hub_git_sha,
        "sha256": candidate["sha256"],
        "version": candidate["version"],
        "previous_sha256": after,
        "gate_version": report.get("gate_version"),
        **_outcome(report),
        "at": int(now),
    }
    failure = summary["failure"]
    if summary["passed"]:
        _record(store, "pairs", hub_git_sha, candidate["sha256"], summary)
        return summary
    if not reverse and writer is not None and str(failure).startswith(_REVERSE):
        # Not evidence for a promotion, so nothing is recorded.
        return dict(summary, passed=True, forward_only=True)
    if writer is not None and writer_path is not None and failure not in _NO_VERDICT:
        summary["baseline"] = _outcome(gate(writer_path, writer["version"], writer_path))
        if summary["baseline"]["passed"]:
            summary["confirmation"] = _outcome(gate(path, candidate["version"], writer_path))
            if summary["confirmation"]["failure"] == failure:
                summary["scope"] = "predecessor"
                _record(store, "quarantine", hub_git_sha, candidate["sha256"], summary)
                return summary
    # A self pair has no baseline to differ from; a flaky result is no verdict.
    summary["inconclusive"] = True
    return summary


def _transition_verified(
    store: Path, hub_git_sha: str, candidate: dict[str, Any], writer: dict[str, Any]
) -> bool:
    """Cached evidence counts only for the same writer→reader digests."""
    record = pair(store, hub_git_sha, candidate["sha256"])
    expected = None if writer["sha256"] == candidate["sha256"] else writer["sha256"]
    return record is not None and record.get("previous_sha256") == expected


def _rollback_verified(
    store: Path, hub_git_sha: str, target: dict[str, Any], active: dict[str, Any]
) -> bool:
    """This release promoted ``active`` from ``target`` with the reverse legs."""
    record = pair(store, hub_git_sha, active["sha256"])
    return (
        record is not None
        and record.get("previous_sha256") == target["sha256"]
        and isinstance(record.get("checks"), list)
        and "resume_reverse" in record["checks"]
        and has_pair(store, hub_git_sha, target["sha256"])
    )


def ensure_pair(store: Path, gate: Gate, hub_git_sha: str, *, now: float) -> dict[str, Any]:
    """Require gate evidence for a Hub release and the active CLI (deploy paths)."""
    need(_pending(store) is None, "an unfinished Claude CLI switch exists")
    active = current(store)
    need(active is not None, "Claude CLI store has no active selection")
    assert active is not None
    need(
        not quarantined(store, hub_git_sha, active["sha256"]),
        "release failed the gate for the active Claude CLI",
    )
    path = verify_object(store, active["sha256"])
    need(
        os.path.realpath(stable_path(store)) == str(path),
        "the worker path does not resolve to the active Claude CLI",
    )
    if has_pair(store, hub_git_sha, active["sha256"]):
        return active
    result = run_pair_gate(store, gate, hub_git_sha, active, None, now=now)
    need(
        result["passed"],
        "release failed the gate for the active Claude CLI: " + str(result["failure"])[:64],
    )
    return active


def candidates(store: Path) -> list[dict[str, Any]]:
    result = []
    for path in sorted((store / "candidates").glob("*.json")):
        record = _read_json(path)
        if (
            isinstance(record.get("sha256"), str)
            and path.name == record["sha256"] + ".json"
            and isinstance(record.get("version"), str)
            and _VERSION.fullmatch(record["version"])
            and type(record.get("admitted_at")) is int
            and object_path(store, record["sha256"]).is_file()
        ):
            result.append(record)
    return sorted(result, key=lambda item: version_key(item["version"]), reverse=True)


def eligible_at(record: dict[str, Any]) -> int:
    return int(record["admitted_at"]) + SOAK_SECONDS - JITTER_SECONDS


# ---------------------------------------------------------------------------
# Operations


def _result(outcome: str, **extra: Any) -> dict[str, Any]:
    return {"component": "claude", "outcome": outcome, **extra}


def _brief(record: dict[str, Any] | None) -> dict[str, Any] | None:
    if record is None:
        return None
    return {key: record.get(key) for key in ("id", "version", "sha256", "reason", "selected_at")}


def promote(
    store: Path,
    *,
    hub_git_sha: str,
    gate: Gate,
    post_check: PostCheck,
    now: Callable[[], float],
    window_open: Callable[[], bool],
) -> dict[str, Any]:
    """Promote the newest candidate that soaked and passed the gate for this release."""
    note = recover(store, post_check, now=now())
    active = current(store)
    need(active is not None, "Claude CLI store has no active selection")
    assert active is not None
    newer = [
        c for c in candidates(store) if version_key(c["version"]) > version_key(active["version"])
    ]
    usable = [
        c for c in newer if not quarantined(store, hub_git_sha, c["sha256"], after=active["sha256"])
    ]
    ready = [c for c in usable if eligible_at(c) <= now()]
    rejected: list[dict[str, Any]] = []
    for candidate in ready:
        if not _transition_verified(store, hub_git_sha, candidate, active):
            gated = run_pair_gate(store, gate, hub_git_sha, candidate, active, now=now())
            failed = {"version": candidate["version"], "failure": gated["failure"]}
            if gated.get("inconclusive"):
                # No verdict and no switch; a later run tries this candidate again.
                return _result(
                    "skipped",
                    active=_brief(active),
                    reason="gate_inconclusive",
                    inconclusive=[failed],
                    rejected=rejected,
                    recovered=note,
                )
            if not gated["passed"]:
                rejected.append(failed)
                continue
        identifier = write_selection(
            store,
            candidate,
            previous=active["id"],
            reason="promote",
            hub_git_sha=hub_git_sha,
            now=now(),
        )
        if not window_open():  # at the commit boundary; the unused selection is pruned later
            return _result(
                "skipped",
                active=_brief(active),
                reason="window_closed",
                rejected=rejected,
                recovered=note,
            )
        switch(
            store, identifier, hub_git_sha=hub_git_sha, now=now(), on_revert=(candidate["sha256"],)
        )
        pending = _pending(store)
        assert pending is not None
        if _checked(store, identifier, post_check):
            _finish(store, pending, "success", now=now())
            prune(store, now=now())
            return _result(
                "promoted",
                active=_brief(selection(store, identifier)),
                previous=_brief(active),
                rejected=rejected,
                recovered=note,
            )
        _revert(store, pending)
        pending = dict(pending, phase="reverting")
        if _checked(store, active["id"], post_check):
            _finish(store, pending, "revert", now=now())
            return _result(
                "failed_rolled_back",
                active=_brief(active),
                failed=candidate["version"],
                rejected=rejected,
                recovered=note,
            )
        raise NeedsInspection("post-check failed for the candidate and for the previous selection")
    prune(store, now=now())
    if rejected:
        return _result("gate_failed", active=_brief(active), rejected=rejected, recovered=note)
    soaking = [c for c in usable if eligible_at(c) > now()]
    if soaking:
        return _result(
            "skipped",
            active=_brief(active),
            reason="soaking",
            next_version=soaking[0]["version"],
            eligible_at=min(eligible_at(c) for c in soaking),
            recovered=note,
        )
    return _result("current", active=_brief(active), recovered=note)


def rollback(
    store: Path, *, hub_git_sha: str, gate: Gate, post_check: PostCheck, now: float
) -> dict[str, Any]:
    """Return to the rollback target; quarantine the build that is left."""
    note = recover(store, post_check, now=now)
    active = current(store)
    need(active is not None, "Claude CLI store has no active selection")
    assert active is not None
    need(active.get("previous") is not None, "no previous selection")
    # Before any lookup: a selection of that name proves nothing (ADR 0130).
    need(
        active["previous"] not in boundary(store)["unproven"],
        "previous selection is beyond the restore boundary",
    )
    target = selection(store, active["previous"])
    need(target["sha256"] != active["sha256"], "previous selection has the same CLI")
    need(
        not quarantined(store, hub_git_sha, target["sha256"], after=active["sha256"]),
        "previous Claude CLI is quarantined for the active release",
    )
    # Sessions written by the abandoned CLI must resume under the target. The
    # promotion that left the target already proved that in its reverse legs.
    if not _rollback_verified(store, hub_git_sha, target, active) and not _transition_verified(
        store, hub_git_sha, target, active
    ):
        gated = run_pair_gate(store, gate, hub_git_sha, target, active, now=now, reverse=False)
        need(
            gated["passed"],
            "previous Claude CLI fails the gate for the active release"
            + (" (inconclusive)" if gated.get("inconclusive") else ""),
        )
    identifier = write_selection(
        store,
        target,
        previous=target.get("previous"),
        reason="rollback",
        hub_git_sha=hub_git_sha,
        now=now,
    )
    switch(store, identifier, hub_git_sha=hub_git_sha, now=now, on_success=(active["sha256"],))
    pending = _pending(store)
    assert pending is not None
    if _checked(store, identifier, post_check):
        _finish(store, pending, "success", now=now)
        return _result(
            "rolled_back",
            active=_brief(selection(store, identifier)),
            previous=_brief(active),
            recovered=note,
        )
    _revert(store, pending)
    pending = dict(pending, phase="reverting")
    if _checked(store, active["id"], post_check):
        _finish(store, pending, "revert", now=now)
        return _result("failed_rolled_back", active=_brief(active), recovered=note)
    raise NeedsInspection("post-check failed for both selections")


def first_selection(
    store: Path, candidate: dict[str, Any], *, hub_git_sha: str, post_check: PostCheck, now: float
) -> dict[str, Any]:
    """Point an empty store at the seeded build (migration)."""
    need(current_id(store) is None, "store already has a selection")
    identifier = write_selection(
        store, candidate, previous=None, reason="seed", hub_git_sha=hub_git_sha, now=now
    )
    switch(store, identifier, hub_git_sha=hub_git_sha, now=now)
    pending = _pending(store)
    assert pending is not None
    if not _checked(store, identifier, post_check):
        raise NeedsInspection("seeded selection failed its check")
    _finish(store, pending, "success", now=now)
    return selection(store, identifier)


def status(store: Path, *, hub_git_sha: str | None, now: float) -> dict[str, Any]:
    """Read-only view for the host tool, backup and monitor."""
    check_store(store)
    if not (store / "store.json").exists():
        return _result("refused", store=str(store), reason="store is not initialized")
    active = current(store)
    try:
        limit: dict[str, Any] | str = boundary(store)
    except StoreRefused:
        limit = "damaged"  # status stays diagnostic; writers refuse
    target = None if active is None else active.get("previous")
    if target is None:
        reach = "none"
    elif isinstance(limit, str):
        reach = "unknown"
    elif target in limit["unproven"]:
        reach = "boundary"
    elif _absent(store / "selections" / target):
        reach = "missing"
    else:
        reach = "present"
    previous = selection(store, target) if reach == "present" else None
    listed = []
    for record in candidates(store):
        refused = hub_git_sha is not None and quarantined(
            store,
            hub_git_sha,
            record["sha256"],
            after=None if active is None else active["sha256"],
        )
        if active is not None and record["sha256"] == active["sha256"]:
            state = "active"
        elif active is not None and version_key(record["version"]) <= version_key(
            active["version"]
        ):
            state = "older"
        elif refused:
            state = "quarantined"
        else:
            state = "eligible" if eligible_at(record) <= now else "soaking"
        listed.append(
            {
                "version": record["version"],
                "sha256": record["sha256"],
                "admitted_at": record["admitted_at"],
                "eligible_at": eligible_at(record),
                "source": record.get("source"),
                "state": state,
                "quarantined": refused,
            }
        )
    pending = (store / "pending.json").exists() or (store / "pending.json").is_symlink()
    return _result(
        "needs_inspection" if pending else ("current" if active else "refused"),
        store=str(store),
        executable=str(stable_path(store)),
        selection=None if active is None else str(store / "selections" / active["id"]),
        active=_brief(active),
        previous=_brief(previous),
        # `present` names a selection, not a rollback that will succeed.
        rollback={"previous": target, "state": reach},
        boundary=limit,
        damaged_quarantine=damaged_quarantine(store),
        pending=pending,
        pair_verified=(
            None
            if active is None or hub_git_sha is None
            else not quarantined(store, hub_git_sha, active["sha256"])
            and has_pair(store, hub_git_sha, active["sha256"])
        ),
        candidates=listed,
    )


def _remove_tree(path: Path) -> None:
    for item in (path, *path.rglob("*")):
        if item.is_dir() and not item.is_symlink():
            os.chmod(item, 0o700)
    shutil.rmtree(path)


def prune(store: Path, *, now: float) -> list[str]:
    """Delete objects that no kept selection or usable candidate references."""
    active = current(store)
    selections_dir = store / "selections"
    records = []
    for directory in selections_dir.iterdir():
        if directory.name.startswith("."):
            continue
        try:
            records.append(selection(store, directory.name))
        except (OSError, ValueError, StoreRefused):
            continue
    records.sort(key=lambda r: (r.get("selected_at", 0), r["id"]), reverse=True)
    kept_ids = {r["id"] for r in records[:KEPT_SELECTIONS]} | {
        r["id"] for r in records if now - int(r.get("selected_at", 0)) < KEPT_SELECTION_SECONDS
    }
    ancestor = active
    for _ in range(KEPT_ANCESTORS + 1):
        if ancestor is None:
            break
        kept_ids.add(ancestor["id"])
        try:
            ancestor = selection(store, ancestor["previous"]) if ancestor.get("previous") else None
        except (OSError, ValueError, StoreRefused):
            ancestor = None
    kept = {r["sha256"] for r in records if r["id"] in kept_ids}
    revoked = set()
    for path in (store / "quarantine").glob("*.json"):
        release, _, digest = path.name.removesuffix(".json").partition("-")
        try:
            # A verdict against another predecessor leaves the candidate to the active
            # one, and a damaged record is no verdict to delete a build on.
            if _quarantine_verdict(
                store, release, digest, after=None if active is None else active["sha256"]
            ):
                revoked.add(digest)
        except StoreRefused:
            continue  # an unparsable name is no verdict either
    for record in candidates(store):
        newer = active is not None and version_key(record["version"]) > version_key(
            active["version"]
        )
        if now - record["admitted_at"] < FRESH_CANDIDATE_SECONDS or (
            newer and record["sha256"] not in revoked
        ):
            kept.add(record["sha256"])
    removed = []
    for record in records:
        if record["id"] not in kept_ids and record["sha256"] not in kept:
            _remove_tree(selections_dir / record["id"])
    for directory in (store / "objects").iterdir():
        if directory.name.startswith(".") or directory.name in kept:
            continue
        if _HEX.fullmatch(directory.name) and directory.is_dir() and not directory.is_symlink():
            _remove_tree(directory)
            removed.append(directory.name)
            receipt = store / "candidates" / (directory.name + ".json")
            if receipt.exists():
                receipt.unlink()
            for evidence in (store / "pairs").glob("*-" + directory.name + ".json"):
                evidence.unlink()
    results = sorted((store / "results").glob("*.json"))
    for old in results[:-KEPT_RESULTS]:
        old.unlink()
    return removed


def save_result(store: Path, result: dict[str, Any], *, now: float) -> Path:
    base = _stamp(now)
    path = store / "results" / (base + ".json")
    index = 1
    while path.exists():
        path = store / "results" / ("%s-%d.json" % (base, index))
        index += 1
    _write_json(path, result)
    return path


# ---------------------------------------------------------------------------
# Archive capture (ADR 0130)

CAPTURE_SCHEMA = 1
CAPTURE_KIND = "hub-claude-store-capture"
# A target for the work under the deploy lock; a stalled filesystem call can
# still exceed it, so it is measured and reported, not promised.
CAPTURE_DEADLINE = 10.0
MAX_CAPTURE_RECORDS = 10_000
# Quarantine scope rule 2: new verdicts bind only their predecessor (ADR 0129).
RULES = {"store": SCHEMA, "quarantine_scope": 2}
_SLICE = "store"
_CAPTURE_RECORD = "capture.json"


def _device(path: Path) -> int:
    return path.lstat().st_dev


def _canonical(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def _absent(path: Path) -> bool:
    """Only a missing entry is absence; any other lookup error propagates."""
    try:
        path.lstat()
    except FileNotFoundError:
        return True
    return False


def _safe_ancestors(path: Path, label: str) -> None:
    for parent in path.parents:
        info = parent.stat()
        need(
            info.st_uid in {0, os.geteuid()}
            and (not info.st_mode & 0o022 or info.st_mode & stat.S_ISVTX),
            "unsafe " + label + " ancestor",
        )


def _identity(path: Path) -> tuple[int, int]:
    info = path.lstat()
    need(stat.S_ISDIR(info.st_mode), "capture directory changed")
    return info.st_dev, info.st_ino


def check_slice_target(store: Path, into: Path) -> tuple[int, int]:
    """The caller's capture directory: canonical, private, empty, beside the store.

    Returns its identity; cleanup acts only on that directory.
    """
    need(
        into.is_absolute()
        and str(into) == os.path.normpath(into)
        and str(into.resolve()) == str(into),
        "capture directory must be canonical",
    )
    _safe_ancestors(into, "capture directory")
    info = into.lstat()
    need(
        stat.S_ISDIR(info.st_mode)
        and info.st_uid == os.geteuid()
        and stat.S_IMODE(info.st_mode) == 0o700,
        "capture directory must be owned and mode 0700",
    )
    need(into != store and store not in into.parents, "capture directory must be outside the store")
    need(_device(into) == _device(store), "capture directory must be on the store's filesystem")
    need(next(into.iterdir(), None) is None, "capture directory must be empty")
    return info.st_dev, info.st_ino


def _record_names(
    directory: Path, suffix: str, step: Callable[[], None], budget: list[int]
) -> list[str]:
    """Bounded, fail-closed listing of published ``*.json`` records."""
    names = []
    with os.scandir(directory) as entries:
        for entry in entries:
            step()
            if entry.name.endswith(suffix) and not entry.name.startswith("."):
                budget[0] -= 1
                need(budget[0] >= 0, "too many store records to capture")
                names.append(entry.name)
    return sorted(names)


def capture_slice(
    store: Path, into: Path, *, hub_git_sha: str, now: float, deadline: float
) -> dict[str, Any]:
    """Phase 1, under the deploy lock: freeze what the capture proves and link it.

    Nothing is hashed here; phase 2 hashes the slice. Regular files become
    hard links: Hub never writes, truncates or chmods a published file and
    replaces every record by a new inode, so the linked bytes stay fixed after
    the lock is released. Nothing later reads the live store again. The caller
    removes a partial slice after releasing the lock.
    """

    def step() -> None:
        need(time.monotonic() < deadline, "capture exceeded its work deadline")

    step()
    need(_GIT.fullmatch(hub_git_sha) is not None, "invalid Hub revision")
    check_store(store)
    need(not _absent(store / "store.json"), "store is not initialized")
    need(_absent(store / "pending.json"), "an unfinished switch exists")
    active = current(store)
    need(active is not None, "Claude CLI store has no active selection")
    assert active is not None
    safe_object(store, active["sha256"])
    inherited = boundary(store)
    chosen = [active]
    previous = active.get("previous")
    rollback: dict[str, Any] = {"previous": previous, "disposition": "none", "target": None}
    if previous is not None and previous in inherited["unproven"]:
        # Rollback refuses it whether or not a selection of that name exists.
        rollback["disposition"] = "boundary"
    elif previous is not None and _absent(store / "selections" / previous):
        # Retention can remove it after successive rollbacks; rollback refuses too.
        rollback["disposition"] = "missing"
    elif previous is not None:
        try:
            target = selection(store, previous)
            safe_object(store, target["sha256"])
        except (OSError, StoreRefused) as exc:
            raise StoreRefused("rollback target is invalid: " + str(exc)) from None
        # rollback()'s static refusals; a rollback may still gate the target.
        if target["sha256"] == active["sha256"]:
            rollback["disposition"] = "same_cli"
        elif quarantined(store, hub_git_sha, target["sha256"], after=active["sha256"]):
            rollback["disposition"] = "quarantined"
        else:
            rollback.update(disposition="included", target=_brief(target))
            chosen.append(target)
    digests = sorted({record["sha256"] for record in chosen})
    # Bounds the work under the lock: every listed record and every linked file.
    budget = [MAX_CAPTURE_RECORDS - 2 - 2 * len(digests) - len(chosen)]
    capture_id = secrets.token_hex(16)
    limit = restore_boundary(inherited, capture_id, chosen)
    files = ["store.json", BOUNDARY]
    pairs = _record_names(store / "pairs", ".json", step, budget)
    for digest in digests:
        files.append("candidates/" + digest + ".json")
        files.extend("pairs/" + name for name in pairs if name.endswith("-" + digest + ".json"))
    files.extend(
        "quarantine/" + name for name in _record_names(store / "quarantine", ".json", step, budget)
    )

    root = into / _SLICE
    entries: dict[str, dict[str, Any]] = {}
    modes: list[tuple[str, int]] = []

    def directory(relative: str) -> None:
        step()
        mode = stat.S_IMODE((store / relative).lstat().st_mode)
        check_mode(relative, "dir", mode)
        (root / relative).mkdir(mode=0o700)
        entries[relative] = {"type": "dir", "mode": mode}
        modes.append((relative, mode))

    def link(relative: str) -> None:
        step()
        try:
            info = (store / relative).lstat()
        except FileNotFoundError:
            raise StoreRefused("store record is missing: " + relative) from None
        need(
            stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid(),
            "unsafe store record: " + relative,
        )
        check_mode(relative, "file", stat.S_IMODE(info.st_mode))
        os.link(store / relative, root / relative, follow_symlinks=False)
        entries[relative] = {"type": "file", "mode": stat.S_IMODE(info.st_mode)}

    def symlink(relative: str, target: str) -> None:
        step()
        os.symlink(target, root / relative)
        entries[relative] = {"type": "link", "target": target}

    root.mkdir(mode=0o700)
    for name in ("candidates", "objects", "pairs", "quarantine", "selections"):
        directory(name)
    for name in files:
        link(name)
    for digest in digests:
        directory("objects/" + digest)
        link("objects/" + digest + "/claude")
    for record in chosen:
        base = "selections/" + record["id"]
        directory(base)
        link(base + "/selection.json")
        symlink(base + "/claude", os.readlink(store / base / "claude"))
    symlink("current", "selections/" + active["id"])
    for relative, mode in reversed(modes):
        if mode != 0o700:
            os.chmod(root / relative, mode)
    return {
        "kind": CAPTURE_KIND,
        "schema": CAPTURE_SCHEMA,
        "capture_id": capture_id,
        "captured_at": int(now),
        "store": str(store),
        "marker": MARKER,
        "hub_git_sha": hub_git_sha,
        "rules": dict(RULES),
        "current": _brief(active),
        "rollback": rollback,
        # What a restore of this slice writes; the slice's own file is the inherited part.
        "boundary": limit,
        "entries": entries,
    }


def _check_admission(root: Path, record: dict[str, Any]) -> None:
    receipt = _read_json(root / "candidates" / (record["sha256"] + ".json"))
    size = object_path(root, record["sha256"]).lstat().st_size
    need(
        receipt.get("sha256") == record["sha256"]
        and receipt.get("version") == record["version"]
        and receipt.get("size") == size
        and type(receipt.get("admitted_at")) is int,
        "captured admission receipt does not match its selection",
    )


SLICE_TOP = frozenset({"store.json", BOUNDARY, "current", *_DIRS} - {"results"})


def check_mode(relative: str, kind: str, mode: int) -> None:
    """One mode policy for capture and restore, so a capture restores (ADR 0130).

    Nothing group- or other-writable or special; the owner can read every entry
    and write the store's own directories; objects stay ``0555``.
    """
    parts = relative.split("/")
    ok = mode & ~0o777 == 0 and mode & 0o022 == 0 and mode & 0o400
    if kind == "dir":
        ok = ok and mode & 0o100 and (len(parts) > 1 or mode & 0o700 == 0o700)
    if parts[0] == "objects" and len(parts) > 1:
        ok = ok and mode == 0o555
    need(bool(ok), "unsafe mode: " + relative)


def walk_error(error: OSError) -> None:
    """``os.walk`` skips unreadable directories unless told otherwise."""
    raise error


def check_slice(root: Path, record: dict[str, Any]) -> None:
    """The semantic contract of a slice against its capture record (ADR 0130).

    Shared by capture (phase 2) and restore, so a capture never publishes a
    record that its restore refuses. Contents are hashed by the callers.
    """
    mismatch = "capture slice does not match its record"
    need(set(os.listdir(root)) == SLICE_TOP, mismatch)
    need(
        _canonical(_read_json(root / "store.json")) == _canonical(MARKER),
        "slice is not a Claude CLI store",
    )
    rollback = record["rollback"]
    active = selection(root, record["current"]["id"])
    previous = active.get("previous")
    need(
        current_id(root) == active["id"]
        and _brief(active) == record["current"]
        and previous == rollback["previous"],
        mismatch,
    )
    # A selection naming itself would be its own target and never be listed.
    need(previous != active["id"], "current selection names itself as previous")
    inherited = check_boundary(_read_json(root / BOUNDARY))
    chosen = [active]
    disposition = rollback["disposition"]
    if previous is None or previous in inherited["unproven"]:
        need(
            disposition == ("none" if previous is None else "boundary")
            and rollback["target"] is None,
            mismatch,
        )
    elif disposition == "included":
        target = selection(root, previous)
        need(_brief(target) == rollback["target"], mismatch)
        # rollback()'s static rules: the capture includes only what they allow.
        need(
            target["sha256"] != active["sha256"]
            and target.get("previous") != active["id"]
            and not quarantined(
                root, record["hub_git_sha"], target["sha256"], after=active["sha256"]
            ),
            "captured rollback target breaks the rollback rules",
        )
        chosen.append(target)
    else:
        need(
            disposition in {"missing", "same_cli", "quarantined"} and rollback["target"] is None,
            mismatch,
        )
    digests = {item["sha256"] for item in chosen}
    pairs = [name.removesuffix(".json").partition("-") for name in os.listdir(root / "pairs")]
    need(
        set(os.listdir(root / "selections")) == {item["id"] for item in chosen}
        and set(os.listdir(root / "objects")) == digests
        and set(os.listdir(root / "candidates")) == {d + ".json" for d in digests}
        and all(digest in digests for _, _, digest in pairs),
        "slice holds records outside the capture",
    )
    for release, _, digest in pairs:  # read as deploys read them, or refuse now
        pair(root, release, digest)
    for item in chosen:
        safe_object(root, item["sha256"])
        _check_admission(root, item)
    need(
        restore_boundary(inherited, record["capture_id"], chosen) == record["boundary"],
        "capture boundary does not match its slice",
    )


def complete_capture(into: Path, frozen: dict[str, Any], *, hold_ms: int) -> dict[str, Any]:
    """Phase 2, without the lock: check and hash the slice only, then publish its record."""
    root = into / _SLICE
    expected: dict[str, dict[str, Any]] = frozen["entries"]
    found: dict[str, Path] = {}
    directories = [root]
    # Links are listed, never followed; an unreadable directory refuses.
    for parent, subdirectories, names in os.walk(root, onerror=walk_error):
        for name in subdirectories + names:
            path = Path(parent) / name
            found[str(path.relative_to(root))] = path
            if path.is_dir() and not path.is_symlink():
                directories.append(path)
    need(
        set(found) == set(expected) and os.listdir(into) == [_SLICE],
        "capture slice changed",
    )
    for path in reversed(directories):
        _fsync_dir(path)
    _fsync_dir(into)
    inventory = []
    for relative in sorted(expected):
        entry = expected[relative]
        path = found[relative]
        info = path.lstat()
        item: dict[str, Any] = {"path": relative, "type": entry["type"]}
        if entry["type"] == "link":
            need(
                stat.S_ISLNK(info.st_mode) and os.readlink(path) == entry["target"],
                "capture slice changed",
            )
            item["target"] = entry["target"]
        else:
            kind = stat.S_ISDIR if entry["type"] == "dir" else stat.S_ISREG
            need(
                kind(info.st_mode) and stat.S_IMODE(info.st_mode) == entry["mode"],
                "capture slice changed",
            )
            item["mode"] = entry["mode"]
        if entry["type"] == "file":
            digest = sha256_file(path)
            item.update(size=info.st_size, sha256=digest)
            parts = relative.split("/")
            if parts[0] == "objects":
                need(digest == parts[1], "captured Claude CLI does not match its digest")
        inventory.append(item)
    check_slice(root, frozen)
    record = {key: value for key, value in frozen.items() if key != "entries"}
    record.update(
        hold_ms=int(hold_ms),
        inventory=inventory,
        inventory_sha256=hashlib.sha256(_canonical(inventory)).hexdigest(),
    )
    _write_json(into / _CAPTURE_RECORD, record)  # last: its presence marks a complete slice
    return record


def clear_slice(into: Path, identity: tuple[int, int]) -> None:
    """Remove only what a failed capture made in the directory it validated.

    Linked regular files are never chmod-ed.
    """
    need(not into.is_symlink() and _identity(into) == identity, "capture directory changed")
    root = into / _SLICE
    if not _absent(root):
        need(root.is_dir() and not root.is_symlink(), "capture directory changed")
        _remove_tree(root)
    for name in (_CAPTURE_RECORD, _CAPTURE_RECORD + ".tmp"):
        if not _absent(into / name):
            (into / name).unlink()


def in_window(window: str, now: float) -> bool:
    """``HH:MM-HH:MM`` in local time; a window may cross midnight."""
    match = re.fullmatch(r"([0-2][0-9]):([0-5][0-9])-([0-2][0-9]):([0-5][0-9])", window)
    need(match is not None, "invalid Claude promotion window")
    assert match is not None
    start = int(match.group(1)) * 60 + int(match.group(2))
    end = int(match.group(3)) * 60 + int(match.group(4))
    need(start < 24 * 60 and end < 24 * 60 and start != end, "invalid Claude promotion window")
    local = time.localtime(now)
    minute = local.tm_hour * 60 + local.tm_min
    return start <= minute < end if start < end else minute >= start or minute < end


# ---------------------------------------------------------------------------
# Release-bound gate and post-check


def _gate_command(root: Path, *arguments: str) -> list[str]:
    return [
        str(root / "venv/bin/python"),
        "-I",
        "-B",
        "-m",
        "hermes_codex_router.claude_cli_gate",
        *arguments,
    ]


def release_gate(root: Path) -> Gate:
    """Run the gate shipped in one sealed Hub release."""

    def gate(candidate: Path, version: str, previous: Path | None) -> dict[str, Any]:
        argv = _gate_command(root, "--candidate", str(candidate), "--version", version)
        if previous is not None:
            argv += ["--previous", str(previous)]
        try:
            completed = subprocess.run(
                argv,
                capture_output=True,
                text=True,
                timeout=GATE_TIMEOUT,
                check=False,
                stdin=subprocess.DEVNULL,
            )
            report = json.loads(completed.stdout)
        except (OSError, ValueError, subprocess.SubprocessError):
            raise StoreRefused("release gate could not run") from None
        need(
            isinstance(report, dict) and completed.returncode in {0, 1},
            "release gate could not run: "
            + str(report.get("failure") if isinstance(report, dict) else None),
        )
        report["passed"] = report.get("passed") is True and completed.returncode == 0
        return report

    return gate


def release_post_check(root: Path) -> PostCheck:
    """Version and advertised controls of the stable path, as a worker sees it."""

    def check(path: Path, version: str) -> bool:
        argv = _gate_command(root, "--post-check", "--candidate", str(path), "--version", version)
        try:
            completed = subprocess.run(
                argv,
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
                stdin=subprocess.DEVNULL,
            )
            report = json.loads(completed.stdout)
        except (OSError, ValueError, subprocess.SubprocessError):
            return False
        return (
            completed.returncode == 0 and isinstance(report, dict) and report.get("passed") is True
        )

    return check
