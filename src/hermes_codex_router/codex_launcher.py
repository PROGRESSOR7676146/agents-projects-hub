"""Run the manifest-selected Codex for terminal, discovery and stdio, even with Hub down."""

from __future__ import annotations

import os
import sys
from contextlib import contextmanager
from pathlib import Path

from . import cli_store as core
from . import codex_package as npm
from .cli_store import require


def selected(store: Path, manifest: dict) -> tuple[dict, Path]:
    pin = manifest["codex_binary"]
    path = Path(pin["path"])
    parts = path.relative_to(store / "objects").parts
    if len(parts) < 2 or not core.DIGEST.fullmatch(parts[0]):
        raise ValueError("foreign_pin")
    tree = store / "objects" / parts[0]
    require(path == tree / npm.ENTRY and path.resolve(strict=True) == path, "unexpected_entry")
    descriptor = tree / npm.ROOT / "codex-package.json"
    require(descriptor.stat().st_size <= 16384, "oversize_descriptor")
    obj = npm.record(store, core.decode(descriptor.read_bytes())["version"])
    require(obj["sha256"] == parts[0] and obj["entry_sha256"] == pin["sha256"], "pin_mismatch")
    return obj, path


@contextmanager
def launch(store: Path, manifest_path: Path):
    core.check(store, "codex")
    with core.lock(store) as fd:
        require(not os.path.lexists(store / "pending.json"), "unfinished_switch")
        manifest = core.read(manifest_path)
        obj, path = selected(store, manifest)
        require(core.read(store / "active.json")["active"] == obj, "uncommitted_pin")
        require(npm.verify(store, obj) == path, "tree_mismatch")
        home = Path(manifest["codex_home"])
        core.private_dir(home)
        env = dict(os.environ, CODEX_HOME=str(home))
        env["PATH"] = os.pathsep.join(
            [str(path.parent.parent / "codex-path"), env.get("PATH", os.defpath)]
        )
        yield str(path), fd, env


def main() -> int:
    """An installed entry point needs only two private local paths. Pass every argument literally."""
    root = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    try:
        inputs = core.read(root / "agents-projects-hub" / "codex-launch.json")
        with launch(Path(inputs["store"]), Path(inputs["manifest"])) as (entry, fd, env):
            os.set_inheritable(fd, True)
            os.execve(entry, [entry, *sys.argv[1:]], env)
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        print("Codex unavailable: selection busy, unfinished or unverified", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
