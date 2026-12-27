"""Point-in-time local Codex file observations. No launch or compatibility authority."""

from __future__ import annotations

import os
import stat
from pathlib import Path

from . import cli_store, codex_stdio_guard
from .codex_discovery import discover_codex, inspect_codex, native_identity
from .hub_config import HubConfig
from .unix_listener_observation import observe_listener
from .unix_socket_diag import query_listener, require_vfs

_SCAN_LIMIT = 200_000


def _holders(inode: int, proc: Path = Path("/proc")) -> set[int]:
    """Find same-user candidates only. Actual custody requires observe_listener."""
    owners: set[int] = set()
    target = f"socket:[{inode}]"
    budget = _SCAN_LIMIT
    with os.scandir(proc) as processes:
        for process in processes:
            budget -= 1
            if budget < 0:
                raise ValueError("process scan limit")
            if not process.name.isdecimal():
                continue
            try:
                if process.stat(follow_symlinks=False).st_uid != os.getuid():
                    continue
                with os.scandir(Path(process.path) / "fd") as descriptors:
                    for descriptor in descriptors:
                        budget -= 1
                        if budget < 0:
                            raise ValueError("descriptor scan limit")
                        try:
                            if os.readlink(descriptor.path) == target:
                                owners.add(int(process.name))
                                break
                        except (FileNotFoundError, PermissionError):
                            continue  # Closed or hidden, never evidence of a holder.
            except (FileNotFoundError, ProcessLookupError, PermissionError):
                continue  # Only visible candidates, never a claim of exclusive custody.
    return owners


def _server(path: Path) -> dict:
    try:
        resolved = path.resolve(strict=True)
        info = resolved.stat()
    except FileNotFoundError:
        return {"status": "missing"}
    except (OSError, RuntimeError):
        return {"status": "unavailable"}
    if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid():
        return {"status": "unverified"}
    try:
        listener = query_listener(resolved)
        require_vfs(listener, info)
        owners = _holders(listener.kernel_inode)
        if len(owners) != 1:
            return {"status": "ambiguous" if owners else "unverified"}
        pid = next(iter(owners))
        # Never hash the readlink result: it can now name a replacement image.
        with observe_listener(path, pid):
            identity = native_identity(Path("/proc") / str(pid) / "exe")
            if _holders(listener.kernel_inode) != owners or query_listener(resolved) != listener:
                return {"status": "unverified"}
        return identity
    except (ValueError, IndexError, AttributeError, OSError, RuntimeError):
        return {"status": "unverified"}


def _key(item: dict) -> tuple[int, int, str] | None:
    device, inode, digest = item.get("device"), item.get("inode"), item.get("sha256")
    if (
        item.get("status") == "observed"
        and type(device) is int
        and device >= 0
        and type(inode) is int
        and inode > 0
        and isinstance(digest, str)
        and cli_store.DIGEST.fullmatch(digest)
    ):
        return device, inode, digest
    return None


def _compare(left: dict, right: dict) -> str:
    if "not_configured" in (left["status"], right["status"]):
        return "not_configured"
    a, b = _key(left), _key(right)
    if a is None or b is None:
        return "unknown"
    return "same_native" if a == b else "mismatch"


def _public(item: dict) -> dict:
    key = _key(item)
    status, source, version = item["status"], item.get("source"), item.get("version")
    return {
        "status": "unverified" if status == "observed" and key is None else status,
        "source": source if source in ("native", "npm", "guarded_npm") else "unknown",
        "version": version
        if isinstance(version, str) and cli_store.VERSION.fullmatch(version)
        else None,
        "sha256": key[2] if key else None,
    }


def _manifest_pin(config: HubConfig, server: dict) -> dict:
    """Compare the adjacent service manifest's declared digest, never infer an active pin."""
    unknown = {"sha256": None, "server_digest": "unknown"}
    if config.source_path is None:
        return {"status": "unavailable", **unknown}
    try:
        data = cli_store.read(config.source_path.with_name("codex-server.json"))
        digest = data["codex_binary"]["sha256"]
        if (
            data["version"] != 1
            or data["socket_path"] != str(config.codex_socket_path)
            or data["state_path"] != str(config.state_path)
            or not cli_store.DIGEST.fullmatch(digest)
        ):
            return {"status": "unverified", **unknown}
    except FileNotFoundError:
        return {"status": "missing", **unknown}
    except (KeyError, TypeError, ValueError, OSError, RuntimeError):
        return {"status": "unverified", **unknown}
    native = _key(server)
    result = "unknown" if native is None else "same_bytes" if native[2] == digest else "mismatch"
    return {"status": "observed", "sha256": digest, "server_digest": result}


def _stdio(path: Path) -> dict:
    if not path.name.startswith(codex_stdio_guard.PREFIX):
        return inspect_codex(path)
    try:
        with codex_stdio_guard.verified(path) as (_, package, fd, version, digest):
            result = native_identity(package / codex_stdio_guard.IMAGE)
            image = os.fstat(fd)
            if _key(result) == (image.st_dev, image.st_ino, digest):
                return {**result, "source": "guarded_npm", "version": version}
    except (OSError, KeyError, RuntimeError, ValueError):
        return {"status": "unverified"}
    return {"status": "unverified"}


def codex_comparison(config: HubConfig) -> dict:
    """Compare the caller's PATH, current listener and explicitly configured fallback."""
    terminal = discover_codex()
    server = _server(config.codex_socket_path)
    path = config.codex_stdio_executable
    stdio = {"status": "not_configured"} if path is None else _stdio(path)
    comparisons = {
        "terminal_server": _compare(terminal, server),
        "terminal_stdio": _compare(terminal, stdio),
        "server_stdio": _compare(server, stdio),
    }
    pin = _manifest_pin(config, server)
    if "mismatch" in comparisons.values() or pin["server_digest"] == "mismatch":
        status = "mismatch"
    elif "unknown" in comparisons.values():
        status = "unknown"
    else:
        status = "same_native"
    return {
        "status": status,
        "terminal": _public(terminal),
        "server": {**_public(server), "scope": "visible_same_user_listener_holder"},
        "stdio": _public(stdio),
        "comparisons": comparisons,
        "manifest_pin": pin,
        "update_owner": "unknown",
        "remedy": (
            "Check PATH in the intended terminal, the local server binding and the configured "
            "stdio executable. Re-run doctor as the service user. Identity alone does not "
            "establish compatibility or authorize an update."
        ),
    }
