# Nightly Hub admission

Stage 1a reads one exact prepared plan and outputs a private, deterministic JSON
ticket. The installation keeps the plan and release artifacts under the
existing deployment retention rules. [ADR 0117](../decisions/0117-nightly-hub-admission-evidence.md)

```sh
python3.12 -I -B scripts/hub_deploy_ticket.py \
  --installation /home/example/private/installation.json \
  --plan /home/example/private/ops/plan-example \
  --plan-sha256 PLAN_SHA256
```

Pass the plan SHA-256 printed by `hub_deploy plan --nightly --release TAG`. Read the same ticket again
with its exact `--ticket-sha256`. Readback performs local verification and
outputs JSON on success. It only inspects saved inputs and the loaded service
configuration. The candidate must include the native `release-manifest
backup-inputs` reader. Plans made before asset catalogs were bound need a fresh
explicit preparation. Candidate selection, release provenance, hosted gates and
the rollback rehearsal remain prerequisites owned by the release procedure.
[Deployment procedure](HUB_DEPLOY.md)

The output contains `ticket` and its `sha256`. All ticket and projection digests
use SHA-256 of canonical UTF-8 JSON, with sorted keys, no optional whitespace
and non-ASCII characters unescaped. `before_sha256` binds `before`. Base
must implement that record's `projection_version`. The record contains the active manifest and its artifact and snapshot identities, primary
and worker config digests, registry, schema, database inventory and configured
Hub service commands. Commands come from systemd's structured `ExecStartEx`
readback and are represented by digests of their argv arrays. The profile
requires simple single commands in the managed release. The ticket also
carries the exact target and compatible rollback assets, sealed runtime pins,
expected post-switch backup inputs and the saved plan's managed file changes.
The plan also pins the sealed previous runtime and the loaded systemd fragments,
drop-ins and environment files. Ticket readback refuses drift in these inputs.
Configuration bytes, process arguments and environment values stay private to
their owners. A rollback pauses ticket production until the installation has
another accepted window.

## Archived backup evidence

The archive adapter builds the same `before` projection from its verified
inputs and archived evidence. It writes `hub_baseline_sha256` into its format 1
archive manifest before sealing it. It derives that digest from the inputs it
actually archived and validated. The ticket supplies the expected value for
comparison.

The verifier uses the current invocation's run ID and the runner's independently
recorded start time. It resolves that run inside the configured private runs
directory and checks that its receipt completed during that invocation. A
previous run cannot qualify even when its baseline is identical. It reads that run's `SUCCESS.json`, checks the two snapshot IDs and
positive artifact coverage, and requires the digest of `bundle/manifest.json`
to match the receipt. It then compares the archived baseline digest with the
ticket and returns the success receipt's exact digest for later binding.
Missing retained evidence, legacy manifests lacking the baseline digest,
degraded coverage and malformed or mismatched evidence refuse. The external
runner owns verification of its archive and publication of terminal success.
The verifier uses local evidence under the trusted installation model.

## Executor acceptance

Stage 1b must reproject the exact ticket and validate its run receipt under the
deployment lock before effects. The maintenance-aware executor must durably
bind the run ID, ticket, plan and receipt to a single window before the first
effect. A repeat or lost response must read the original window. The deadline
must allow recovery after effects begin. A separate observer must report the
confirmed outcome and pin the verified in-window manifest and SQLite snapshot
for readback after convergence. Exercise interruptions, refusal on drift,
confirmed rollback with retained state, and lost output on the isolated stand
before installing a scheduler.

## One backup run

Use `scripts/hub_deploy_nightly.py` with the Python environment of the reviewed
executor. Run the executor outside every unit in the restart set. The archive
runner chooses the prepared plan and records its own run ID and start time.
After the terminal backup receipt is published, pass the same arguments to
each operation:

```sh
python -I -B scripts/hub_deploy_nightly.py ACTION \
  --installation /home/example/private/installation.json \
  --plan /home/example/private/ops/plan-example \
  --plan-sha256 PLAN_SHA256 --ticket-sha256 TICKET_SHA256 \
  --runs-dir /home/example/private/archive-runs \
  --run-id 20261128T021505Z-12345678 --run-started-at 1795832105
```

- `execute` also takes `--deadline` (Unix seconds) and `--recovery-reserve`
  (seconds). Forward service and file effects stop at the deadline minus the
  reserve. After stopping the monitor timer, the executor polls for an in-flight
  monitor to finish. The polling limit is 60 seconds, evaluated between systemd
  reads. The forward cutoff also bounds each read. Before stopping application
  services, the executor checks the timer, monitor and Hub work again.
  If polling times out, the application services are still running. Recovery
  attempts to restore the timer's original state. If the monitor is still busy,
  the window requires inspection. Once the monitor is idle, use explicit
  recovery and independent observation as described below.
  The same lock remains held during recovery. The budget must cover
  the measured installation topology and a rollback. When the restart set
  includes Hermes Gateway, pass the canonical `--gateway-home` used by that
  Gateway. The executor verifies the Gateway's peer and pending work through
  its local read-only control protocol and journals.
- `observe` runs in a separate process. It verifies the terminal journal,
  configured service inputs, component revisions, native socket custody,
  monitor and timer policy. For a successful switch it pins the original
  manifest and the SQLite snapshot from that window. It writes the confirmed
  result atomically in that window. It can be repeated if the executor's
  output was lost.
- `status` reads the saved observation and reports contention or a window
  awaiting inspection. A saved result describes its original window. Before
  re-pinning use the archive owner's passive check of current installed inputs.
- `recover` is an explicit operation on the newest interrupted window. Give
  it a fresh `--deadline` and the original `--gateway-home` if applicable. It
  rechecks custody and the saved inventory, restores the previous release and
  keeps live SQLite writes. Invoke `observe` again after recovery.

Each operation emits one JSON result. Exit `0` means `ACCEPTED`, `1` means
`ROLLED_BACK`, `2` means `INSPECTION_REQUIRED`, and `3` means `REFUSED`.
Require the matching JSON result and exact run binding before acting on a
confirmed outcome. A missing result requires inspection. A fresh execution with
a published window requires observation. A repeated
execution of the same run returns the recorded status without starting a new
window. Unknown results, failed observation and rollback pause scheduled
changes. Keep the window and both sets of pinned artifacts.

Exercise the exact executor and a compatible Base-produced receipt on the
isolated stand before enabling a timer. Measure the forward and recovery
budgets there. The archive runner owns timer activation and downstream
re-pinning.
