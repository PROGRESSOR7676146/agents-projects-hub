"""Admit the official Linux x64 Codex npm artifact, never its JavaScript installer."""

from __future__ import annotations

import base64
import hashlib
import os
import shutil
import subprocess
import tarfile
import tempfile
import time
import urllib.request
from pathlib import Path, PurePosixPath
from typing import BinaryIO

from . import cli_store as core
from .cli_store import require

ORIGIN = "https://registry.npmjs.org"
NAME = "@openai/codex"
TARGET = "x86_64-unknown-linux-musl"
ROOT = "vendor/" + TARGET
ENTRY = ROOT + "/bin/codex"
# npm registry signing key from /-/npm/v1/keys. Rotation requires a reviewed release.
KEY_ID = "SHA256:DhQ8wR5APBvFHLF/+Tc+AYvPOdTpcIDqOhxsBHRwC7U"
KEY_DER = base64.b64decode(
    "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEY6Ya7W++7aUPzvMTrezH6Ycx3c+HOKYCcNGybJZSCJq/fd7Qa8uuAKtdIkUQtQiEKERhAmE5lMMJhP8OkDOa2g=="
)
MAX_OBJECTS = 6
MAX_ARCHIVE = 320 << 20
MAX_EXPANDED = 900 << 20


def layout(version: str) -> dict:
    return {
        "layoutVersion": 1,
        "version": version,
        "target": TARGET,
        "variant": "codex",
        "entrypoint": "bin/codex",
        "resourcesDir": "codex-resources",
        "pathDir": "codex-path",
    }


def _url(version: str) -> str:
    core.stable(version)
    return f"{ORIGIN}/{NAME}/-/codex-{version}-linux-x64.tgz"


def authenticate(version: str, metadata: dict, archive: BinaryIO) -> str:
    """Only the registry signature binds the integrity value to this exact package."""
    dist = metadata.get("dist")
    if not isinstance(dist, dict):
        raise ValueError("wrong_package")
    tag = version + "-linux-x64"
    require(
        metadata.get("name") == NAME
        and metadata.get("version") == tag
        and dist.get("tarball") == _url(version),
        "wrong_package",
    )
    archive.seek(0, os.SEEK_END)
    require(0 < archive.tell() <= MAX_ARCHIVE, "archive_size")
    archive.seek(0)
    digest = hashlib.sha512()
    while chunk := archive.read(1 << 20):
        digest.update(chunk)
    integrity = "sha512-" + base64.b64encode(digest.digest()).decode()
    require(dist.get("integrity") == integrity, "integrity_mismatch")
    message = f"{NAME}@{tag}:{integrity}".encode()
    signatures = dist.get("signatures")
    if not isinstance(signatures, list) or not 0 < len(signatures) <= 8:
        raise ValueError("missing_signature")
    with tempfile.TemporaryDirectory() as tmp:
        key = Path(tmp) / "key"
        sig = Path(tmp) / "sig"
        key.write_bytes(KEY_DER)
        for entry in signatures:
            if not isinstance(entry, dict) or entry.get("keyid") != KEY_ID:
                continue
            sig.write_bytes(base64.b64decode(entry["sig"], validate=True))
            result = subprocess.run(
                [
                    "/usr/bin/openssl",
                    "dgst",
                    "-sha256",
                    "-keyform",
                    "DER",
                    "-verify",
                    str(key),
                    "-signature",
                    str(sig),
                ],
                input=message,
                capture_output=True,
                env={},
                timeout=5,
            )
            if result.returncode == 0:
                return integrity
    raise ValueError("untrusted_signature")


def _extract(archive: BinaryIO, root: Path) -> None:
    total = 0
    seen = set()
    archive.seek(0)
    with tarfile.open(fileobj=archive, mode="r|gz") as package:
        for member in package:
            name = PurePosixPath(member.name)
            require(
                len(seen) < 256
                and len(member.name) < 512
                and name not in seen
                and name.parts[:1] == ("package",)
                and str(name) == member.name
                and ".." not in name.parts
                and not member.mode & 0o7000
                and (member.isdir() or member.type in (tarfile.REGTYPE, tarfile.AREGTYPE))
                and not member.sparse
                and member.size >= 0,
                "unsafe_archive_member",
            )
            seen.add(name)
            total += member.size
            require(total <= MAX_EXPANDED, "oversize_tree")
            target = root / name.relative_to("package")
            if member.isdir():
                target.mkdir(mode=0o700, exist_ok=True, parents=True)
                continue
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            reader = package.extractfile(member)
            if reader is None:
                raise ValueError("empty_member")
            with target.open("xb") as file:
                shutil.copyfileobj(reader, file, 1 << 20)
            require(target.stat().st_size == member.size, "truncated_file")
            target.chmod(0o700 if member.mode & 0o111 else 0o600)


def _layout(tree: Path, version: str) -> None:
    def descriptor(name):
        path = tree / name
        require(path.stat().st_size <= 16384, "oversize_metadata")
        return core.decode(path.read_bytes())

    package = descriptor("package.json")
    require(
        package.get("name") == NAME
        and package.get("version") == version + "-linux-x64"
        and descriptor(ROOT + "/codex-package.json") == layout(version),
        "invalid_layout",
    )
    for name in ("bin/codex", "codex-path/rg", "codex-resources/bwrap"):
        path = tree / ROOT / name
        require(path.is_file() and os.access(path, os.X_OK), "missing_executable")


def record(store: Path, version: str) -> dict:
    core.stable(version)
    result = core.read(store / "candidates" / (version + ".json"))
    require(
        result["version"] == version
        and type(result["admitted_at"]) is int
        and result["admitted_at"] > 0
        and core.DIGEST.fullmatch(result["sha256"])
        and core.DIGEST.fullmatch(result["entry_sha256"]),
        "invalid_admission",
    )
    return result


def verify(store: Path, obj: dict) -> Path:
    require(record(store, obj["version"]) == obj, "unknown_object")
    tree = store / "objects" / obj["sha256"]
    require(core.tree_digest(tree) == obj["sha256"], "tree_mismatch")
    _layout(tree, obj["version"])
    require(core.sha(tree / ENTRY) == obj["entry_sha256"], "entry_mismatch")
    return tree / ENTRY


def remove_tree(tree: Path) -> None:
    for parent, dirs, _ in os.walk(tree):
        Path(parent).chmod(0o700)
    shutil.rmtree(tree)


def publish(
    store: Path, version: str, archive: BinaryIO, *, now: float, expected_entry: str | None = None
) -> dict:
    """Internal publishing step. The caller authenticated the open file under deploy lock."""
    core.stable(version)
    objects = store / "objects"
    # A killed admission cannot publish an unfinished tree. Only our reserved
    # scratch prefix is reclaimable under the installation lock.
    for stale in objects.glob(".extract-*"):
        if stale.is_dir() and not stale.is_symlink() and stale.stat().st_uid == os.getuid():
            remove_tree(stale)
    require(
        os.path.lexists(store / "candidates" / (version + ".json"))
        or len(list(objects.iterdir())) < MAX_OBJECTS,
        "store_capacity",
    )
    tmp = Path(tempfile.mkdtemp(dir=objects, prefix=".extract-"))
    try:
        _extract(archive, tmp)
        _layout(tmp, version)
        entry_sha = core.sha(tmp / ENTRY)
        require(expected_entry is None or expected_entry == entry_sha, "seed_mismatch")
        digest = core.tree_digest(tmp, seal=True)
        target = store / "objects" / digest
        path = store / "candidates" / (version + ".json")
        if os.path.lexists(path):
            existing = record(store, version)
            require(existing["sha256"] == digest, "version_republished")
            verify(store, existing)
            return existing
        obj = {
            "version": version,
            "sha256": digest,
            "entry_sha256": entry_sha,
            "admitted_at": int(now),
        }
        if os.path.lexists(target):
            require(core.tree_digest(target) == digest, "damaged_existing_tree")
        else:
            tmp.rename(target)
            core.sync(target.parent)
        core.write(path, obj)
        return obj
    finally:
        if tmp.exists():
            remove_tree(tmp)


def admit(
    store: Path,
    version: str,
    metadata: dict,
    archive: BinaryIO,
    *,
    now: float,
    expected_entry: str | None = None,
) -> dict:
    authenticate(version, metadata, archive)
    return publish(store, version, archive, now=now, expected_entry=expected_entry)


class _Direct(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise ValueError("registry_redirect")


def _fetch(url: str, output: BinaryIO, limit: int) -> None:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _Direct())
    deadline = time.monotonic() + 180
    with opener.open(url, timeout=20) as response:
        require(response.status == 200 and response.url == url, "invalid_registry_reply")
        while chunk := response.read(1 << 20):
            limit -= len(chunk)
            require(limit >= 0 and time.monotonic() <= deadline, "registry_limit")
            output.write(chunk)


def fetch(store: Path, version: str, *, expected_entry: str | None = None) -> dict:
    url = _url(version)
    require(shutil.disk_usage(store).free > MAX_ARCHIVE + MAX_EXPANDED + (2 << 30), "disk_reserve")
    with tempfile.TemporaryFile(dir=store) as meta, tempfile.TemporaryFile(dir=store) as archive:
        _fetch(f"{ORIGIN}/@openai%2fcodex/{version}-linux-x64", meta, 1 << 20)
        meta.seek(0)
        metadata = core.decode(meta.read())
        _fetch(url, archive, MAX_ARCHIVE)
        return admit(
            store, version, metadata, archive, now=time.time(), expected_entry=expected_entry
        )
