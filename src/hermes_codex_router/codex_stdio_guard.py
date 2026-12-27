#!/usr/bin/python3 -IS
"""Standalone Linux x64 stdio launcher. Copy unchanged under a qualified tree name."""

from __future__ import annotations

import hashlib
import json
import os
import pwd
import re
import signal
import stat
import sys
from contextlib import ExitStack, contextmanager
from pathlib import Path

IMAGE = Path("node_modules/@openai/codex-linux-x64/vendor/x86_64-unknown-linux-musl/bin/codex")
LINK = "../lib/node_modules/@openai/codex/bin/codex.js"
PREFIX = "codex-stdio-"


def home() -> Path:
    return Path(pwd.getpwuid(os.getuid()).pw_dir)


def require(ok: object) -> None:
    if not ok:
        raise ValueError("unverified Codex fallback")


def trusted(path: Path, *, directory: bool = False) -> os.stat_result:
    info = path.lstat()
    mode = info.st_mode
    require(stat.S_ISDIR(mode) if directory else stat.S_ISREG(mode))
    require(info.st_uid in (0, os.getuid()))
    sticky = directory and info.st_uid == 0 and mode & stat.S_ISVTX
    require(sticky or not mode & 0o6022)
    return info


def folder(path: Path) -> Path:
    for parent in (*path.parents, path):
        trusted(parent, directory=True)
    return path


def selection() -> tuple[Path, Path]:
    nvm = home() / ".nvm"
    versions = folder(nvm / "versions/node")
    alias = nvm / "alias/default"
    candidates = []
    for index, entry in enumerate(versions.iterdir()):
        require(index < 256)
        if re.fullmatch(r"v[0-9]{1,6}(?:\.[0-9]{1,6}){2}", entry.name):
            candidates.append((tuple(map(int, entry.name[1:].split("."))), entry))
    if os.path.lexists(alias):
        folder(alias.parent)
        require(trusted(alias).st_size <= 64)
        label = alias.read_text(encoding="ascii").strip()
        require(re.fullmatch(r"v?[0-9]{1,6}(?:\.[0-9]{1,6}){0,2}", label))
        prefix = tuple(map(int, label.removeprefix("v").split(".")))
        matching = [(v, path) for v, path in candidates if v[: len(prefix)] == prefix]
        if matching:
            newest = max(v for v, _ in matching)
            candidates = [(v, path) for v, path in matching if v == newest]
    # An absent or stale numeric alias can identify only a sole installation.
    require(len(candidates) == 1)
    root = candidates[0][1]
    entry = folder(root / "bin") / "codex"
    require(os.readlink(entry) == LINK)
    return entry, folder(root / "lib/node_modules/@openai/codex")


def guard_path(pin: str) -> Path:
    require(re.fullmatch("[0-9a-f]{64}", pin))
    return folder(home() / ".local/bin") / (PREFIX + pin)


@contextmanager
def verified(path: Path, *, restoring_entry: str | None = None):
    """Hold the hashed native image open through exec or passive observation."""
    entry, package = selection()
    seen = {package: trusted(package, directory=True)}
    if restoring_entry is not None:
        # A failed amendment may have lost the new guard. Check the old
        # launcher and its whole package independently before any restart.
        pin = restoring_entry
        require(path == entry)
    else:
        pin = path.name.removeprefix(PREFIX)
        require(path == guard_path(pin))
        info = trusted(path)
        require(stat.S_IMODE(info.st_mode) == 0o500 and os.access(path, os.X_OK))
        source = Path(__file__).read_bytes()
        require(info.st_size == len(source) and path.read_bytes() == source)
        seen[path] = info
    pending = [package]
    inventory = {}
    budget = 512 * 1024**2
    image = None
    with ExitStack() as stack:
        while pending:
            for item in pending.pop().iterdir():
                require(len(seen) < 128)
                directory = stat.S_ISDIR(item.lstat().st_mode)
                seen[item] = before = trusted(item, directory=directory)
                if directory:
                    pending.append(item)
                    continue
                budget -= before.st_size
                require(budget >= 0)
                relative = item.relative_to(package)
                fd = os.open(item, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                with os.fdopen(fd, "rb") as stream:
                    require(os.path.samestat(before, os.fstat(fd)))
                    digest = hashlib.file_digest(stream, "sha256").hexdigest()
                    inventory[str(relative)] = (bool(before.st_mode & 0o111), digest)
                    if relative == IMAGE:
                        image = os.dup(fd)
                        stack.callback(os.close, image)
        require(hashlib.sha256(repr(sorted(inventory.items())).encode()).hexdigest() == pin)
        if image is None:
            raise ValueError("missing Codex image")
        require(os.access(package / IMAGE, os.X_OK))
        require(os.access(entry, os.X_OK) and trusted(package / "package.json").st_size <= 65536)
        metadata = json.loads((package / "package.json").read_bytes())
        require(isinstance(metadata, dict) and metadata.get("name") == "@openai/codex")
        require(selection() == (entry, package))
        for item, before in seen.items():
            after = item.lstat()
            require(os.path.samestat(before, after) and before.st_ctime_ns == after.st_ctime_ns)
        yield entry, package, image, metadata.get("version"), inventory[str(IMAGE)][1]


def _node(entry: Path) -> None:
    node = entry.with_name("node")
    trusted(node)
    require(os.access(node, os.X_OK))


def check_recovery(old: Path, new: Path) -> None:
    if old.name.startswith(PREFIX):
        with verified(old):
            return
    pin = new.name.removeprefix(PREFIX)
    require(re.fullmatch("[0-9a-f]{64}", pin) and new.name == PREFIX + pin)
    with verified(old, restoring_entry=pin):
        _node(old)


def check_transition(old: Path, new: Path, pin: str) -> None:
    guard = guard_path(pin)
    with verified(guard) as (entry, *_):
        require((old, new) in ((entry, guard), (guard, entry)))
        _node(entry)


def launch(path: Path, args: list[str]) -> None:
    with verified(path) as (_, package, image, _, _):
        env = dict(os.environ, CODEX_MANAGED_BY_NPM="1", CODEX_MANAGED_PACKAGE_ROOT=str(package))
        for flag in ("BUN", "PNPM", "VITE_PLUS"):
            env.pop("CODEX_MANAGED_BY_" + flag, None)
        for sig in (signal.SIGPIPE, signal.SIGXFSZ):
            signal.signal(sig, signal.SIG_DFL)
        os.execve(image, [str(package / IMAGE), *args], env)


if __name__ == "__main__":
    try:
        launch(Path(__file__), sys.argv[1:])
    except (KeyError, OSError, ValueError, RuntimeError):
        print(
            "Codex fallback refused. Verify the NVM selection and qualified package.",
            file=sys.stderr,
        )
        sys.exit(126)
