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

After an accepted schema migration, the installed manifest still names the
snapshot taken **before** that migration. Its schema may be older only when
the accepted plan, the original journal-bound manifest and the verified
snapshot agree on that history. Configuration amendments retain that snapshot.
The live databases, installed target, next release and next rollback must
still agree on the current schema. An older snapshot never authorizes a new
migration or a database restore.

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
  Starting the monitor oneshot waits for a fresh successful invocation, for
  at most 120 seconds in either direction. Other commands retain the 45-second
  limit. Both waits are capped by the time left in the current phase; a
  forward check cannot spend the recovery reserve. A client timeout does not
  prove that systemd cancelled the job.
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
  rechecks custody and the saved inventory before restoring the previous
  release, keeping live SQLite writes. A fresh deadline does not authorize
  another attempt. After cutover, a prior restoration start blocks another
  stop cycle. Before or after cutover, an attempted restoration monitor or a
  legacy monitor intent with no known role blocks replay. Only a recorded
  non-dispatch cancels an intent. A forward monitor is a separate attempt.
  On refusal, preserve the running services and inspect the window; do not
  infer recovery from a late monitor result. Invoke `observe` again after recovery.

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
budgets there. Include a slow successful monitor in both phases, late completion
after timeout and explicit recovery after an interrupted restoration. Verify
that no restored unit is stopped again. The archive runner owns timer activation and downstream
re-pinning.

## Evening selection

The opt-in selector uses a fixed, stand-qualified tooling release. Build the
kit once at its final path under the user's data directory,
`agents-projects-hub-nightly/releases/KIT`. Install its verified release wheel
and its exact hash-locked dependencies in `venv`, including a private copy of the Python
interpreter. Copy the kit release's verified `release-info.json` to
`ops/qualified-release-info.json` before sealing. The executor, observer and recovery
verify the tree before effects. The package and metadata must identify the same
clean build. Under `ops` install the same revision's `hub_nightly_select.py`,
`hub_deploy.py`, `hub_handoff_compat.py`, `hub_claude_store.py`, `hub_claude_restore.py`,
`hub_deploy_ticket.py`, `hub_deploy_nightly.py`, `verify-recovery-capsule.py` and
`publish-recovery-capsule.py`. The deployer imports both Claude modules even
when the store is disabled. Before sealing, run the selector, deployer and
nightly executor with the kit's own `venv/bin/python -I -B` and `--help`
from outside the source checkout to catch missing imports. Seal the complete version with
`hermes_codex_router.runtime_release seal`. Configure its exact tree digest on
both sides after the joint stand run. Keep it available for outstanding windows
through recovery. The [paired handoff gate](../decisions/0131-paired-handoff-rollback.md) needs
this kit or a newly qualified successor. Older toolchains do not enforce it.
[Project routing entry](../decisions/0133-project-routing-entry.md) needs a separately
qualified kit that understands `project-reader`; the reader bridge kit refuses it.
[Independent topics](../decisions/0134-topic-recipients.md) require a `topic-reader` kit.
A ticket checks the release pair and retained work. The switch rechecks both;
interrupted recovery stays bound to its original toolchain. A confirmed
rollback revision alone does not prove that the next input is safe.

The private selector config `nightly-selection.json` has an absolute
`installation`, `selection`, `pause_file`, `capsules` (the neutral recovery
capsule root), IANA `timezone` and `toolchain_sha256`. The timer template
`agents-projects-hub-nightly-select@.timer` takes the qualified kit directory name as its instance and runs at 21:00 local time.
The user manager's timezone must match the configured zone. The qualified
kit needs read access to the configured GitHub repository, release assets and
Actions artifacts, and the same local staging tools as the attended planner.

The release workflow uploads its exact checksum catalog as an immutable
Actions artifact keyed by run attempt. The selector checks the successful
tag-push workflow and its exact-commit validation jobs, then compares that
artifact with the downloaded release before executing any candidate code.
Missing or expired evidence requires supervision. A change in storage formats,
configuration or credential semantics, feature defaults or service command
semantics must bump the corresponding positive compatibility epoch in
`config/nightly-compatibility.json`, including changes within
an otherwise compatible SQLite schema. A source reviewer can qualify a code change by including
the reviewed `source_sha256` in that same change. Compute it with
`python scripts/nightly_source_contract.py` after preparing the source and epochs.
The fingerprint covers tracked and new nonignored release inputs, executable
modes and the epochs, excluding tests, documentation and exact version literals
in release bookkeeping. New files count by default. A stale declaration leaves
the release eligible for attended deployment only. It also cannot serve as the
installed baseline for the next unattended update: install a later declared
baseline with attendance, never amend a published catalog. Ordinary tagging and the evening
timer require no per-release attestation. The installed, candidate and kit releases
must all agree on the semantic epochs, schema, packaged services and dependency lock.
In v0.11.57 the default recipient changes from a topic selection to a project
selection (feature-defaults epoch 4). The first transition from topic routing
requires attendance on schema 63 with the project-aware deployer. Do not use the
previous kit or combine that entry with a migration. Later unattended updates
require a matching baseline and joint kit qualification. Returning to independent
topics changes feature defaults to epoch 5. Install that baseline with attendance
before considering unattended updates within epoch 5.

The first release supporting the owner installation route (v0.11.59) uses
configuration semantics epoch 2. Install it with attendance and the route
absent. Keep the listener off until the separate local opt-in and qualification.

The one-press installer changes configuration semantics to epoch 3. Bootstrap
with attendance and the listener stopped. An existing topic pin remains
narrow. Qualify a matching kit before resuming unattended selection.

Version 0.11.61 introduces the recovery journal (storage epoch 3) and the
default topic recovery path (feature-defaults epoch 6). The 63 to 64 upgrade
requires attendance and the separate 0.11.60 rollback. Do not select that
rollback as an install target. Reserve feature-defaults epoch 7 for its
disabled capabilities. Qualify a matching kit and archive reader
before considering later unattended updates.

Version 0.11.62 keeps the 0.11.61 epochs and adds only the deployer rule
of ADR 0137. Use it, not 0.11.61, for the attended 63 to 64 upgrade with the
0.11.60 rollback.

The worker reservation, return evidence and archive arguments require
storage epoch 6 and configuration semantics 5. Worker changes themselves
stay attended. A forward install after a verified return also stays attended.
Feature defaults 8 includes retained Claude transcripts. A session without
a period saves 36500 days on first launch. A rollback does not remove that
setting. An explicit period survives private file replacement. Invalid or
unwritable settings that need a change refuse launch before the turn starts.
Check private archive coverage and space before the attended bootstrap.
Use an installation with a declared baseline and a worker-aware kit before
resuming unattended updates. Never republish a stale declaration.

A new epoch requires qualification of a new kit. Repeating capsule activation after
a lost observation verifies the same generation before recording the outcome. Keep the
recovery checkout and archived rollback wheels for retained plans.

The handoff uses format 2. Both parties flock `SELECTION.lock` (0600, stable
inode) just for atomic replacement or snapshotting. The writer also holds
a separate preparation lock and first publishes an explicit skip. Common
fields are `format`, `night_date` (local YYYY-MM-DD), `issued_at`, `valid_from`,
`expires_at` (integer Unix seconds), `toolchain_sha256`, `state` and `reason`.
A `ready` record adds exactly `tag`, `git_sha`, `plan_dir`, `plan_sha256` and
`ticket_sha256`, with reason `qualified`. A `skip` carries no plan.
The archive runner independently derives the allowed times from its own local
date and zone: issuance during the previous evening from 18:00 to midnight,
use from 03:00 inclusive to 05:20 exclusive. Missing or ambiguous local
times, old formats, failed locking, kit mismatch or a selection outside that
window skip Hub while the backup proceeds. Recheck expiry before the first
effect, cap the forward deadline and retain the captured binding for recovery.
The independent observer activates the verified recovery guide of an accepted
transition. The archive owner confirms adoption with a final passive readback
and retains the morning receipt. [ADR 0123](../decisions/0123-model-free-nightly-release-selection.md)


Retain catalogs, source checkouts and plans referenced by any selection, backup or
recoverable window. The external consumer owns the release of archive pins.
Unused and superseded preparation artifacts are covered by the
[upkeep sweep](UPKEEP.md#3-own-leftovers); the timer never deletes recovery evidence.

## Schema 65 transition

Schema 65 introduces private recipients and notice claims (storage epoch 7).
Versions 0.11.73 and 0.11.74 use feature-defaults epoch 9. Their distinct rollback
0.11.72 reserves epoch 10 for disabled private recovery, cleanup and loss
declarations. The first transition requires attendance and a qualified
archive reader. Never use the rollback as an install target.

## Supervised recovery

[ADR 0141](../decisions/0141-supervised-nightly-recovery.md) introduces a
separate opt-in Python interface in `scripts/hub_supervised_nightly.py`.
The existing CLI and existing archive runner do not select it. Replacing only
the Hub wheel cannot change the executor or watchdog. Qualify a new sealed
kit with the archive runner before enabling this path. Keep the prior kit for
old windows. Never mix the two observers or run a second adoption loop.

1. The archive owner retains the existing selection, successful backup, run
   lock, exact request, toolchain verification and pause policy. Use the same
   private consumer description as the manual gate. Keep the notification
   destination pinned independently of Hub. Qualify both exact release SHAs
   with the polling barrier, including every direct-message service. Reject a
   different service topology, a migration or a missing proof.
   For [personal workspaces](PERSONAL_CHATS.md), qualify the exact same
   registrations on both releases. Reject a reader that ignores them. The
   Controller, Codex and each registered provider must hold the shared
   database marker independently. An unregistered direct poller keeps its
   own marker. Keep earlier direct-message databases in the backup inventory
   for their saved offsets even when no process polls against them.
2. Arm a separately supervised observer outside the restart set before
   starting the forward service. Give it the exact immutable request,
   consumer and a fresh `SupervisedMaintenance` with the verified Gateway home,
   bounded runner, sleep and budget hooks. Its entry on first run and every
   restart is `watch`. The host's bounded `executor_finished` reports only
   confirmed termination of the one assigned service. A missing window
   permits no recovery. Use a finite observation budget covering startup,
   forward and restoration work, archive checks and poll confirmation.
3. Use a separate fixed, non-restarting service whose main process calls
   `SupervisedMaintenance.supervise` with the service name, consumer, qualified
   reader pair in installed and target order, and the host's `observer_ready`.
   That callback must verify the independent process and its exact run, plan,
   ticket and consumer digests. Only literal true admits it. Pass that adapter
   to the ordinary `hub_deploy_nightly.execute` once. Preserve the existing
   deadline, recovery reserve, SIGTERM handling and toolchain pin.
4. The observer reads the original window, executor identity, cgroup, pending
   jobs, native custody and saved evidence. It may restore an interrupted
   switch once. For a staged release it verifies the running inventory,
   loaded commands, installed files and snapshot with polling held. It uses
   the archive owner's `check`, at most one fenced `adopt --observed-release`
   and a fresh exact check outside the deployment lock. On return it checks
   the original archive pin. It rechecks the process cohort and releases only
   recorded holds. A fresh successful Controller poll and closed hold
   descriptors are required. This does not prove delivery of a user message
   or a successful direct-message poll on every bot.
5. The host's `notify` must send the bounded outcome independently, persist
   the exact positive delivery receipt and return its SHA-256 only on
   confirmation. A lost reply leaves an attempted notice. Keep private
   evidence under the window and the gate's per-request watch directory.
   On interruption, rollback, lost evidence or unconfirmed archive, pause
   future switches under the original archive policy. Do not clear a pause,
   relaunch, restore a database or infer permission from a file.

Run `tests.test_supervised_nightly` for isolated fault coverage. Before the
first activation, exercise the real service manager, independent observer
restart, archive runner and consumer together on a disposable stand. Include
loss before and after cutover, pending jobs, a changed boot, loss during
restoration and archive adoption, a partially released poller set and failed
notification. Confirm the morning report, retained SQLite work, independent
alert and actual Telegram reception separately. The host supplies the service
definitions and the approved notification channel.

Schema 66 widens the accepted kinds of incoming material (storage epoch 8).
The rollback build 0.11.75 reserves feature-defaults epoch 11. It uses the
previous CLI and preserves document files. The install build 0.11.76 uses
feature-defaults epoch 12 for scoped Antigravity execution, configuration
semantics 6 for worker count, timeout and optional personal chats, and
service commands 5 for the extra worker template. Require an attended transition and a compatible
archive consumer. Keep extra workers and the longer budget opt-in.

Version 0.11.84 retains schema 66 and uses configuration semantics 7 for
the optional ACP client, route and questions. It uses feature-defaults epoch 13. On projects with topic
worktrees, the owner’s project direct chat can now run alongside those
worktrees without further configuration. General and the direct chat still
share the main checkout. Use an attended transition from 0.11.76 and
qualify the matching kit before unattended updates. Drain work, resolve
uncertain Claude jobs, close native clients and revert the optional ACP
configuration before returning to 0.11.76. Keep the native history. Do not
use either wheel on schema 67 or later.

Version 0.11.86 uses storage epoch 9 for the combined schema-69 reader.
Keep configuration semantics 7. Feature defaults 14 designate the restricted
rollback and 15 designate the install build. Do not select the restricted
reader as a forward target. Qualify the release pair and the archive
consumer for an attended migration before any subsequent nightly use.

### Attend an interrupted supervised return

Include `scripts.hub_supervised_nightly`, `scripts.hub_supervised_return` and
`scripts.hub_archive_gate` in the qualified importable kit alongside the
nightly executor. Check imports with its isolated interpreter before sealing.
Keep the original toolchain for each open window. Never transplant a new
helper into an older kit.

1. Keep the schedule paused. Preserve the window, journal, per-request watch
   directory and both service inventories before another observation. Read
   `supervision-blocked.json` for the first refusal and
   `supervision-latest.json` for the latest refusal at each location. The
   watch result includes `first_reason` when blocked. Use `inspect_status`
   for passive status. A watch can act.
2. Stop here for a changed or missing hold, a torn journal, an uncertain
   monitor launch or a missing process with a recorded start. Keep the
   original evidence and seek independent inspection. Never substitute a
   matching file, remove a hold by hand or edit the journal.
3. For an interrupted return after the old files and the manager reload
   are durable, establish that the previous observer has exited. Under the
   archive owner's original run lock, call
   `scripts.hub_supervised_return.complete_return(inst, request, budget, maintenance, consumer, notify=notify)`
   locally with the same bound request and consumer, a fresh
   `SupervisedMaintenance`, bounded recovery budget and independent notifier.
   Never wire this call to a timer or to observer restart. It checks the
   recorded order, existing processes and held pollers, then starts only
   services without a recorded attempt. If interrupted again during those
   starts, inspect the original window again. Each service invocation is
   pinned at its first attended inspection and must match on later inspections.
   After the starts, allow the normal bounded wait for status to converge. A return already at `ROLLED_BACK` needs only `watch`.
4. Require an independently matching baseline archive, released descriptors,
   a fresh Controller poll and the final receipt. Keep the pause even on a
   successful return. For `AWAITING_ARCHIVE` use the supervised observer only.
   After an attempted hand-off it can only check for an exact match. A
   permanent mismatch requires the archive owner's investigation. Manual gate
   verification cannot settle this window. Never retry adoption or infer that
   a write failed from a timeout.

On a disposable stand, interrupt the first, a middle and the last service
start after process creation. Confirm one start per service and a retained
post-switch SQLite row. Repeat before process creation, with a pending job,
a replaced hold and a lost monitor result. Require a blocked outcome for
each ambiguous case. Save the first and subsequent reports separately.
