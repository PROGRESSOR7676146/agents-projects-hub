"""Explicit local completion of a supervised same-schema return. Never called by watch."""

from __future__ import annotations

import os
from pathlib import Path

from scripts import hub_supervised_nightly as observer

deploy = observer.deploy
need = deploy.need
ROLE = "old_runtime"
START = "start:" + ROLE + ":"


def complete_return(inst, request, budget, maintenance, consumer, *, notify):
    """Inspect the interrupted start sequence, then use the usual archive and poll gates."""
    return observer._finalize(inst, request, budget, maintenance, consumer, notify, _finish)


def _start_history(rows, plan, order):
    """Only a prefix of the original ordered starts can be reconciled by observation."""
    phases = [row["phase"] for row in rows]
    required = ["nightly_cutover", "rollback_started", "rollback_target"]
    need(
        rows[0].get("supervised") is True
        and [p for p in phases if p in required] == required
        and not set(phases).intersection(
            (*deploy.WINDOW_DONE, observer.PENDING, "RECOVERY_REQUIRED")
        ),
        "not an interrupted supervised return",
    )
    index = phases.index("rollback_target")
    target = rows[index]
    need(
        target["target"] == ROLE
        and target["git_sha"] == plan[ROLE]["git_sha"]
        and target["schema"]
        == plan["state_schema"]
        == plan.get("state_schema_before", plan["state_schema"]),
        "return target changed",
    )
    reloads = [
        n for n, row in enumerate(rows) if n > index and row.get("effect") == "daemon-reload"
    ]
    need(
        len(reloads) == 2
        and reloads[1] == reloads[0] + 1
        and [phases[n] for n in reloads] == ["before", "after"]
        and not any(
            row.get("effect", "").startswith((START, "monitor:" + ROLE))
            or row.get("effect") == "monitor"
            for row in rows[: reloads[1]]
        ),
        "return reload or prior effects unconfirmed",
    )
    attempted = []
    observed = {}
    pending = None
    for row in rows[reloads[1] + 1 :]:
        phase = row["phase"]
        if phase == "attended_return":
            current = row["running"]
            need(
                set(current) == set(attempted) and observed.items() <= current.items(),
                "return cohort changed",
            )
            observed = current
            pending = None
        elif phase == "before":
            need(
                pending is None
                and len(attempted) < len(order)
                and row["effect"] == START + order[len(attempted)],
                "ambiguous return effect",
            )
            attempted.append(order[len(attempted)])
            pending = row["effect"]
        else:
            need(
                phase == "after" and pending is not None and row["effect"] == pending,
                "ambiguous return result",
            )
            pending = None
    return attempted, observed


def _inspect(window, data, plan, rows, maintenance):
    before = data["nightly"]["ticket"]["before"]
    baseline = data["nightly"]["maintenance"]
    need(not os.path.lexists(window / "ingress-release.json"), "ingress release already attempted")
    need(deploy._private_bytes(window / "journal.jsonl").endswith(b"\n"), "torn return journal")
    observer._require_closed(window, rows, maintenance.pollers)
    observer.nightly._match_files(plan, "before")
    need(deploy._live_schema(plan["installation"]) == plan["state_schema"], "live schema changed")
    deploy._bound_digest(plan["old_wheel"], plan["old_wheel_sha256"])
    for key in ("installation_manifest", "state_backup"):
        descriptor = before[key]
        need(
            observer.ticket.file_ref(Path(descriptor["path"]))["sha256"] == descriptor["sha256"],
            "archive baseline changed",
        )
    deploy._check_runtime(maintenance.runner, plan[ROLE], "return runtime changed")
    deploy._guard_rollback(plan, maintenance.runner)
    deploy._check_store_pairs(plan["installation"], Path(data["plan_dir"]), plan, (ROLE,))
    deploy._check_window_dependencies(plan, maintenance.manager)
    deploy._verify_config_only(plan, maintenance.manager, data["untouched"], ROLE)
    maintenance._load_profile()
    maintenance.initial = baseline["initial"]
    maintenance.native = baseline["native"]
    maintenance.role = ROLE
    maintenance.recovering = True
    need(maintenance._native(check_binary=True) == maintenance.native, "native custody changed")
    if baseline.get("gateway_home") is not None:
        need(baseline["gateway_home"] == str(maintenance.gateway_home), "Gateway home changed")
    maintenance._quiescent()
    maintenance._verify_loaded(window, plan, ROLE)
    observer.nightly._verify_inputs(plan, maintenance, before)
    need(
        observer._pollers(plan, maintenance.runner, before["databases"]) == maintenance.pollers,
        "changed polling assignments",
    )


def _finish(window, data, plan, rows, maintenance, budget):
    budget.remaining()
    order = (*maintenance.consumers, *maintenance.admissions)
    attempted, prior = _start_history(rows, plan, order)
    _inspect(window, data, plan, rows, maintenance)
    need(
        maintenance._observe(maintenance.timer)
        == maintenance._observe(maintenance.monitor)
        == "inactive",
        "monitor or timer unsettled",
    )
    for unit in order:
        expected = "active" if unit in attempted else "inactive"
        need(maintenance._observe(unit) == expected, "return start not reconciled: " + unit)
    pins = observer._pins(rows, maintenance.pollers)
    pollers = {unit: db for unit, db in maintenance.pollers.items() if unit in attempted}
    running = observer._check_cohort(window, maintenance, pollers, pins, None, services=attempted)
    need(prior.items() <= running.items(), "earlier return service replaced")
    for unit in attempted:
        maintenance._ready(unit)

    def guard(boundary):
        budget.before_effect(boundary)
        observer._require_closed(window, rows, maintenance.pollers)
        need(
            all(maintenance.manager.identity(unit) == pin for unit, pin in running.items()),
            "return service replaced",
        )

    maintenance.started = {(unit, ROLE) for unit in attempted}
    maintenance.check_budget = guard
    guard("before:attended_return")
    deploy._journal(window, "attended_return", running=running)
    need(maintenance.start(window, plan, ROLE), "return monitor incomplete")
    # Match the ordinary return's bounded convergence wait. The observer then
    # independently verifies custody, monitor, timer and services before release.
    deploy._verify(
        plan[ROLE],
        plan,
        maintenance.manager,
        maintenance.runner,
        data["untouched"],
        maintenance.sleep,
        schema=plan["state_schema"],
        role=ROLE,
    )
    guard("after:attended_return")
    deploy._journal(window, "ROLLED_BACK")
