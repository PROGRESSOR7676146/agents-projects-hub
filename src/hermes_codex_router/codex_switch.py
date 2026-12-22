"""The fenced Codex manifest transaction. The caller serializes all writes under deploy.lock."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import time
from pathlib import Path

from . import cli_store as core
from . import codex_gate as gate
from . import codex_package as npm
from .cli_store import require


def pin(store: Path, obj: dict) -> dict:
    return {"path": str(npm.verify(store, obj)), "sha256": obj["entry_sha256"]}


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def chain(window: Path, original: str, revision: str) -> list[dict]:
    """Only the end of the complete committed chain may amend an accepted Hub window."""
    entries = sorted(
        (core.read(path) for path in window.glob("codex-*.json")), key=lambda item: item["sequence"]
    )
    head = original
    for index, item in enumerate(entries, 1):
        require(
            item["sequence"] == index
            and item["release"] == revision
            and item["old"] == head
            and core.DIGEST.fullmatch(item["new"])
            and item["new"] != head
            and (window / ("codex-" + _id(item["run_id"]) + ".json")).is_file(),
            "broken_amendment_chain",
        )
        head = item["new"]
    return entries


def rollback_manifest(
    window: Path, installed: bytes, current: bytes, rollback: bytes, store: Path
) -> bytes:
    """Project the confirmed CLI over a Hub rollback snapshot, retaining every other field."""
    from .codex_launcher import selected

    core.check(store, "codex")
    require(
        not any(os.path.lexists(store / item) for item in ("pending.json", "service.json")),
        "unfinished_switch",
    )
    release = core.decode(installed)["hub_git_sha"]
    entries = chain(window, _digest(installed), release)
    require(
        _digest(current) == (entries[-1]["new"] if entries else _digest(installed)),
        "foreign_manifest",
    )
    active = core.read(store / "active.json")["active"]
    live = core.decode(current)
    require(
        live == dict(core.decode(installed), codex_binary=live["codex_binary"])
        and selected(store, live)[0] == active,
        "foreign_manifest",
    )
    target = core.decode(rollback)
    require(
        gate.evidence(store, target["hub_git_sha"], active, active, gate=None)["outcome"]
        == "passed",
        "rollback_incompatible",
    )
    target["codex_binary"] = live["codex_binary"]
    return json.dumps(target, sort_keys=True).encode() + b"\n"


def _id(value: str) -> str:
    require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}", value), "invalid_run")
    return value


def terminal(reason, outcome="skipped", code=0):
    return dict(phase="finished", outcome=outcome, reason=reason, exit_code=code)


class Transaction:
    """Service methods must verify observed states, tolerate repeats and raise on uncertainty."""

    def __init__(self, store: Path, manifest: Path, window: Path, release: str, services):
        core.check(store, "codex")
        core.private_dir(window)
        self.store, self.manifest, self.window, self.release = store, manifest, window, release
        self.services = services
        self.pending = store / "pending.json"
        self.fence = store / "service.json"

    def _run(self, run):
        return self.store / "runs" / ("switch-" + _id(run) + ".json")

    def status(self, run):
        return core.read(self._run(run))

    def _save(self, run, result):
        value = {**result, "run_id": run, "release": self.release}
        core.write(self._run(run), value)
        return value

    def _amendment(self, run):
        return self.window / ("codex-" + _id(run) + ".json")

    def _resume_workers(self, record):
        run = record["run_id"]
        require(
            record["release"] == self.release and core.sha(self.manifest) == record["manifest"],
            "changed_binding",
        )
        try:
            require(
                record["workers"] and len(set(record["workers"])) == len(record["workers"]),
                "invalid_worker_inventory",
            )
            self.services.verify_server(core.read(self.manifest))
            for unit in record["workers"]:
                self.services.ensure_worker(unit, self.release)
        except Exception:
            return self._save(
                run,
                dict(
                    record, outcome="inspection_required", exit_code=2, reason="service_unconfirmed"
                ),
            )
        result = self._save(run, record["intended"])
        self.fence.unlink()
        core.sync(self.store)
        return result

    def _service(self, pending, intended, digest):
        run = pending["run_id"]
        record = dict(
            run_id=run,
            phase="service_pending",
            outcome="service_pending",
            reason="workers",
            release=self.release,
            exit_code=2,
            workers=pending["workers"],
            intended=intended,
            manifest=digest,
        )
        if digest == pending["amendment"]["new"]:
            core.write(
                self.store / "active.json",
                dict(
                    active=pending["new"], previous=pending["old"], run_id=run, release=self.release
                ),
            )
        core.write(self.fence, record)
        self._save(run, record)
        self.pending.unlink()
        core.sync(self.store)

    def _predecessor(self, original, obj):
        if original == pin(self.store, obj):
            return True
        # Before activation the manifest still names the original native file.
        # A later deliberate rollback must use the verified store seed.
        if os.path.lexists(self.store / "active.json"):
            return False
        path = Path(original["path"])
        return (
            path.is_absolute()
            and path.resolve() == path
            and path.is_file()
            and not path.stat().st_mode & 0o222
            and os.access(path, os.X_OK)
            and original["sha256"] == obj["entry_sha256"] == core.sha(path)
            and gate.evidence(self.store, self.release, obj, obj, gate=None)["outcome"] == "passed"
        )

    def _recover(self, pending, lock_fd):
        run = pending["run_id"]
        before = base64.b64decode(pending["before"], validate=True)
        change = pending["amendment"]
        require(
            change["release"] == self.release
            and pending["window"] == str(self.window)
            and _digest(before) == change["old"],
            "changed_binding",
        )
        current = core.sha(self.manifest)
        require(current in (change["old"], change["new"]), "foreign_manifest")
        committed = self._amendment(run)
        if os.path.lexists(committed):
            require(core.read(committed) == change and current == change["new"], "uncertain_commit")
            self._service(pending, pending["success"], current)
            return
        require(
            self._predecessor(core.decode(before)["codex_binary"], pending["old"]), "rollback_pin"
        )
        retained = current == change["old"] and self.services.retained_server()
        if not retained:
            self.services.stop_workers(pending["workers"])
            self.services.stop_server()
            require(core.sha(self.manifest) == current, "foreign_manifest")
            if current != change["old"]:
                core.replace(self.manifest, before)
        previous = core.read(self.manifest)
        require(core.sha(self.manifest) == change["old"], "changed_manifest")
        if not retained:
            self.services.ensure_server(previous, lock_fd=lock_fd)
        self.services.verify_server(previous)
        require(core.sha(self.manifest) == change["old"], "changed_manifest")
        self._service(
            pending,
            pending.get("restoration", terminal("interrupted", "restored", 1)),
            change["old"],
        )

    def _switch(self, run, old, new, workers, rollback, allowed, lock_fd):
        previous = core.read(self.manifest)
        before = self.manifest.read_bytes()
        require(
            len(before) <= 16384
            and previous["hub_git_sha"] == self.release
            and self._predecessor(previous["codex_binary"], old),
            "wrong_predecessor",
        )
        target = dict(previous, codex_binary=pin(self.store, new))
        after = json.dumps(target, sort_keys=True).encode() + b"\n"
        require(len(after) <= 16384 and not os.path.lexists(self._amendment(run)), "invalid_target")
        amendment = dict(
            sequence=1 + len(list(self.window.glob("codex-*.json"))),
            run_id=run,
            release=self.release,
            old=_digest(before),
            new=_digest(after),
            previous=old["sha256"],
            candidate=new["sha256"],
        )
        pending = dict(
            run_id=run,
            workers=workers,
            window=str(self.window),
            old=old,
            new=new,
            before=base64.b64encode(before).decode(),
            amendment=amendment,
            success=terminal("verified", "rolled_back" if rollback else "promoted"),
        )
        core.write(self.store / "selections" / (run + ".json"), amendment)
        core.write(self.pending, pending)
        self.services.stop_workers(workers)
        self.services.stop_server()
        if not self.services.check_state(old, new):
            pending["restoration"] = terminal("snapshot_inconclusive")
            core.write(self.pending, pending)
            self._recover(pending, lock_fd)
            return
        require(allowed() and core.sha(self.manifest) == amendment["old"], "precondition_changed")
        require(target["codex_binary"] == pin(self.store, new), "changed_object")
        core.replace(self.manifest, after)
        try:
            self.services.ensure_server(target, lock_fd=lock_fd)
            self.services.verify_server(target)
        except Exception:
            name = f"{self.release}-{old['sha256']}-{new['sha256']}.json"
            if not rollback:
                core.write(
                    self.store / "quarantine" / name,
                    dict(
                        schema=1,
                        release=self.release,
                        previous=old["sha256"],
                        candidate=new["sha256"],
                        outcome="quarantined",
                        reason="post_check",
                    ),
                )
            raise
        require(core.sha(self.manifest) == amendment["new"], "foreign_manifest")
        core.write(self._amendment(run), amendment)
        self._service(pending, pending["success"], amendment["new"])

    def change(self, run, old, new, *, allowed, rollback=False):
        """Run once or resume. Never roll back a committed version on a worker failure."""
        path = self._run(run)
        if os.path.lexists(path):
            saved = self.status(run)
            require(saved["release"] == self.release, "foreign_run")
            if saved["phase"] == "finished":
                if os.path.lexists(self.fence) and core.read(self.fence)["run_id"] == run:
                    self.fence.unlink()
                    core.sync(self.store)
                return saved
        for path in (self.pending, self.fence):
            if os.path.lexists(path):
                require(core.read(path)["run_id"] == run, "other_run_pending")
        if not os.path.lexists(self._run(run)):
            self._save(
                run,
                dict(phase="started", outcome="service_pending", exit_code=2, reason="starting"),
            )
        try:
            if os.path.lexists(self.pending) or not os.path.lexists(self.fence):
                with core.lock(self.store, exclusive=True) as lock_fd:
                    if os.path.lexists(self.pending):
                        self._recover(core.read(self.pending), lock_fd)
                    else:
                        if not allowed():
                            return self._save(run, terminal("outside_window"))
                        require(
                            old != new
                            and (
                                rollback
                                or core.stable(new["version"]) > core.stable(old["version"])
                            ),
                            "wrong_direction",
                        )
                        if rollback:
                            confirmed = core.read(self.store / "active.json")
                            require(
                                confirmed["active"] == old and confirmed["previous"] == new,
                                "unknown_rollback",
                            )
                        else:
                            require(
                                new["admitted_at"] + core.DAY <= time.time(), "candidate_too_new"
                            )
                        proof = gate.evidence(self.store, self.release, new, old)
                        if proof["outcome"] != "passed":
                            return self._save(run, terminal(proof["outcome"], "refused", 3))
                        workers = self.services.preflight(old)
                        if not workers or not allowed():
                            return self._save(run, terminal("busy_or_outside_window"))
                        try:
                            self._switch(run, old, new, workers, rollback, allowed, lock_fd)
                        except Exception:
                            if not os.path.lexists(self.pending):
                                raise
                            self._recover(core.read(self.pending), lock_fd)
            return self._resume_workers(core.read(self.fence))
        except Exception as error:
            if os.path.lexists(self.pending) or os.path.lexists(self.fence):
                return self._save(
                    run,
                    dict(
                        phase="inspection",
                        outcome="inspection_required",
                        reason="unresolved",
                        exit_code=2,
                    ),
                )
            if isinstance(error, BlockingIOError):
                return self._save(run, terminal("busy"))
            return self._save(run, terminal("precondition", "refused", 3))
