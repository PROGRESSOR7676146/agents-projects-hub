# ADR 0129: Codex CLI store and unattended nightly promotion

Status: proposed, 2026-12-13. The standing authorization below is an owner
decision of 2026-12-13. The design was revised after a GPT Astra consultation;
it is not yet implemented, released or installed.
Date: 2026-12-13.
Supersedes: the update part of [ADR 0048](0048-out-of-band-update-and-incident-plane.md)
for the Codex CLI used by Hub's app-server and stdio fallback.
Extends: [ADR 0113](0113-claude-cli-store-and-nightly-promotion.md) and
[ADR 0088](0088-boot-time-codex-server-start.md).
Amends: [REQ-OPS-005 and REQ-OPS-015](../product/PERSISTENCE_AND_RECOVERY.md).

## Context

Hub runs Codex through an independently owned app-server
([ADR 0073](0073-tlive-approval-evidence-and-server-custody.md), ADR 0088) and,
on socket failure, through the official stdio server (REQ-AUTH-004). The
private server manifest pins the app-server executable by absolute path and
SHA-256. The service, `hub_deploy` and nightly maintenance compare the running
executable with that pin. In the reference installation the pinned tree was
prepared by a privileged installer in a root-owned directory, so no agent can
place a new version without `sudo`. Nothing in Hub requires root ownership.

The owner's host update tool aligns the interactive Codex CLI to the version
of Hub's pin and allows a downgrade. A manual terminal update is therefore
undone, and nothing ever moves Hub forward. Hub fell more than ten minor
versions behind the publisher.

ADR 0113 built a digest store with model-free pair gates and unattended nightly
promotion for the Claude CLI, and left Codex on its pinned server. Codex
differs in four ways:

1. The publisher ships Codex for Linux as an npm platform package: one
   entrypoint plus helper executables and resources in one tree, not one file.
2. The app-server is a long-lived process. A new version takes effect only
   when the server restarts, which disconnects every client and would
   interrupt a running turn.
3. Hub depends on Codex's on-disk state in the Codex home: rollout files for
   exact terminal evidence and session adoption, and Codex's own versioned
   SQLite databases. A new version may migrate them and break a rollback.
4. No reusable, independently controlled server-restart operation exists
   ([owner-step defects](../operations/OWNER_STEP_DEFECTS.md)).

An independent architecture consultation (GPT Astra, 2026-12-13) agreed with
the store reuse and the manifest pointer. It required, before unattended use,
rollback evidence on the installation's real persistent state, a
crash-recoverable fenced switch, an explicit start authorization, bounded
failure handling and registry signature verification. This decision follows
it except where a section says otherwise.

## Decision

### Standing authorization (owner, 2026-12-13)

The owner authorizes unattended nightly promotion of the Codex CLI into Hub's
app-server and stdio fallback without a per-run confirmation:

- **Scope.** Only installations whose Codex uses the local `full` profile
  ([ADR 0096](0096-codex-full-access-profile.md)) with `tlive_enabled: false`
  ([ADR 0116](0116-local-no-tlive-mode.md)), checked before every run and
  against the running candidate. There no human approval passes through the
  app-server, so the gate does not simulate approvals. Other configurations
  refuse `codex-promote`.
- **Official source only.** A candidate is the publisher's platform package
  `@openai/codex@<version>-linux-x64`, fetched over HTTPS from the npm registry
  origin without redirects. Its SHA-512 must equal the registry `integrity`,
  and the registry's ECDSA signature over package, version and integrity must
  verify against a registry key pinned in the Hub release, before anything
  extracts or executes it. An unknown key refuses new admissions; existing
  objects and rollback stay usable.
- **Stable versions only**, never lower than the active one except by rollback.
- **Nightly window only**, rechecked before anything is stopped. Rollback is
  allowed at any time.
- **Soak as in ADR 0113** (one day on Hub's admission clock, newest aged
  candidate), except that a candidate already superseded by a newer stable
  patch of its own minor version is skipped.
- **Gate per pair**, as below.
- **Idle and healthy only.** Any Codex job, native client or unhealthy
  component makes the run skip. A promotion never restarts an unhealthy
  installation as a side effect.
- **Automatic rollback** when a post-switch check fails.

A Hub-hosted model turn cannot stage, promote or roll back on its own. The
command is run by the host update tool, or by an agent executing the owner's
explicit request, like `hub_deploy`. The consultation advised
removing the agent path; it is kept because the owner runs no commands
(ADR 0092), and it refuses inside a Codex turn served by the server it would
restart. A user-owned store next to same-UID `full` agents is operational
separation, not a security boundary (ADR 0072).

### Store

A separate store directory with marker component `codex-cli-store`, managed by
the store code of ADR 0113 through a component descriptor. It has no `current`
link: the server manifest is the only pointer. An object is a tree:

| Path | Content |
| --- | --- |
| `objects/<tree-sha256>/` | Read-only extracted package |
| `candidates/<tree-sha256>.json` | Version, tree digest, entrypoint digest, registry integrity and signature key, admission time |
| `pairs/<hub_git_sha>-<predecessor>-<candidate>.json` | Gate receipt, with the gate revision and the persistent-state result |

The tree digest covers every relative path, its content and its executable
bit. The entrypoint digest stays separate because the manifest pins it.
Admission verifies the tarball first, then extracts it into a temporary
directory inside the store with a strict filter: regular files and directories
under the package root only; no links, devices, absolute or parent paths,
set-ID bits or oversize trees. `codex-package.json` must declare the supported
layout, target and entrypoint. Files become read-only before the object is
published by rename. A switch and every service start recheck the tree digest;
workers do not hash per turn.

### Runtime pointer and switch transaction

The private server manifest stays the only runtime pointer. A switch rewrites
its `codex_binary` pin to the entrypoint path inside the selected object and
the entrypoint digest. Existing identity checks in the service, `hub_deploy`,
nightly maintenance and the host tool's reader stay unchanged.

A switch is one transaction recorded in `pending.json` with the exact old and
new manifest identities, written durably before any unit stops:

`selection record → pending → quiesce → stop server → manifest → start → verify → commit`

The manifest is replaced by a durable atomic write with directory
synchronization. Only a verified commit makes a promotion successful; a
replaced manifest alone proves nothing. Recovery compares the manifest with
both recorded identities. An uncommitted switch is restored to the old
identity; a manifest matching neither refuses automatic repair. Every manifest
writer, including `hub_deploy`, resolves pending work first.

The pending record is the maintenance fence. While it exists, `hub_deploy`
refuses, and the boot start ([ADR 0088](0088-boot-time-codex-server-start.md))
first restores the old manifest identity, so a crash or reboot during a switch
is repaired without waiting for the next nightly run. The consultation
suggested a new fence in Hub state; this is not needed because stopped worker
units cannot lease work, Telegram input only queues durably, and every other
writer of the manifest or units already passes through the deploy lock or the
boot start.

The stdio fallback follows the same pin: a worker verifies the manifest's
object when it starts and starts that entrypoint, so both transports run the
same software. An installation without a server manifest keeps its configured
stdio executable.

### Start authorization

ADR 0088's own inventory replaces the operator receipt only for the first
start of a boot. This decision adds one more start path: a switch or rollback
start, authorized by the pending record bound to the expected manifest digest,
after a fresh same-UID inventory immediately before the start finds no server,
no native Codex client and no process able to lease Codex jobs. Queued work
then stays queued (ADR 0105). The inventory is a snapshot: a native client that
attaches after the new server listens is an ordinary client of the new
version, which this decision accepts.

### Gate without a model call

`python -m hermes_codex_router.codex_cli_gate` ships in every Hub release and
tests that release's own client code against one candidate, with the active
object as predecessor. It runs in the ADR 0113 `bwrap` isolation with its own
network namespace, a temporary Codex home and a fictional local Responses API
that answers each turn with that turn's challenge. It drives the production
client, transports, permission projection and rollout reader, and requires:

1. `--version` names the admitted version; the package layout matches.
2. The candidate starts as the service starts it (`app-server --listen unix://`
   under the temporary home); the production client completes the handshake
   and Hub's capability check over the Unix socket.
3. Model discovery through the production code reads every page.
4. A new thread and turn under `danger-full-access` and `never` completes with
   the expected message, identities and usage, and Hub's rollout reader finds
   the exact terminal evidence in the file the candidate wrote.
5. A thread written by the predecessor resumes under the candidate, and the
   resumed request carries the earlier exchange.
6. Interrupting a stalled stream ends the turn as interrupted.
7. An overload the fictional server actually returned ends as Hub's provider
   failure, not success.
8. A stdio fallback turn completes through the production fallback path; an
   adopted thread resumes exactly or refuses.
9. **Rollback on real state.** A copy of the installation's Codex state is
   taken with SQLite's backup interface (WAL included), with a bounded set of
   recent rollouts and the session index, without credentials. The candidate
   starts on it and completes a turn; then the predecessor starts on the same
   copy, opens its databases, resumes the candidate's thread and an older real
   thread, and completes a turn. Any failure refuses the promotion. This is
   the evidence that rollback needs no restore. The copy stays private to
   the gate and is removed after it.

Evidence names the predecessor and the gate revision and is reused only for
them. A gate that could not run records nothing; a failed gate quarantines the
pair. A failed post-switch check also quarantines the pair, so a candidate
that cannot start with the real configuration costs one fenced restart, not a
retry every night. The consultation suggested gating an allowlisted copy of the
real configuration as well; this is deferred because that projection would
need maintenance with every Codex configuration change. The post-switch check
proves startup, effective configuration, protocol and readiness, not
credentials or inference routing.

### Switch steps

`codex-promote`, under the deploy lock, each step with a bounded deadline:

1. Recover an unfinished switch.
2. Check the window. Admit the newest stable version if new. Pick the newest
   eligible candidate: aged, not superseded, not quarantined, newer than the
   active object, gate passed for the active release and predecessor (run the
   gate when missing). None: exit 0, current.
3. Preflight without changes: no Codex job in any state; the server-start
   gates (no unsettled controls, read claims or non-Telegram writers); scope;
   the server active with the pinned executable and listening, and every
   worker healthy at the active revision; the command does not run inside the
   server's process tree. Otherwise exit 0, skipped.
4. Write the selection and pending records. Stop the Codex worker units and
   confirm the stop jobs finished and their processes are gone. Recheck the
   jobs: work queued after the fence stays queued; leased or executing work,
   which a stopped worker cannot create, would mean another writer and ends
   in step 8.
5. Run the start inventory. Stop the server unit with a bounded wait and
   confirm its process is gone; a stop that timed out is not a stop.
6. Write the manifest and start the server through the switch start path.
7. Post-check: listener ready; unit executable equals the new pin and digest;
   production handshake and version over the socket. Start every worker unit
   and confirm its exact revision and socket transport. Commit, remove the
   pending record and write the run receipt: exit 0, promoted.
8. On any failure after step 4: stop workers that started, restore the old
   manifest, restart the server through the same path, verify it and every
   worker, then remove the pending record: exit 1. If the previous
   configuration cannot be verified, leave the pending record (the fence), do
   not report restoration, and exit 2 for inspection; the existing monitor
   alerts on the missing listener.

Automatic restoration never runs another gate: reverse compatibility was
established by check 9 before the promotion, and both objects are retained.
`codex-rollback` uses the same steps; a discretionary rollback to an older
selection first gates that pair with the active object as predecessor.
`codex-status` is read-only and reports active and previous object, version,
candidates and eligibility, pair evidence and an unfinished switch. Exit
codes are those of ADR 0113.

Every Hub deploy runs the new release's Codex gate for the active object
before switching and refuses on failure; a rollback to a store release gates
the pair when evidence is missing.

### Migration and retention

The first store release seeds the store with a copy of the currently pinned
tree, verified against the pin, and gates that pair. Seeding does not touch
the manifest, so it needs no restart. The first promotion's pending record
names the original root-owned path as the old identity, and its rollback
target is the seeded copy. After the first verified switch the root-owned
tree is unused; removing it is the owner's choice.

Retention follows ADR 0113 and always keeps the active object and the rollback
target. A Codex object is about half a gigabyte.

## Consequences

- Hub's Codex follows the publisher within about two nights without `sudo`
  or a Hub release, and the host tool's alignment then moves the interactive
  CLI forward instead of back.
- A switch restarts the app-server only when Codex is idle. Messages sent
  during a switch wait in the queue for about a minute; nothing is replayed.
- The switch closes the restart owner-step defect only for this narrow,
  independently run case; maintenance from inside a Codex turn keeps refusing.
- The host backup must capture the store's records, the active and rollback
  objects and the manifest. The host tool must follow Hub's pin and stop
  aligning the interactive CLI downward.
- Registry signatures prove registry authenticity, not the publisher's build;
  Sigstore provenance verification is deferred.
- Approval-bearing installations and Hub monitor drift reporting are not part
  of this slice.

## Rejected alternatives

- **`sudo` per update** or a root-owned store: needs the owner each time.
- **A `current` link resolved at service start** (the ADR 0113 pointer): every
  identity check and the host tool's reader would have to resolve it, while a
  restart is needed anyway.
- **Switching while a turn runs** or waiting for one: interrupts work or
  holds the deploy lock indefinitely.
- **Rollback evidence from a fresh home only:** proves nothing about the
  installation's accumulated databases.
- **Gating in the real Codex home:** touches live state and credentials.
- **The host tool installing Codex for Hub:** keeps two owners of one pin.
- **Approval simulation, staged rollouts or an upgrade ladder:** not needed
  for the authorized scope.
