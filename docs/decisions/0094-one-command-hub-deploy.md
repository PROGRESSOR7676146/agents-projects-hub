# ADR 0094: One-command Hub deploy

Status: proposed; first source slice implemented and fixture-tested

## Context

The installed Hub uses versioned paths in managed unit drop-ins and Claude
configuration. The prepared-release switcher in ADR 0089 operates on symlinks,
so it cannot by itself record and recover this set of file changes. A private
hand-adapted kit demonstrates the deployment sequence but is not a reusable
product interface.

## Decision

Provide a standalone standard-library tool, independent of the runtimes being
replaced, that discovers the installed revision, prepares a verified release,
and records a digest-bound plan and a recoverable service window. Private
installation information and deployment evidence remain outside the repository.
The window must back up state, verify rollback compatibility, preserve untouched
services, and verify convergence. An interrupted window requires explicit
rollback; recovery never automatically restores a database backup. A monitor
failure after retry has a distinct incomplete outcome.

Recovery accepts only the newest window, validates the whole file inventory
before effects and again after quiescence, and rechecks the live schema and old
runtime evidence before starting it. The tool refuses unscoped runtime-bearing
files, shared template drop-ins with active instances outside the restart order,
changes to protected templates, and candidate dependency changes. Explicit
config-only units receive managed drop-in updates and rollback without lifecycle
operations; after each reload their effective runtime references and identities
must match the expected state. The monitor service is in scope. Effective service dependency
propagation is checked before lifecycle effects and after reloads, including
indirect start and stop paths to untouched and config-only services; ordering alone is allowed.

The published release metadata contains `schema_max`; the current installed
`release-info` command does not. Schema compatibility must therefore be bound
to independently verified artifacts, not inferred from that CLI's output.

## Amendment: forward state migrations

A same-schema release retains the previous runtime as its rollback target. A
candidate below the live schema is refused. A forward migration requires the
old release schema to match the live schema and an explicitly named, distinct
`--rollback-release` whose verified metadata has the candidate schema. Its
assets, sealed runtime, identity and configuration receive the same preparation
and checks as the candidate. The plan digest binds both schema versions and the
rollback target.

The consistent database backup precedes the first start of any new-runtime
unit: workers can open and migrate the database before the controller starts.
Before starting, the live schema must still be the planned old schema; after
starting, it must be the target schema. Recovery stops the managed services,
reads the live schema under quiescence and selects the previous runtime for the
old schema or the prepared rollback release for the target schema. Any other
schema requires an owner decision and no service is started. Status shows the
currently applicable target; the journal records the choice. A database backup
is never restored automatically.

## Amendment: same-schema rollback is the previous release

Owner decision, 2026-11-21: a same-schema deployment rolls back to the release
installed before the window and to no other release. `--rollback-release` is
refused for it, and `apply` refuses a saved same-schema plan with any separate
rollback fields. The plan, the release manifest and recovery therefore name the
same rollback; before this, a named third release could be validated by the
manifest while recovery restored the previous runtime.

From schema 59 the previous release keeps its own verified, artifact-fixed
artifact-loss declaration capability, permitting or refusing. Rollback then
restores exactly the authority that was in effect before the window; it does
not append a declaration, but the owner may later make one through the explicit
acknowledged command. The plan binds that capability from the verified release
metadata, and `apply` rechecks it against the installed runtime before any
service stops. A forward migration still needs the distinct named rollback
release that refuses new declarations (ADR 0109). Refusing a permitting
previous release instead would block every later same-schema upgrade from it.

## Amendment: Hub config amendments on an accepted window

A hand edit of the installed Hub config invalidated the window manifest that an
external backup consumer pins, and made release recovery refuse the file as
an unrelated edit. Re-creating a manifest by hand fixed the pin but left
recovery refusing.

`reconfigure` records each change as a journaled amendment of the newest
`ACCEPTED` window, outside the plan seal: the plan, its digest and the window
manifest stay unchanged, so the window's evidence keeps its meaning. Each
amendment keeps its before and after bytes, a new manifest with the window's
wheels and state backup, and its own journal; it restarts and verifies the
services itself and restores the previous bytes on failure. Its `before` must
be the bytes the window and the earlier finished amendments installed, so the
chain cannot skip a change.

Only an allowlist of top-level keys may change, read by the Controller and
sender from the Hub config alone. A key that Claude workers read from their own
config would need both files changed in step. A destination such as the alert
topic, trust, credentials, project registration, security profiles, paths,
worker counts and the unit set are owner decisions or change what runs.
Adding a key is a code change with its own review. One agent field is allowed
the same way: the passive route file of a Codex or Antigravity agent
([ADR 0120](0120-model-menus-follow-the-route.md)), which the monitor and the
services in the restart order read from the Hub config, while the agent list and
every other agent field stay fixed. A hand edit already present
is recorded with `--adopt` under the same checks, because otherwise the first
amendment on such an installation could never start. The new manifest must
bind the same wheels, schema and backup as the window manifest, so an
amendment cannot move the backup consumer's pin beyond the config. A window
journals the digest of the manifest it verified, and an amendment checks its
reference against it; windows from before this record use their manifest as
found.

An explicit recovery after a reboot finds the untouched units with new
invocations, which a baseline saved before the reboot can never match. Explicit
`rollback` and `reconfigure --recover` therefore journal a fresh baseline at
their start and prove only that they leave those units unchanged. The socket
is observed with the runtime the recovery starts, never with the release being
rolled back; the
automatic recovery inside a failed window or amendment keeps its own
preflight's baseline.

Owner decision, 2026-11-23: a release rollback restores the config from before
the window and drops only the amendments made after it, listing them. The
caller acknowledges this with `--drop-amendments`, a flag the agent passes as
part of the procedure (ADR 0087, ADR 0092); it is not an owner step. Keeping
amendments across a rollback was rejected: the previous release never ran with
them, and their keys could be unknown to it. Only the newest window is
amended; after a rollback a change waits for the next accepted window.

## Amendment — attended worker inventory changes

Changing the workers can change a second configuration, the restart set
and the external archive projection at once. A configuration amendment
cannot attest these effects. Use a fresh window in each direction, even
when the installed runtime stays the same. Keep the previously qualified
distinct rescue artifact and pin both readers independently of schema.
The short return on failure restores the source inventory on the running
release and never installs a different reader.

Reuse the deployer's window, state backup, manifest verification, health
checks and journal. Bind the manifest **after** installing the target
configuration under quiescence. A private supervisor owns service effects
and must keep ingress closed across independent observation and the
consumer's own change. Reserve dispatch once and fence new writers
before accepting. Ordinary release rollback does not manage worker
enablement and cannot recover these windows. See the
[attended worker procedure](../operations/HUB_DEPLOY.md#attended-worker-windows).

## Deferred and status

Migration to symlinks and `stack.py` and the separate Codex server start
procedure are out of scope. Independent source review, release
provenance and installed acceptance remain prerequisites to calling the tool
supported. The CLI's `plan`
path validates the private input, discovers the old runtime, verifies release
metadata against the live database schema, prepares or verifies an inactive
runtime, validates candidate configurations and records a digest-bound private
plan. This path has offline fixture coverage; installed behavior is not yet
accepted. The deployment window, status and explicit recovery are implemented
and exercised with offline service-manager and runtime fixtures. They are not
installed or live acceptance evidence.

## Amendment — keep the same Codex package across an NVM move

A release manifest binds the fallback pathname. Editing it directly loses
both the backup binding and deterministic rollback. Allowing arbitrary path
edits would also let a config amendment introduce a new program. The
[guarded stdio amendment](../operations/CODEX_CLI_STORE.md#guarded-codex-stdio)
therefore permits only the existing NVM entry and a source-identical guard
pinned to its independently qualified whole package. Verify the pair under
the deployment lock, again after draining, and before acceptance. Verify
the destination before restarting on recovery. Use the existing journal,
manifest, service checks and reverse path. Ordinary amendments and adoption
keep excluding this key. A changed package needs fresh qualification. The
server and coordinated updates remain separate under [ADR 0152](0152-shared-host-cli.md).
