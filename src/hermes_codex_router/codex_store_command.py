"""Release-bound qualification and passive reporting. No service or activation authority."""

from __future__ import annotations

import json
import os
import signal
import sys
import time
from pathlib import Path

from . import cli_store as core
from . import codex_gate as gate
from . import codex_package as npm
from .cli_store import require
from .codex_launcher import selected
from .codex_switch import Transaction, pin, rollback_manifest
from .release_identity import CURRENT_RELEASE


def _brief(record):
    return {field: record[field] for field in ("version", "sha256", "entry_sha256", "admitted_at")}


def status(store: Path, manifest: Path, release: str, *, run_id=None, window=None) -> dict:
    result: dict = dict(
        schema=1,
        cli="codex",
        release=release,
        active=None,
        previous=None,
        activated=False,
        candidates=[],
        outcome="inactive",
        service_confirmed=False,
    )
    if not os.path.lexists(store):
        return result
    core.check(store, "codex")
    if run_id:
        if window is None:
            raise ValueError("missing_window")
        return Transaction(store, manifest, window, release, None).status(run_id)
    if os.path.lexists(store / "pending.json") or (
        os.path.lexists(store / "service.json") and not os.path.lexists(store / "active.json")
    ):
        return dict(result, outcome="service_pending")
    if os.path.lexists(store / "active.json"):
        active = core.read(store / "active.json")
        obj, _ = selected(store, core.read(manifest))
        require(active["active"] == obj, "uncommitted_manifest")
        result.update(
            active=_brief(obj),
            previous=_brief(active["previous"]),
            activated=True,
            outcome="current",
        )
        if os.path.lexists(store / "service.json"):
            result.update(outcome="service_pending")
        else:
            run = core.read(store / "runs" / ("switch-" + active["run_id"] + ".json"))
            result.update(
                service_confirmed=run["phase"] == "finished"
                and run["release"] == release
                and run["outcome"] in ("promoted", "rolled_back")
            )
    for path in sorted((store / "candidates").glob("*.json")):
        obj = npm.record(store, path.stem)
        result["candidates"].append(
            dict(_brief(obj), aged=obj["admitted_at"] + core.DAY <= time.time())
        )
    return result


def qualify(
    store: Path,
    manifest: Path,
    release: str,
    seed: str,
    candidate: str,
    *,
    fetch=npm.fetch,
    probe=gate.run,
):
    """Prove this exact native pin can be reproduced before testing a newer build."""
    require(core.stable(seed) <= core.stable(candidate), "downgrade")
    pin = core.read(manifest)
    require(pin["hub_git_sha"] == release, "foreign_release")
    original = Path(pin["codex_binary"]["path"])
    require(
        original.is_absolute()
        and original.resolve() == original
        and original.is_file()
        and not original.stat().st_mode & 0o222
        and os.access(original, os.X_OK)
        and core.sha(original) == pin["codex_binary"]["sha256"],
        "invalid_pin",
    )
    core.initialize(store, "codex")
    require(
        not any(
            os.path.lexists(store / name)
            for name in ("pending.json", "service.json", "active.json")
        ),
        "not_inactive",
    )
    old = fetch(store, seed, expected_entry=pin["codex_binary"]["sha256"])
    require(old["entry_sha256"] == pin["codex_binary"]["sha256"], "seed_mismatch")
    result = gate.evidence(store, release, old, old, gate=probe)
    obj = old
    if result["outcome"] == "passed" and candidate != seed:
        obj = fetch(store, candidate)
        result = gate.evidence(store, release, obj, old, gate=probe)
    require(core.read(manifest) == pin, "manifest_changed")
    return dict(
        schema=1,
        cli="codex",
        release=release,
        activated=False,
        seed=_brief(old),
        tested=_brief(obj),
        outcome=result["outcome"],
        checks=result.get("checks", []),
        reason=result.get("reason"),
        service_confirmed=False,
    )


def project_rollback(request):
    """Read-only projection for the locked host. Never write the installation."""
    store = Path(request["store"])
    installed = bytes.fromhex(request["installed"])
    rollback = bytes.fromhex(request["rollback"])
    require(core.decode(installed)["hub_git_sha"] == request["release"], "wrong_release")
    active = core.read(store / "active.json")["active"]
    # Reconstruct the exact last switch output even when an earlier recovery
    # already wrote the projection. The chain must still end at these bytes.
    expected = dict(core.decode(installed), codex_binary=pin(store, active))
    head = json.dumps(expected, sort_keys=True).encode() + b"\n"
    projected = rollback_manifest(Path(request["window"]), installed, head, rollback, store)
    current = Path(request["manifest"]).read_bytes()
    require(current in (head, projected), "foreign_manifest")
    return dict(
        schema=1,
        outcome="projected",
        release=request["release"],
        manifest=projected.hex(),
        current=current.hex(),
    )


def _deadline(*_):
    raise TimeoutError("qualification_timeout")


def main():
    result: dict
    try:
        request = core.decode(sys.stdin.buffer.read(98304))
        require(
            CURRENT_RELEASE.verified and request["release"] == CURRENT_RELEASE.git_sha,
            "wrong_release",
        )
        store = Path(request["store"])
        manifest = Path(request["manifest"])
        release = request["release"]
        if request["action"] == "cli-status":
            result = status(store, manifest, release)
        elif request["action"] == "project-rollback":
            result = project_rollback(request)
        elif request["action"] == "cli-qualify":
            require("CODEX_THREAD_ID" not in os.environ, "not_an_independent_operator")
            signal.signal(signal.SIGALRM, _deadline)
            signal.alarm(1400)
            try:
                result = qualify(store, manifest, release, request["seed"], request["candidate"])
            finally:
                signal.alarm(0)
        else:
            raise ValueError("unknown_action")
    except TimeoutError:
        result = dict(
            schema=1, cli="codex", outcome="inconclusive", reason="timeout", service_confirmed=False
        )
    except Exception as error:
        safe = {
            "seed_mismatch",
            "not_inactive",
            "foreign_release",
            "untrusted_signature",
            "integrity_mismatch",
            "invalid_pin",
            "downgrade",
            "wrong_release",
            "invalid_stable_version",
            "not_an_independent_operator",
            "store_capacity",
            "disk_reserve",
            "version_republished",
            "invalid_quarantine",
            "registry_redirect",
            "invalid_layout",
        }
        result = dict(
            schema=1,
            cli="codex",
            outcome="refused",
            reason=str(error) if str(error) in safe else "qualification_precondition",
            service_confirmed=False,
        )
    result["release"] = CURRENT_RELEASE.git_sha
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
