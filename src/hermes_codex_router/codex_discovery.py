"""Passive Linux Codex file observations. Also run directly before bootstrap.

An observed ELF is a comparison target, never evidence of its publisher,
compatibility, actual launch or who updates it. Do not use this to authorize work.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from pathlib import Path

# Recognize only reviewed bin/codex.js code, not a filename or banner. These
# public @openai/codex npm releases use the same nested Linux lookup below.
_NPM_LAUNCHERS = {
    "f9b71b1aa583ce0044f5b064997068db96696706e1922eff0dd071e25d9e6004",  # 0.176–0.179
    "2df5872e22d0da48d1a4bcc4791ce30ae7e00f9b9214b2dd261ba6d9baae590b",  # 0.175
    "e14fc83739c13c1074b12bd1acce4010c893c7f6fbfc1593b4a31d74cabb57af",  # 0.170
}
_PROC_EXE = re.compile(r"/proc/(?:[0-9]+|self)/exe")
_ARCH = {"x86_64": ("x64", 62), "aarch64": ("arm64", 183)}
_MAX_NATIVE = 512 * 1024**2
_MAX_METADATA = 64 * 1024
_REMEDIES = {
    "observed": "Compare with Hub doctor. Check compatibility and update ownership locally.",
    "missing": "Check the local Codex installation and the installing user's PATH.",
    "ambiguous": "Choose one local Codex launcher in PATH and check again.",
    "unverified": "Check local permissions, launcher and package layout before use.",
    "unavailable": "Check local file access and repeat the observation.",
}


def _empty(status: str) -> dict:
    return dict(status=status, source="unknown", version=None, sha256=None, device=None, inode=None)


def _require(condition: bool) -> None:
    if not condition:
        raise ValueError


def _permissions(info: os.stat_result) -> None:
    _require(info.st_uid in (0, os.geteuid()))
    # Allow root-owned sticky ancestors such as /tmp.
    sticky = stat.S_ISDIR(info.st_mode) and info.st_uid == 0 and info.st_mode & stat.S_ISVTX
    _require(bool(sticky) or not info.st_mode & 0o022)


def _parents(path: Path) -> None:
    for parent in path.parents:
        _permissions(parent.stat())


def _read(
    path: Path, *, native: bool, executable: bool = True
) -> tuple[os.stat_result, bytes, str]:
    # /proc/PID/exe is a handle to a running image, even if unlinked. Never
    # resolve its displayed name or substitute the installed file at that name.
    proc = native and _PROC_EXE.fullmatch(str(path))
    _require(path.is_absolute())
    if not proc:
        _parents(path)
        _require(path.resolve(strict=True) == path)
    info = path.stat()
    _permissions(info)
    _require(stat.S_ISREG(info.st_mode))
    _require(0 < info.st_size <= (_MAX_NATIVE if native else _MAX_METADATA))
    if executable:
        _require(not info.st_mode & 0o6000 and os.access(path, os.X_OK))

    flags = os.O_RDONLY | os.O_NONBLOCK | (0 if proc else os.O_NOFOLLOW)
    digest = hashlib.sha256()
    with os.fdopen(os.open(path, flags), "rb") as stream:
        _require(os.path.samestat(info, os.fstat(stream.fileno())))
        data = stream.read(64 if native else info.st_size)
        if native:
            machine = _ARCH.get(os.uname().machine, ("", -1))[1]
            _require(len(data) == 64 and data[:7] == b"\x7fELF\x02\x01\x01")
            _require(data[16:18] in (b"\x02\0", b"\x03\0"))
            _require(int.from_bytes(data[18:20], "little") == machine)
        digest.update(data)
        remaining = info.st_size - len(data)
        while remaining:
            chunk = stream.read(min(remaining, 1024**2))
            _require(bool(chunk))
            digest.update(chunk)
            remaining -= len(chunk)
        _require(os.fstat(stream.fileno()).st_ctime_ns == info.st_ctime_ns)
    _require(os.path.samestat(info, path.stat()))
    return info, data, digest.hexdigest()


def native_identity(path: Path) -> dict:
    """Observe an exact native file or a running process's kernel image link."""
    try:
        info, _, digest = _read(path, native=True)
    except FileNotFoundError:
        return _empty("missing")
    except OSError:
        return _empty("unavailable")
    except (RuntimeError, ValueError):
        return _empty("unverified")
    return dict(
        status="observed",
        source="native",
        version=None,
        sha256=digest,
        device=info.st_dev,
        inode=info.st_ino,
    )


def _package(root: Path) -> dict:
    _, raw, _ = _read(root / "package.json", native=False, executable=False)
    package = json.loads(raw.decode("utf-8"))
    if not isinstance(package, dict) or package.get("name") != "@openai/codex":
        raise ValueError
    return package


def _npm(launcher: Path) -> dict:
    _, _, digest = _read(launcher, native=False)
    _require(digest in _NPM_LAUNCHERS and not os.environ.get("NODE_OPTIONS"))
    root = launcher.parents[1]
    # A closer node_modules can shadow require.resolve. Do not guess about
    # hoisted packages, JS hooks, symlinked subtrees or vendor fallbacks.
    _require(not os.path.lexists(launcher.parent / "node_modules"))
    package = _package(root)
    _require(package.get("bin") == {"codex": "bin/codex.js"} and package.get("type") == "module")
    version = package.get("version")
    _require(
        isinstance(version, str) and bool(re.fullmatch(r"[0-9]{1,6}(?:\.[0-9]{1,6}){2}", version))
    )
    arch = os.uname().machine
    _require(arch in _ARCH)
    suffix = "linux-" + _ARCH[arch][0]
    name = "@openai/codex-" + suffix
    dependencies = package.get("optionalDependencies")
    _require(
        isinstance(dependencies, dict)
        and dependencies.get(name) == f"npm:@openai/codex@{version}-{suffix}"
    )
    platform = root / "node_modules" / name
    metadata = _package(platform)
    _require("exports" not in metadata and metadata.get("version") == f"{version}-{suffix}")
    result = native_identity(platform / f"vendor/{arch}-unknown-linux-musl/bin/codex")
    _require(result["status"] == "observed")
    return {**result, "source": "npm", "version": version}


def inspect_codex(path: Path) -> dict:
    """Inspect an explicit absolute launcher without running it or its helpers."""
    if _PROC_EXE.fullmatch(str(path)):
        return native_identity(path)
    try:
        _require(path.is_absolute())
        _parents(path)
        target = path.resolve(strict=True)
        if target.parts[-4:] == ("@openai", "codex", "bin", "codex.js"):
            result = _npm(target)
        else:
            result = native_identity(target)
        _require(path.resolve(strict=True) == target)
        return result
    except FileNotFoundError:
        return _empty("unverified" if os.path.lexists(path) else "missing")
    except OSError:
        return _empty("unavailable")
    except (RuntimeError, ValueError):
        return _empty("unverified")


def discover_codex() -> dict:
    """Scan only this process's PATH, without sourcing a shell or choosing a winner."""
    search = os.environ.get("PATH", "")
    if len(search) > 32768 or search.count(os.pathsep) >= 256:
        return _empty("unverified")
    candidate = None
    for entry in search.split(os.pathsep):
        if not Path(entry).is_absolute():
            return _empty("unverified")
        path = Path(entry) / "codex"
        try:
            if not stat.S_ISREG(path.stat().st_mode) or not os.access(path, os.X_OK):
                continue
            # Merged /usr commonly exposes the same directory twice. Keep
            # distinct launch entries ambiguous even if their targets coincide.
            if candidate is not None:
                if candidate.parent.samefile(path.parent):
                    continue
                return _empty("ambiguous")
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError:
            return _empty("unavailable")
        candidate = path
    return inspect_codex(candidate) if candidate is not None else _empty("missing")


if __name__ == "__main__":
    report = discover_codex()
    del report["device"], report["inode"]
    report.update(
        tool="codex",
        update_owner="unknown",
        remedy=_REMEDIES[report["status"]],
    )
    print(json.dumps(report, sort_keys=True))
