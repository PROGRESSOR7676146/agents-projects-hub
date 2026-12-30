# One-command Hub deployment: first source slice

The standalone tool now implements planning, a journaled deployment window,
status and recovery. Installed use, 2026-11-09: a forward schema migration
(55 → 56) exposed four service-manager gaps, fixed in source; recovery then
closed with `ROLLED_BACK`, and the next same-schema window was `ACCEPTED` with
every component converged on the release. The fixture tests remain the
regression evidence for each path.

Do not use standalone `apply` or `deploy` to execute a live restart: their
service stops bypass `MaintenanceWindow`, and their idle checks do not close
admission. Their journaled rollback does not replace the runbook's restoration.
Live restarts need a separately reviewed executor and an independent outcome
observer as required by the [Hub restart procedure](HUB_RESTART.ru.md).

The source now validates the following version 1 input. All values below are
fictional; paths must be absolute, canonical and already exist. The ops
directory must be private, and both ops and releases directories must be owned
by the invoking user. The input itself must be owned by that user, mode 0600,
and outside a Git checkout. The last restart unit must be the controller.

```json
{
  "schema_version": 1,
  "units_dir": "/home/example/.config/systemd/user",
  "hub_config": "/home/example/.config/example/hub.json",
  "claude_config_dir": "/home/example/.config/example",
  "claude_config_pattern": "claude-*.json",
  "managed_dropin_name": "override.conf",
  "codex_manifest": "/home/example/.config/example/manifest.json",
  "state_db": "/home/example/.local/share/example/state.db",
  "releases_dir": "/home/example/.local/share/example/releases",
  "ops_dir": "/home/example/.local/share/example/ops",
  "native_claude": "/home/example/.cache/example/claude",
  "native_sha256": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "restart_order": ["example-worker.service", "example-controller.service"],
  "config_only_units": ["example-codex.service", "example-socket-directory.service"],
  "controller_unit": "example-controller.service",
  "untouched_units": ["example-codex.service", "example-tlive.service"],
  "monitor_service": "example-monitor.service",
  "monitor_timer": "example-monitor.timer",
  "github_repo": "example/example"
}
```

`untouched_units` lists the managed Codex app-server first, followed by tlive
unless the installation switched tlive off ([below](#switching-tlive-off)).
The first unit may initially be active or failed; the remaining units must be
active. The tool records their identities and never starts or stops them. It
compares the Codex socket only when the app-server was initially active. The
reference window also requires the fallback app-server to be inactive and checks
the effective managed app-server start timeout (five minutes) and socket-directory
start limit (zero); releases with different effective settings are refused.

`config_only_units` may be empty and may include untouched units, but must be
disjoint from the restart order and monitor units. Their managed runtime drop-ins
are planned, rewritten and restored on rollback; the runner never operates on
these services. After each reload it verifies their effective runtime references
and unchanged service identities. Runtime-bearing drop-ins must belong to the
restart order, config-only units or monitor service; other protected services
cannot share them. For a shared template drop-in, every active instance must
be in the restart order; the check is repeated around service effects. Inactive
or future instances pick up the rewritten configuration when started. Base
unit templates outside the deployment scope and shared templates are guards;
protected app-server and socket-directory template changes are refused. The
candidate may not change a unit's dependency configuration. Before service
effects and again after each reload, the tool reads effective dependency and
reverse-dependency properties through the service manager and follows start and
stop propagation, including indirect dependencies. It refuses a graph that can
operate on an untouched or config-only unit (including through an alias) or cannot be read completely. One exception: a config-only `Type=oneshot` unit without `RemainAfterExit`, whose identity is disjoint from every untouched unit, may be started through `Wants=`, `Requires=` or `BindsTo=`, because every dependent start re-runs such a preparation helper by design; stop propagation and `Upholds=` still refuse. Because each dependent start re-runs such a helper, checks before service starts (including recovery) cover only its configuration; after starts, convergence waits within its bound until it has finished (`inactive`/`dead`, `Result=success`) instead of requiring an unchanged service identity. Unit names are read after `--` and unquoted with shell rules, since systemd quotes escaped names. Ordering-only
`After=` and `Before=` do not propagate service operations.

Antigravity uses the generic worker for its first slot. A host with one slot,
no configured extra instances and no active extra instances may lack the
Antigravity slot template. The plan records its absence before and after
installation and on rollback. The forward archive must contain the template.
An older rollback archive may omit it only when the host also lacks it.
The deployer refuses a newly appearing file or active extra instance during
the window. Adding slots remains a separate operation.

For a prepared private plan, `apply --plan PLAN_DIRECTORY` rechecks the plan
under an exclusive lock. `deploy --release TAG` prepares, plans and applies in
one command. Both require `--installation` and refuse an unfinished window.
The window checks for busy jobs and schema compatibility, stops the timer and
monitor then the configured services in reverse order, rechecks for busy jobs,
backs up SQLite with the old runtime, creates and verifies a release manifest,
installs files atomically, reloads systemd and starts services in the configured
order. It retries the monitor oneshot once after 60 seconds and checks new
runtime convergence and untouched identities. Before and after effect records
are synced to the private journal.

A process-mode unit is resident when the main process of one identity snapshot
(`ActiveState`, `MainPID`, `InvocationID`) has an argument under the runtime
root and the snapshot is unchanged after the probe. A sandboxed `Type=simple`
unit is active before it executes its runtime, so a check made right after a
start, such as an executor's readiness hook, re-probes up to 150 times, with
15 seconds of sleep in total plus probe time, while that snapshot holds. It
refuses a restart or a state other than `active` at once and returns the
snapshot, which an executor compares with the invocation it started. Preflight
checks once, so its busy and load checks do not go stale; convergence repeats
its whole check every five seconds instead of waiting inside it.

The result and exit code are:

- `ACCEPTED` (0): core convergence and monitor check succeeded.
- `ROLLED_BACK` (2): the schema-compatible rollback runtime converged after recovery.
- `CORE_HEALTHY_MONITOR_INCOMPLETE` (3): core converged but both monitor checks failed; the new files remain installed.
- `RECOVERY_REQUIRED` (4): recovery could not be verified; preserve the window evidence and stop further changes.
- Refusal (1): the window was not accepted for execution.

On an interrupted window, `apply` and `deploy` print the complete
`rollback --window ID` command including the installation input. `status` shows
the last recorded window, live schema and currently applicable rollback target
and revision; recovery makes its final selection after stopping services.
Recovery accepts only the newest window and validates the complete saved file
inventory before effects and again after quiescence. A file matching none of its
recorded digests, such as a Hub configuration edited after the window, refuses
recovery as an unrelated file edit until its recorded bytes are restored. With the original schema it
restores the previous runtime; with the target schema it installs the prepared
rollback release. Another schema stops recovery and requires an owner decision.
The selected artifact, runtime identity and pin are rechecked, and the choice is
journaled. Neither automatic nor explicit rollback restores a database backup.
Window records and backups remain in the private ops directory.

For schema 63 use the [reader-first protocol](../decisions/0131-paired-handoff-rollback.md).
Keep `hub_handoff_compat.py` beside the deployer. Do not use an earlier deployer
for a new window. An unresolved paired transfer can refuse admission or return
`RECOVERY_REQUIRED` on recovery. Inspect the window before further effects;
keep any working compatible reader running. If it is down, use independent
recovery with a verified compatible runtime. Never start a legacy controller
on a pending pair, clear checkpoints or replay the owner's input. A new writer
must not be installed until its actual rollback artifact can finish pairs.

For [first entry into project routing](../decisions/0133-project-routing-entry.md),
use a deployer that recognizes `project-reader` and keep schema 63 unchanged.
If refused, inspect the previous reader and let the owner finish any pending
«Свой вариант» there. Let closeouts and deliveries settle before a new check.
Do not switch agents to clear a wait. A late wait can cause a return to the
old runtime; verify that outcome before proceeding. Use `rollback` for a return,
not a new forward plan to an older topic-only reader.

For [independent topics](../decisions/0134-topic-recipients.md) use the `topic-reader`
deployer and an attended same-schema window. A return to `project-reader` restores
its old switching semantics. This deployer blocks any return to `project-reader`
with an unfinished paired closeout, even from another project reader. With
different selections, an unanswered handoff also blocks return. Settle on the
running reader first. Old picker navigation expires across the change. If
recovery has already stopped it, use independent recovery with a compatible reader;
never edit selections, clear waits or restore a database to force a return. After
a safe return, a mixed project needs an explicit owner selection on the old reader.

A [schema migration that keeps topic routing](../decisions/0137-topic-routing-across-migration.md)
is admitted only when the installed runtime, the bound rollback release and the
candidate all report `topic-reader`. Use the deployer from the candidate release;
older deployers refuse. Any other migration involving a project or topic reader,
or an unknown installed capability, is refused before stopping.

```text
python3.12 -I scripts/hub_deploy.py deploy --installation /home/example/private/installation.json --release v1.2.3
python3.12 -I scripts/hub_deploy.py apply --installation /home/example/private/installation.json --plan /home/example/private/ops/plan-example
python3.12 -I scripts/hub_deploy.py status --installation /home/example/private/installation.json
```

The `plan` command discovers the common managed runtime and Claude pin, checks
unit activity and residency, downloads and verifies both release asset sets,
compares their `schema_max` values with the read-only database schema, and builds
or verifies an inactive sealed candidate. A forward migration also requires
`--rollback-release TAG`: this distinct verified release must have the same
`schema_max` as the candidate and is prepared and validated in the same way.
A candidate below the live schema, or an old release whose schema differs from
live state, is refused. The plan binds both schemas and the rollback identity.
A same-schema plan always rolls back to the installed previous release:
`--rollback-release` is refused for it, and `apply` refuses a saved same-schema
plan with separate rollback fields. From schema 59 the candidate must permit
artifact-loss declarations. A migration's rollback release must refuse them; a
same-schema previous release keeps its own verified capability, which the plan
binds and `apply` rechecks before any service stops. The candidate's own code
creates the in-window release manifest. A candidate released before this rule
still requires a refusing rollback, so over a permitting previous release its
window fails after services stop, before any file change or new-runtime start,
and recovery restarts the previous release.
The backup is completed before the first new-runtime service starts; workers
may migrate the database before the controller starts. The live database must
still have the old schema before the backup and the target schema after start. It requires network access and writes
the candidate runtime and private evidence; it does not change installed service
files or restart services. A Claude config filename containing the first seven
characters of the old revision is changed to the new prefix; otherwise its
existing name is retained. The candidate runtime validates both Hub configs.
The Hub config is the authority for Claude settings: the plan is refused when
its Claude agent definitions (except `executable`) or Claude permission
settings differ from the candidate Claude worker config. Only the release
overlay may differ — the CLI executable and a confined profile's runtime paths
and pin. The Controller and monitor read the Hub config, so a drifted copy there
would misreport the Claude workers' real configuration.
The plan also projects the Controller's public Hub bot ID into the Claude
worker config when both bot names are configured and match. A conflicting ID
or name blocks the plan. If either name is absent, the plan preserves
the worker bot configuration. Each config keeps its own token reference.
Release unit templates are included as changes only when their bytes differ;
unchanged templates are recorded as guards.

The private plan directory records before, after and applicable rollback copies and hashes, runtime
identities, service order and a digest of canonical plan JSON. The command
rechecks the digest, copies and installed files before reporting the plan. Old
release tags are resolved from the discovered revision; missing or ambiguous
release evidence is refused. The installed runtime's `release-info` does not
supply `schema_max`, so the gate uses verified published metadata for both
releases. Installed planning, a same-schema deployment and an explicit rollback
have been exercised, and attended forward migrations have completed as
`ACCEPTED`. A window rollback to a migration's rollback release has been
rehearsed on copies of the database but has not yet been needed on a live
installation, so treat it as less proven than the forward path.

```text
python3.12 -I scripts/hub_deploy.py plan --installation /home/example/private/installation.json --release v1.2.3 --rollback-release v1.2.2
```

For a change in registration and polling topology use the separate
[personal chat procedure](PERSONAL_CHATS.md#four-bot-window). It requires a
qualified supervisor and archive interface.

## Attended worker windows

`scripts/hub_worker_window.py` is a library for a separately qualified
supervisor. Offline coverage uses a simulated service manager and
archive. It has no command-line launcher. Never invoke the library
from a provider turn to restart live services.

Use an unamended, accepted same-schema release with matching external
Codex and Claude counts, contiguous template slots from two and an
independently qualified pair of readers. Under the
[restart procedure](HUB_RESTART.ru.md), the supervisor must provide the
following controls.

1. Pin the trusted descriptor path, both exact release hashes, installed
   package, target count, archive consumer and any separately authorized
   local project opt-in. Call `prepare` and bind **both** returned sides
   including their directory, descriptor bytes and digest outside the
   service set. Rehearse both directions on populated temporary state.
   Keep the original plan, runtime, configuration and every pinned asset.
2. Exclude all competing maintenance and scheduled backup until the
   outcome is settled. Bind an independent observer. Wait for the
   initiating job and its final delivery. Use the latest accepted window
   ID as the single-use source for `change`. Keep the outer exclusion
   and ingress hold after it returns. The library owns the archive gate
   lock and deploy lock in that order during the change.

   From v0.11.69 the library owns the one-time reservation. Requalify
   the supervisor before using this interface. Under the backup lock,
   snapshot the archive configuration and the sorted list of receipt
   names. Pass their SHA-256 digests as `archive_sha256` (exact bytes)
   and `receipts_sha256` (canonical JSON). Check the same inputs at
   admission and before dispatch. Never pre-create the reservation.
   After preflight and the last admission check, `change` exclusively
   creates and syncs `worker-handoffs/<source-window>.start` under the
   installation operations directory. Verify its source, both plan
   digests and both archive digests before dispatch. A busy check
   immediately after reservation still stops the change before opening
   a window.

   On refusal, reconcile the window, services, archive, reservation and
   supervisor evidence. A proven pre-reservation refusal leaves that
   source available for a separately authorized operation. Any existing
   reservation, including an incomplete or older one, consumes its source
   even when no window opened. Preserve it. Only a new accepted source
   can support another change. Never retry an ambiguous operation.
3. The trusted host supplies the manager and bounded callbacks. Only
   literal true confirms success. Its admission check covers backup,
   free space, observer, exact service definitions, enabled units,
   absent extra consumers, idle and native custody. Use `MaintenanceWindow`
   for every stop. Close every ingress, then recheck idle, jobs,
   controls, uncertain outcomes, non-Telegram consumers and Gateway.
   The polling startup marker alone cannot close a running service.
   The stop callback must reconcile partial starts and stops from actual
   state, never retry a start with an unknown outcome.
4. The host's configure callback changes only the approved template
   instances and verifies enablement. Start consumers before admission,
   with polling still held, then verify a fresh monitor and timer.
   The candidate, restored and confirmed checks must independently
   verify the exact process set, executable and argument vectors,
   worker slots, polling barrier, component health and native identity.
   Persist an intent and readback for every effect.

   A polling hold does not pause Gateway cron. Check durable admissions and
   the execution journal before stopping Gateway. Recheck them after startup,
   around the monitor and timer, during the return drain and before opening.
   A positive short-lived cron claim may be observed until a fixed deadline.
   Repeat the full idle check with the same service identity, observer, lease
   and polling markers. Never repeat a service effect. Refuse live user work,
   unreadable evidence, identity drift or a deadline overrun. Allow a separate
   bounded startup interval for the same Gateway invocation to become ready.
   Rehearse a claim during the monitor, a failed timer start, delayed Gateway
   readiness and an interrupted return before using the supervisor.
5. After `change` returns the observer must cross-check the window,
   release, manifest and both configuration hashes. The trusted archive
   owner receives them once, with its own prior pin, after the deploy
   lock is released. The library never invokes the adoption command.
   Its worker hold can only be confirmed by `confirm` with the same
   observation. The host's archive check must prove the exact adoption
   receipt and full inventory, including the worker config. A separate
   fresh consumer check and health readback precede clearing the hold.
   Only then may the supervisor reopen ingress and report the result.

A failed pre-accept check attempts a closed return to the original files
and services. After an interruption, `recover` requires a separate
qualified recovery host which has reconciled outstanding effects,
inspected the latest window and proved idle and exclusive ownership.
It refuses terminal windows and possible archive dispatch. Verify the old
archive pins before opening after a return. An unresolved return leaves
the installation closed. A rolled-back window is terminal and cannot
serve as a fresh accepted baseline. If a hold or an ambiguous dispatch
exists, inspect the journal, pin, intent and receipt before deciding.
Never retry based on exit status. After adoption, reversing capacity
requires another fresh accepted window and archive handoff using the
opposite side of the pair. Never restore SQLite or edit a journal to
complete either path.

### Forward installation after a worker return

A closed return can leave the installation healthy while the newest window
is still `ROLLED_BACK`. The attended installer alone can prepare a **newer**
release from that state. Its pinned supervisor uses `install_source` for
the running runtime and `install_identity` for the independent archive check.
Keep the actual newest window as the fence through owner submission. Verify
the original inventory, open pollers, both configs, monitor, unchanged archive
and final return evidence independently before preparation and under lock.
A return journal alone cannot prove the installation reopened.

The reader requires adjacent unamended windows, the original accepted release,
a bound worker rollback, both saved plans, the original reservation and no
possible archive handoff. This includes a failed contraction back to a smaller
inventory. The larger plan references the smaller one in either direction.
The reservation must match the actual source and attempted target in order. A failed automatic return records the candidate and
return stages and exception types in `RECOVERY_REQUIRED`. Inspect those stages,
the last effect intents and actual service identities before qualifying a
separate recovery. Leave reservations, journals and holds intact. No other
reader gains an accepted window. Only acceptance of the new release permits
a fresh worker preparation.

## Hub config amendments

Never edit the installed Hub config by hand: the window's manifest binds its
bytes, so an edit breaks an external backup consumer's pin and makes release
recovery refuse it as an unrelated file edit. `reconfigure` instead records the
change as a journaled amendment of the newest window, which must be `ACCEPTED`
([ADR 0094](../decisions/0094-one-command-hub-deploy.md#amendment-hub-config-amendments-on-an-accepted-window)).
The plan, its digest and the window manifest stay untouched.

Write the complete new config to a private file (owned by the invoking user,
mode `0600`, absolute path) and pass it with `--config`. The tool compares
top-level keys with exact JSON values and refuses an unchanged config,
duplicate keys, non-JSON numbers and any changed key outside
`RECONFIGURABLE_KEYS`: `agent_mail`, `attended_install`, `message_batch_max_ms`,
`message_batch_quiet_ms`, `session_handoff`, `task_no_progress_seconds`,
`tlive_enabled` and `topic_panel`. Workers read agent mail routes and the
handoff setting from the database, where the sender projects them at start
([ADR 0112](../decisions/0112-agent-mail-between-topics.md),
[ADR 0114](../decisions/0114-one-tap-new-session-with-handoff.md)). Numbers compare as exact
decimals, and `1`, `1.0` and `true` differ. Only the Controller, the sender
and the monitor, which reads the Hub config on every run, read these keys.
Inside `agents`, only `catalog_route_environment` of a Codex or Antigravity
agent may change ([ADR 0120](../decisions/0120-model-menus-follow-the-route.md)),
reported as `agents.<id>.catalog_route_environment`; the list, its order and
every other agent field stay fixed. The monitor reads the named route file on
its next run; the external workers read the path at start and match it against
the monitor's cached evidence; the amendment restarts every service in the
restart order. Acceptance proves that the services run with the new config, not
that the route file is readable: the next monitor run records the route
evidence, and the monitor skips externally managed agents. The [guarded stdio amendment](CODEX_CLI_STORE.md#guarded-codex-stdio) is a separate operation. Other keys stay outside `reconfigure`: Claude
workers read some from their own copy, a destination such as the alert topic
is the owner's choice, and the rest are trust, credentials, project
registration, security profiles, paths, worker counts or the unit set. The
installed runtime must validate the candidate. Both bound wheels must still
match, and the window backup must match the window manifest, which must in turn
match the digest the window journaled as `manifest_bound`: that of the bytes it
read before and after verifying the manifest.
A window from before that record has none, and its manifest is used as found.
Every other window
file must keep the bytes and mode the window installed. The installation must
pass the deployment preflight: no busy jobs, low load, every service resident
in the installed runtime, config-only units on that runtime and unchanged
untouched units.

The amendment stops the monitor and the restart order, rechecks for busy jobs,
writes the config atomically with its installed mode, creates a new
`release-manifest.json` in its own directory with the window's wheels and state
backup, verifies it with `--state` against the live database, requires it to
bind the same wheels, schema and backup as the window manifest, starts the
services and checks the same convergence as a window. The reported manifest
digest is that of the checked bytes, which must be unchanged on disk before the
amendment is accepted; its journal records it. Any failure restores the
previous bytes, restarts and verifies the services, and ends `REVERTED` only
after a fresh monitor run succeeds; otherwise it ends `RECOVERY_REQUIRED`. An
interrupted or unverified amendment blocks `deploy`, `apply` and further
amendments until `reconfigure --recover` restores its previous bytes. Recovery
refuses while provider jobs are busy, because the services may be running
again. The result names the changed keys, the new config digest and the new
manifest path and digest; report them for an external backup consumer to
re-pin. `status` lists the amendments and the manifest that binds the
installed config; when the installed bytes differ from the recorded ones, it
reports `config_drift` instead of a manifest.

For the [owner installation button](HUB_RESTART.ru.md#одна-кнопка-владельца-adr-0135),
bootstrap the first supporting release with attendance and the listener stopped.
An existing `attended_install` topic remains a hard limit. Only after a separate
owner decision may a private config amendment replace `telegram_thread_id` with
`request_topics: true` in that block. Older readers may reject the new shape.
Remove the entire key to disable it. Keep the owner, project binding and bot
fixed. Keep the independent listener stopped during amendments. Recheck the
archive consumer, Controller identity and route before qualifying another plan.

The installed `validate-hub` must report `attended_install_configured` as
true for a configured route or false for its removal. Older versions can
ignore unfamiliar keys. A release switch with the route present checks both
the current and prospective readers, including a dedicated rollback reader.
A return across the first installation drops the opt-in with the other
amendments. Do not reapply it on an unsupported version.

A config already edited outside the tool is recorded with `--adopt`: the live
bytes become the amendment, checked against the same key list, and the
service cycle runs without a write. A failure restores the last recorded
bytes, not the hand edit.

A release rollback restores the config from before the window, dropping every
amendment that was not reverted. It refuses until the caller acknowledges this
with `--drop-amendments`, and accepts only the recorded installed bytes or
those of an unfinished amendment. The window journal records the
acknowledgement, a `ROLLED_BACK` result lists the dropped amendments, and the
flag is refused when there is nothing to drop, including on a window that was
already rolled back. Reapply a dropped change with a new `reconfigure` after
the next accepted window.

An explicit recovery, `rollback --window` or `reconfigure --recover`, may
follow a reboot that gave the untouched units new invocations. It therefore
takes their identities when it starts, observes the Codex socket with the
runtime it is about to start after restoring that runtime's files, journals
both as `recovery_baseline` and requires only that it leaves them unchanged. The automatic recovery inside a failed window or amendment
keeps the baseline taken by its own preflight.

```text
python3.12 -I scripts/hub_deploy.py reconfigure --installation /home/example/private/installation.json --config /home/example/private/hub-candidate.json
python3.12 -I scripts/hub_deploy.py reconfigure --installation /home/example/private/installation.json --adopt
python3.12 -I scripts/hub_deploy.py reconfigure --installation /home/example/private/installation.json --recover
python3.12 -I scripts/hub_deploy.py rollback --installation /home/example/private/installation.json --window window-00000000000000000001-example --drop-amendments
```

The result codes are those of a window, with `REVERTED` (2) for a restored
amendment. The tool runs from the repository checkout, not from the release
wheel, so it needs no Hub release. It is covered by offline fixture tests,
not yet by installed use.

### Attended topic worktree opt-in

The private supervisor may pass a `topic_check` callback to the
`reconfigure` library for a change to `topic_worktree_projects` alone.
The CLI and adoption path keep the ordinary allowlist. A candidate must
change the set of distinct project IDs. This changes creation on admission.
It leaves existing sessions, lanes, registrations, worker counts and the
separate worker configuration alone.

Follow the [restart procedure](HUB_RESTART.ru.md) and
[topic rollout](QUEUE_RECOVERY.md#automatic-topic-worktrees). The host
owns a `MaintenanceWindow`, backup exclusion, an independent observer,
a consistent state backup, and a rehearsed return. It must pin the descriptor,
candidate, registry, project bindings and both release readers. Verify
nested checkouts on disposable state with creation off on return.
The callback receives a copy of the plan, the old and new ID tuples, and
the stage. Require exact authorization, matching pins, registered Git
roots and idle queues at `admission` and again at `drained` after all
stops. Only literal true admits a stage. Failure before the write follows
the usual amendment recovery once the window has begun.

Hold ingress until independent service, manifest and archive confirmation.
Use a fresh observed manifest for each accepted change. To stop new
creation, qualify the inverse list as another amendment, preserving existing
lanes. An amended worker window cannot start another worker transition.
Keep the original pair for evidence and qualify a new plain release window
before a later capacity change. Never run generic release rollback on a
worker window.

## Holding Telegram ingress at startup

For attended changes requiring archive verification before admission,
stop all polling units through the maintenance window and prove the
queue is drained. Before starting them, create a regular, operator-owned
0600 file named `<database>.hold-ingress` next to the resolved state file,
exclusively and durably. The `controller` and `serve` commands keep an
open descriptor to that inode and update health while waiting. Verify the
inode on **every** polling PID. A heartbeat alone proves no hold. This
does not stop existing pollers, workers, local clients or external gateways.

After independent checks, under the maintenance lock verify the exact
marker and unlink it, sync the directory and verify polling resumes. Never
rename or replace it. A stop leaves the file in place. After interruption,
reconcile the files, services and archive receipt before release. There
is no timeout or Telegram override. Older releases ignore this file. Never
depend on it across a switch to an older reader.

## Switching tlive off

[ADR 0116](../decisions/0116-local-no-tlive-mode.md) lets an installation in
which no Hub work can ask a human through tlive switch it off. The deploy
preflight requires every untouched unit after the app-server to be active, and
`rollback --window` and `reconfigure` refuse a descriptor that differs from
the copy their window recorded. So the descriptor changes before a window,
never after it:

1. Tell an external backup consumer about the new service set first; it
   cannot learn that from its own check.
2. Keep the exact descriptor bytes, remove tlive's unit from
   `untouched_units`, then deploy the window of a release that knows
   `tlive_enabled`. That window records the new descriptor; tlive keeps
   running meanwhile. Until the window is accepted, recovery of the previous
   window needs the old descriptor: if the new window is not accepted,
   establish which window is current before restoring the matching bytes.
3. `reconfigure` with `"tlive_enabled": false` added. A runtime that knows the
   key refuses it unless Codex uses `full` and no confined Claude profile is
   configured; an older runtime accepts and ignores it, and the tool cannot
   tell the difference.
4. Before touching the service, run the doctor: it must report `tlive` as
   switched off by owner configuration and no `recovery:tlive` check. Without
   that positive result the installed runtime does not apply the switch; stop
   and revert the amendment instead.
5. Stop and disable only tlive's unit through the service manager. Keep its
   package, unit files, build and bot token.
6. Check passively: `recovery:hermes` is healthy, the next monitor run raises
   no tlive alert, and the consumer's check result goes into the report. Do not
   start a model turn for this; the next owner-initiated Codex turn completes
   the check, and the report lists it as pending until then.

The way back enables and starts tlive and checks that it is active before a
`reconfigure` sets `"tlive_enabled": true`; the key stays. Until a later
window puts tlive back into `untouched_units`, the deploy preflight does not
check it. Before any release rollback, look at the configuration and runtime
it restores: a release without the key, or a config from before the switch,
expects tlive again, so enable, start and check tlive first.

## Replacement of an embedded Claude executable

For an owner-requested change during a same-schema release see the
[attended procedure](EMBEDDED_CLAUDE.md). Only a separately qualified
supervisor can supply this input.

## Claude CLI store

This section describes the existing opt-in Claude store interface.
It can diverge from the terminal. For shared installations follow the
[adoption plan](../decisions/0152-shared-host-cli.md) when implemented.

With [ADR 0113](../decisions/0113-claude-cli-store-and-nightly-promotion.md),
an installation for the `host` Claude profile replaces `native_claude` and
`native_sha256` by two fields:

```json
{
  "claude_store": "/home/example/.local/share/example/claude-cli",
  "claude_window": "02:30-05:30"
}
```

The store is a dedicated user-owned directory without group or other write
access: empty at first use, then marked by `store.json`. `claude_window` is
local time and may cross midnight. Releases deployed in this
mode embed no Claude binary. Their worker configuration runs
`<claude_store>/current/claude`. The first such deploy copies the binary of the
active release into the store, runs the new release's gate for it and points
`current` at it. Every later deploy runs the new release's gate for the active
CLI, again right before the switch, and refuses the deploy when it fails.
Apply checks every possible store-backed return target too. When a worker config
is renamed, the previous release uses the saved source, not the destination's
prior contents. An embedded previous release needs no store evidence.
`rollback --window` checks the return release selected by the live schema before
stopping services. It runs that release's gate for the active CLI if evidence is
missing and refuses on failure. Recovery rechecks the target selected by the
quiesced schema before restoring files.

```text
python3.12 -I scripts/hub_deploy.py claude-status --installation /home/example/private/installation.json
python3.12 -I scripts/hub_deploy.py claude-promote --installation /home/example/private/installation.json --candidate /home/example/.local/share/claude/versions/1.2.3 --candidate-version 1.2.3
python3.12 -I scripts/hub_deploy.py claude-rollback --installation /home/example/private/installation.json
```

In this legacy integration the host updater can call `claude-promote` in its
nightly window with the already installed host CLI as the candidate. Hub hashes a
copy and admits it only when its digest and size match the publisher's
manifest for that version. It then promotes the newest admitted candidate that
is at least one day old (23 hours on Hub's admission clock) and passes the
active release's gate, checks the switch and restores the previous selection on
failure. Outside the window `claude-promote` refuses; there is no bypass.
`claude-rollback` runs at any time, walks back one selection per call and
quarantines the build it leaves, so the next night does not promote it again.

A failing candidate is quarantined for the active release and the active CLI
only when the active CLI then passes the same gate against itself and the
candidate fails the same way again. A gate that timed out inside, a
predecessor that could not write its session, a failure that does not repeat
or a predecessor that fails too gives no verdict: the run stops with
`skipped`, reason `gate_inconclusive`, and the next night tries again without
promoting an older candidate instead. The result names the failure; the host
update tool should report a `gate_inconclusive` that repeats every night. A
gate process that could not run or exceeded its outer limit refuses the run
(exit 3). A first seed or a new release's gate for the active CLI refuses on
failure without quarantine. A rollback ignores only the gate's reverse
scenarios, which run last, and runs no gate when the active release promoted
the active CLI from the rollback target.

Each run prints one JSON object with `outcome` and saves it under
`<claude_store>/results/`. Exit codes: 0 `promoted`, `rolled_back`, `current`
or `skipped`; 1 `gate_failed` (nothing switched) or `failed_rolled_back`
(previous selection restored and verified); 2 `needs_inspection` (an
unfinished switch could not be decided; nothing more is changed); 3 `refused`.
The commands take the deploy lock and refuse while a deploy window is
unfinished. The deploy lock is the barrier of every store write, the run
receipt and store preparation in `plan` and `deploy` included
([ADR 0130](../decisions/0130-claude-store-archive-capture.md)). A busy lock
refuses with `deploy lock is busy` after at most 30 s for `claude-promote` and
store preparation, 10 s for `claude-rollback`, and at once for
`claude-status`.

### Archive capture

The archive owner captures the store with:

```text
python3.12 -I scripts/hub_deploy.py claude-capture --installation /home/example/private/installation.json --into /home/example/.local/share/example/capture-1 [--wait 60]
```

`--into` names `DIR`, an existing empty directory owned by the user, mode
0700, outside the store, on its filesystem and under ancestors that others
cannot write. Under the deploy lock (waiting up to `--wait` seconds, default
60, at most 600) Hub refuses an unfinished switch or Hub window, then
hard-links the current selection, its rollback target unless rollback's static
rules refuse it, their objects, admission receipts and pair records, every
quarantine record and the store's `boundary.json` into `DIR/store`. The result
names the target's disposition: `included`, `none`, `boundary` (beyond a
restore boundary), `missing` (pruned after successive rollbacks), `same_cli` or
`quarantined`. An archive consumer hold does
not stop it. After releasing the lock Hub hashes the slice and writes
`DIR/capture.json` last; its `boundary` is the boundary a restore of this slice
writes. Exit 0 prints `captured` with the capture ID, the
inventory digest, the rollback disposition and the measured lock time
(`hold_ms`); exit 3 is `refused`, and Hub has removed `DIR/store` and
`DIR/capture.json` if it created them. The archive owner uploads `DIR`, verifies a restore independently
against the inventory, then removes `DIR`; until then the hard links keep up
to two objects on disk. Do not activate the store on an installation before a
joint cold restore with the archive owner has passed.

### Store restore

Restoring is reserved for the owner: the agent runs it only on the owner's
decision, with `DIR` restored by the archive owner from the same capture pair
as the Hub tree. It runs before Hub starts
([ADR 0130](../decisions/0130-claude-store-archive-capture.md#restore)):

1. The archive owner restores the Hub release tree, the installation file, the
   managed drop-ins, the Hub configuration and `DIR`. Hub units stay stopped,
   and nothing may start them: no timer, socket, dependency or login
   activation. A user service manager is not needed for the next step.
2. The agent runs:

   ```text
   python3.12 -I scripts/hub_deploy.py claude-restore --installation /home/example/private/installation.json --from /home/example/restore/capture-1 [--as-baseline]
   ```

   Omit the flag for the captured rollback history. For a new history after
   machine loss, explicitly add `--as-baseline`. Use the same complete capture,
   including its predecessor. Never trim it or retry without the flag on refusal.

3. Only after exit 0 and independent comparison with the archive owner's
   expectation (both snapshot IDs, capture ID and record hash, exact release,
   configuration, bytes, evidence, boundary and quarantine): `systemctl --user
   daemon-reload`, then start Hub under control and check `claude-status`.
   For a new history compare the [baseline receipt](../decisions/0130-claude-store-archive-capture.md#start-a-new-rollback-history):
   `source_current` must match the saved ID, `current` must be fresh and the
   sole selection must run the saved digest. Expect `pair_verified: true`,
   `pending: false` and `rollback.state: none`. A missing pair or an effective
   ban on the active CLI stops this restore before publication.

The installation's store path must be absent or an empty private directory.
The command reads the configured release from the managed drop-ins, its
Claude config and its `release-info`, never from running units; that release
must be the capture's `hub_git_sha` and run the store. Keeping the units
stopped is the operator's precondition, which the command cannot check.
The command takes the deploy lock without waiting and refuses a busy lock, an
archive consumer hold or an unfinished window. It checks `DIR` against the
capture contract of
[ADR 0130](../decisions/0130-claude-store-archive-capture.md#restore), copies
it beside the store path while hashing the copy, checks the copy with the
store's rules and the configured release's post-check, writes `boundary.json` and
renames it into place. Exit 0 prints `restored` with the capture ID, the
current selection, the rollback disposition, the boundary and
`abandoned_staging`; exit 3 `refused` changed nothing; exit 2
`needs_inspection` with `published: true` means the store is in place but
syncing its parent directory or releasing the lock failed: check the disk
before anything else.
`abandoned_staging` names directories beside the store whose names start with
`.<store name>.restore-`; an interrupted restore leaves such a directory, but
the name alone does not prove it. Identify one before removing it. `DIR` is
never changed; the archive owner removes it.

After an ordinary restore, `claude-rollback` reaches the restored rollback target at
most and refuses with `beyond the restore boundary` after that; new
promotions extend the history again. `claude-status` reports `boundary` and
`rollback.state` (`none`, `boundary`, `missing`, `present` or `unknown`).

### Damaged quarantine record

`claude-status` lists quarantine records without a readable verdict in
`damaged_quarantine`. Such a record refuses its release for that CLI, so for
the active CLI every deploy of that release refuses. Lifting it is the owner's
decision for the exact release and digest. On that decision the agent:

1. creates a new private evidence directory outside the store, on its
   filesystem, with two subdirectories `pairs` and `quarantine`
   (`mkdir -m 0700`): both records have the same file name;
2. takes the deploy lock once for the whole repair, for example with
   `flock -n <ops_dir>/deploy.lock` around the next steps, and under it
   confirms with `claude-status` and `status` that there is no unfinished
   window, hold or switch and that the record is still listed;
3. moves, without overwriting, that pair's gate evidence
   `pairs/<release>-<digest>.json` into `<evidence>/pairs/` if it exists, and
   checks that it is gone from the store; if that fails, stops;
4. only then moves the damaged `quarantine/<release>-<digest>.json` into
   `<evidence>/quarantine/` the same way;
5. runs `claude-status` again: the record is gone, and the next deploy gates
   the pair again because no evidence is left for it.

Nothing is deleted, and a capture taken earlier still holds the record.

Covered by offline fixture tests and a real-CLI gate test run on request
(`HUB_NATIVE_CLAUDE`, `HUB_NATIVE_CLAUDE_VERSION`); not yet by installed use.

## Archive consumer gate

[ADR 0127](../decisions/0127-archive-consumer-gate-for-manual-deploys.md): an
installation with an external archive consumer describes it once in a private
file (owner-only mode, outside Git, never the installation file):

```json
{
  "schema_version": 1,
  "migration_support": ["/home/example/bin/archive-tool", "migration-support"],
  "adopt": ["/home/example/bin/archive-tool", "adopt"],
  "check": ["/home/example/bin/archive-tool", "check"]
}
```

The gate appends the arguments (`FROM TO`, or `--observed-release SHA MANIFEST
SHA256`) and reads the exit code together with one strict JSON object. It is
for attended, owner-requested deploys, never for the nightly selection.

```text
python3.12 -I scripts/hub_archive_gate.py preflight --installation /home/example/private/installation.json --consumer /home/example/private/consumer.json --plan /home/example/private/ops/plan-example
python3.12 -I scripts/hub_archive_gate.py adopt --installation ... --consumer ... --observed-release GIT_SHA --manifest /path/release-manifest.json --manifest-sha256 SHA256
python3.12 -I scripts/hub_archive_gate.py verify --installation ... --consumer ... --observed-release GIT_SHA --manifest /path/release-manifest.json --manifest-sha256 SHA256
python3.12 -I scripts/hub_archive_gate.py supersede --installation ... --owner-authorized --note "reason"
```

1. Before a migrating plan is applied, run `preflight`. Exit 0 admits (or the
   plan needs none); it speaks only for the consumer's current pin, so it is
   advice, not authorization.
2. After the window is `ACCEPTED`, the observer has confirmed it and the deploy
   lock is free, run `adopt` with the observer's revision, manifest path and
   digest. The gate refuses values that differ from Hub's record. Exit 0:
   confirmed and the hold is gone. Exit 1: the consumer refused or the gate
   refused before acting. Exit 2: unknown; the hold stays.
3. While the hold created by this `adopt` exists, Hub blocks `deploy`, `apply`,
   `reconfigure`, Claude store changes and nightly selection. It still allows
   `rollback --window` and `claude-capture`. Never run `adopt`
   again (a record of the hand-off, kept after confirmation, refuses it). Run `verify` with the same values; it clears the hold only when the
   consumer's check matches them and Hub's window record is unchanged. If the
   consumer is not ready, repair it with its owner, then `verify`. A changed
   identity (a rollback, a new amendment manifest) needs a new observation;
   `supersede` removes an obsolete hold with an audited note and is the owner's
   decision.

Receipts, with the consumer's own bounded reason, stay private in the
`archive-gate` directory of the ops directory; reports quote only the stable
`reason_code`.
