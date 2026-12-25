"""Independent readback for an attended personal window. Never dispatch or reopen."""

from __future__ import annotations

import os
import time
from pathlib import Path

from scripts import hub_archive_gate as gate
from scripts import hub_deploy as d
from scripts import hub_personal_window as window
from scripts.hub_deploy import need
from scripts.hub_worker_window import digest


def _hash(value):
    return digest(d.canonical_document(value))


def _match(hold, operation, generation):
    need(hold and hold.get("state") == "personal", "no personal hold for confirmation")
    binding = window._binding(hold["reservation"])
    need(
        type(generation) is int
        and binding["generation"] == generation
        and binding["operation"] == operation,
        "different personal operation or generation",
    )
    return binding


def inspect(installation, *, operation, generation):
    """Inspect under the deploy lock without advancing the operation or calling the archive."""
    with d._lock(installation):
        path = d._personal_receipt_path(installation, operation)
        hold = gate._read_hold(installation)
        tag = gate._hold_path(installation).with_name("personal-hold.kind")
        tagged = os.path.lexists(tag)
        if tagged:
            need(
                d._private_bytes(tag) == b"personal" and tag.stat().st_nlink == 1,
                "invalid hold tag",
            )
        if not os.path.lexists(path):
            need(tagged, "missing personal hold tag")
            _match(hold, operation, generation)
            return dict(
                state="pending",
                operation=operation,
                generation=generation,
                staged="closure" in hold,
                opened="opening" in hold,
            )
        result = d._personal_receipt(installation, operation, generation)
        if hold is None:
            need(not tagged, "missing personal hold")
        else:
            # A surviving file can be the last half of an interrupted release.
            # Readable JSON alone cannot prove a different window took over.
            need(hold.get("state") == "personal", "unresolved archive hold")
            _held_bytes(installation, hold)
            binding = window._binding(hold["reservation"])
            if binding["operation"] == operation:
                need(
                    d._same(result["binding"], binding) and result["hold_sha256"] == _hash(hold),
                    "different held personal decision",
                )
                return dict(result, state="recorded")
            need(
                tagged
                and binding["generation"] > generation
                and isinstance(binding["operation"], str)
                and d._HEX.fullmatch(binding["operation"]),
                "unverified subsequent personal window",
            )
        return dict(result, state="confirmed")


def check_completion(installation, observer, *, operation, generation):
    """Read at the independent deadline or after executor loss. The host owns alert receipts."""
    try:
        result = inspect(installation, operation=operation, generation=generation)
    except BlockingIOError:
        return dict(state="busy", operation=operation, generation=generation)
    except (ValueError, OSError, TypeError, KeyError):
        result = dict(state="unknown", operation=operation, generation=generation)
    if result["state"] != "confirmed":
        observer.alert_once(operation, generation, result["state"])
    return result


def _polls(opening, observation):
    cohort = opening["cohort"]
    need(
        isinstance(observation, dict)
        and set(observation)
        == {"operation", "generation", "opening_sha256", "released_ns", "polls"},
        "invalid observer record",
    )
    polls = observation["polls"]
    released = observation["released_ns"]
    now = time.time_ns()
    need(
        observation["operation"] == opening["proof"]["operation"]
        and d._same(observation["generation"], opening["generation"])
        and observation["opening_sha256"] == _hash(opening)
        and type(released) is int
        and opening["verified_ns"] <= released <= now
        and isinstance(polls, dict)
        and set(polls) == set(cohort),
        "unbound personal poll evidence",
    )
    for unit, expected in cohort.items():
        row = polls[unit]
        need(isinstance(row, dict), "missing personal poll")
        success = row.get("success_ns")
        need(
            type(success) is int
            and released < success <= now
            and now - success <= 60_000_000_000
            and d._same(row, dict(expected, success_ns=success)),
            "stale or foreign personal poll",
        )


def _bound(path, pair, observer, consumer, hold, inst):
    source, target, _, _, state = window._bound(path, pair, consumer, hold, inst)
    request = hold["reservation"]["request"]
    opening = hold["opening"]
    proof = opening["proof"]
    original = {k: v for k, v in hold.items() if k not in ("opening", "closure")}
    need(
        d._same(opening["generation"], hold["reservation"]["generation"])
        and proof["operation"] == request["operation"]
        and proof["hold_sha256"] == _hash(original)
        and proof["sealed"] is True
        and proof["exclusive"] is True
        and d._same(opening["window"], d.last_window(inst)),
        "personal opening changed",
    )
    if proof["outcome"] == "applied":
        side = target
        identity = hold["handoff"]["request"]["target"]
        need(
            state == "ACCEPTED"
            and proof["pin"] == hold["handoff"]["after"]
            and d._same(gate.window_identity(target.read()["installation"]), identity),
            "different applied personal window",
        )
    else:
        side = source
        identity = request["source"]
        need(
            proof["outcome"] == "cancelled"
            and state in ("ROLLED_BACK", "UNOPENED")
            and proof["pin"] == hold["reservation"]["before"],
            "different personal cancellation",
        )
    side.check(path)
    need(
        d._same(identity, opening["identity"])
        and digest(d._private_bytes(Path(identity["manifest_path"]))) == identity["manifest_sha256"]
        and d._same(window._cohort(observer, side, path), opening["cohort"])
        and observer.check("opened", side) is True,
        "personal opening no longer verified",
    )


def _recheck(path, pair, observer, consumer, hold, inst, observation):
    opening = hold["opening"]
    if "handoff" in hold:
        root = Path(inst["ops_dir"]) / opening["window"]["id"]
        need(window._snapshots_match(root, hold), "personal snapshots changed")
    _bound(path, pair, observer, consumer, hold, inst)
    _polls(opening, observation)
    return _held_bytes(inst, hold)


def _held_bytes(inst, hold):
    raw = d.canonical_document(hold) + b"\n"
    pending = gate._hold_path(inst)
    need(
        d._private_bytes(pending) == raw and pending.stat().st_nlink == 1,
        "personal hold changed before release",
    )
    return digest(raw)


def confirm(path, pair, observer, consumer, *, operation, generation):
    """An independent observer reads existing evidence. It cannot perform archive closure."""
    inst = pair[0].read()["installation"]
    with gate._gate_lock(inst):
        with d._lock(inst):
            hold = gate._read_hold(inst)
            binding = _match(hold, operation, generation)
            need("closure" in hold, "personal closure not staged")
            _bound(path, pair, observer, consumer, hold, inst)
        opening = hold["opening"]
        closed = observer.closed(opening)
        need(
            d._same(closed, hold["closure"])
            and closed["closed"] is True
            and closed["pin"] == opening["proof"]["pin"]
            and closed["opening_sha256"] == _hash(opening),
            "independent archive closure differs",
        )
        window._check(consumer, opening["identity"])
        observation = observer.observe(opening)
        with d._lock(inst):
            held = _recheck(path, pair, observer, consumer, hold, inst, observation)
            receipt = d._personal_receipt_path(inst, operation)
            if not os.path.lexists(receipt):
                decision = dict(
                    operation=operation,
                    generation=generation,
                    binding=binding,
                    window=opening["window"],
                    outcome=opening["proof"]["outcome"],
                    hold_sha256=_hash(hold),
                    hold=hold,
                    observation=observation,
                )
                record = dict(decision=decision, sha256=_hash(decision))
                d._atomic_file(receipt, d.canonical_document(record), 0o600)
            saved = d._personal_receipt(inst, operation, generation)
            need(
                d._same(saved["binding"], binding)
                and saved["hold_sha256"] == _hash(hold)
                and d._same(saved["hold"], hold)
                and d._same(saved["window"], opening["window"])
                and saved["outcome"] == opening["proof"]["outcome"],
                "different personal confirmation",
            )
            d._sync_dir(receipt.parent)
            fingerprint = _hash(dict(decision=saved, sha256=_hash(saved)))
        # The external supervisor owns backup exclusion across both lock scopes.
        # No archive call may run under deploy.lock, including during recovery.
        need(
            observer.verify_held(operation, generation, held, fingerprint) is True,
            "archive has not verified held personal decision",
        )
        with d._lock(inst):
            _recheck(path, pair, observer, consumer, hold, inst, observation)
            need(
                d._same(d._personal_receipt(inst, operation, generation), saved)
                and digest(d._private_bytes(receipt)) == fingerprint,
                "personal decision changed before release",
            )
            gate._clear_hold(inst)
            return saved["outcome"]
