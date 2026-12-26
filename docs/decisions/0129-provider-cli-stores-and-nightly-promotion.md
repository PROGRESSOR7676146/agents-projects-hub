# ADR 0129: Provider CLI stores and unattended nightly promotion

> [ADR 0152](0152-shared-host-cli.md) supersedes Hub ownership of the interactive CLI and separate Claude timing
> for shared installations. The original design below records the earlier contract.

Status: proposed, 2026-12-13. Revised the same day to cover every provider
CLI, not only Codex. The standing authorizations below are owner decisions of
2026-12-13. The design was revised after two GPT Astra consultations. For the
Claude store, the baseline rule and the reverse resume of the
[gate](#gate-without-a-model-call) are implemented in source, and so is the
capture barrier and restore of [ADR 0130](0130-claude-store-archive-capture.md).
On 2026-12-22 the owner chose Codex first after the common core. The
[inactive-store qualification](../operations/CODEX_CLI_STORE.md) and
offline switch transaction are source candidates. Live switching and
activation remain separate.
Date: 2026-12-13.
Supersedes: the update part of [ADR 0048](0048-out-of-band-update-and-incident-plane.md)
for the Codex CLI of Hub's app-server and stdio fallback, and for the
OpenCode and Antigravity CLIs of Hub workers.
Extends: [ADR 0113](0113-claude-cli-store-and-nightly-promotion.md), which
keeps its Claude decisions except where this record names a change, and
[ADR 0088](0088-boot-time-codex-server-start.md).
Amends: [REQ-OPS-005 and REQ-OPS-015](../product/PERSISTENCE_AND_RECOVERY.md).

## Context

Hub runs four native provider CLIs, and none of them follows the publisher
in a checked way:

- **Codex** runs as an independently owned app-server
  ([ADR 0073](0073-tlive-approval-evidence-and-server-custody.md), ADR 0088)
  with the official stdio server as fallback (REQ-AUTH-004). A private server
  manifest pins the executable by absolute path and SHA-256, and the service,
  `hub_deploy` and nightly maintenance compare the running executable with it.
  In the reference installation a privileged installer placed the pinned tree
  in a root-owned directory, so no agent can install a new version without
  `sudo`. Nothing in Hub requires root ownership. The owner's host update tool
  aligns the interactive CLI to Hub's pin, so nothing ever moves Hub forward.
  Hub fell more than ten minor versions behind.
- **OpenCode** runs from a per-user npm installation that nothing updates or
  pins by digest.
- **Antigravity** is updated every night by the host update tool, outside Hub
  and without any check that the new version still works with Hub's adapter.
  An installation may start it through its own launch wrapper that sets a
  private route and sandbox.
- **Claude** has the digest store of ADR 0113, implemented but not yet
  installed. Its archive capture barrier, a refused seed gate and the
  quarantine of a seed pair are still open.

OpenCode, Antigravity and Claude start once per turn; a new version takes
effect at the next turn. Codex is a long-lived server: a new version takes
effect only when the server restarts, which disconnects every client and
would interrupt a running turn. No reusable, independently controlled
server-restart operation exists
([owner-step defects](../operations/OWNER_STEP_DEFECTS.md)).

Codex, OpenCode and Antigravity keep versioned SQLite databases and other
state in their own state directories, which the owner's interactive CLI
shares, and Hub reads Codex's rollout files for exact terminal evidence. A new
version may migrate that state so that the previous version can no longer
open it, which would break a rollback. Claude keeps line-oriented transcript
files.

The first consultation (GPT Astra, 2026-12-13, Codex only) agreed with reusing
the ADR 0113 store and with the server manifest as Codex's pointer. Before
unattended use it required rollback evidence on the installation's real
persistent state, a crash-recoverable fenced switch, an explicit start
authorization, bounded failure handling and registry signature verification.
The second consultation accepted the extension to all four CLIs and required
fencing access to shared state rather than only checking for jobs,
crash-recoverable pointer switches, an explicit executable contract for
launch wrappers, fresh real-state evidence for every promotion, a baseline
run before any quarantine, and enabling each CLI separately. Its second round
added fencing the owner's interactive CLIs as well, the real-state check
inside the Codex fence and starting Codex workers only after the commit. This
record follows both consultations except where a section says otherwise. The
archive owner's review then found two crossings with Hub releases: a Hub
release rollback refuses a server manifest that a later Codex switch changed,
and the 0.11.51 nightly planner and selector refuse any installation with a CLI
store.

## Decision

### Standing authorizations

The owner authorized unattended nightly promotion without a per-run
confirmation: of the Claude CLI on 2026-11-25 (ADR 0113), of the Codex CLI on
2026-12-13, and on 2026-12-13 asked that OpenCode and Antigravity follow the
same path. Every promotion is bounded as follows:

- **Official source only**, verified as the table below says before anything
  is extracted or executed.
- **Stable versions only**, never lower than the active one except by rollback.
- **Nightly window only**, rechecked before every switch. Recovery and rollback
  are allowed at any time.
- **Soak as in ADR 0113**: one day on Hub's admission clock, newest aged
  candidate. Codex additionally skips a candidate that a newer stable patch of
  its own minor version has superseded, because its patches are hotfixes.
  The other publishers number every release as a patch, so that rule would
  starve them.
- **Gate per pair and fresh real-state evidence**, as below.
- **Healthy and unused only.** An unhealthy component, a running process of
  the CLI or work that holds its lock makes the run skip that CLI. A promotion
  never restarts an unhealthy installation as a side effect.
- **Automatic rollback** when a post-switch check fails.
- **Scope per CLI.** Claude: only the unconfined `host` profile (ADR 0113).
  Codex: only the local `full` profile
  ([ADR 0096](0096-codex-full-access-profile.md)) with `tlive_enabled: false`
  ([ADR 0116](0116-local-no-tlive-mode.md)), checked before every run and
  against the running candidate; no human approval passes through the
  app-server there, so the gate does not simulate approvals. OpenCode and
  Antigravity: installations whose store for that CLI is activated; Hub
  relays no approvals for them and runs them outside its namespaces
  ([security model](../SECURITY.ru.md)). Outside its scope a CLI refuses
  promotion.

A Hub-hosted model turn cannot stage, promote or roll back on its own. The
command is run by the host update tool, or by an agent executing the owner's
explicit request, like `hub_deploy`. The first consultation advised removing
the agent path; it is kept because the owner runs no commands (ADR 0092). A
run never switches a CLI that serves the turn it runs in: the lock or the
Codex preflight refuses it. A user-owned store next to same-UID agents is
operational separation, not a security boundary (ADR 0072).

### One store core, one store per CLI

The store code of ADR 0113 becomes a provider-neutral core for records,
selection, policy, retention and reporting. Acquisition, gates, state
snapshots and switches stay small per-CLI code; there is no generic
workflow or gate language. Each CLI has its own store directory with its own
marker component: `claude-cli-store` (unchanged), `codex-cli-store`,
`opencode-cli-store` and `antigravity-cli-store`. Separate stores keep
failures, retention and backup slices independent and leave the Claude format
unchanged. All stores follow ADR 0113 for admission records, pair and
quarantine records, run results, the soak clock, retention and the archive
capture contract that is still being completed for the Claude store. The
capture barrier then covers every store writer.

| | Claude | Codex | OpenCode | Antigravity |
| --- | --- | --- | --- | --- |
| Bytes from | The host tool's download | npm `@openai/codex@<v>-linux-x64` | npm `opencode-linux-x64@<v>` | Publisher's GitHub release, Linux x64 asset |
| Verified by | SHA-256 and size in the publisher's per-version manifest | SHA-512 `integrity` and registry ECDSA signature | As Codex | Asset SHA-256 digest from the GitHub API |
| Object | File | Tree | Tree | Tree |
| Versioned shared state | No | Yes | Yes | Yes |
| Runtime pointer | Store `current` | Server manifest | Store `current` | Store `current` |
| Switch | Pointer | Fenced server restart | Pointer | Pointer |
| Gate server | Messages API | Responses API | The configured provider's API | Gemini API |

Metadata is fetched over HTTPS from the publisher's origin without redirects,
with bounded sizes. npm tarballs come from the registry origin without
redirects; a registry signature must verify against a registry key pinned in
the Hub release. An unknown key refuses new admissions; existing objects and
rollback stay usable. For Antigravity the release pins the publisher's
repository and the asset name; the release must be a stable, non-draft tag and
the digest well formed. GitHub serves release assets only through a redirect,
so the bytes may follow one redirect to an allowlisted GitHub asset host,
carry no credential and are accepted only when their SHA-256 equals the
digest the API reported. Different bytes for an already admitted version are
refused for every CLI. Registry signatures prove registry authenticity, and
the Claude and Antigravity checksums prove only the HTTPS origin; neither
proves the publisher's build.

A tree object is extracted only after the archive verified, into a temporary
directory inside the store, with a strict filter: regular files and
directories under the package root only; no links, devices, absolute or parent
paths, set-ID bits or oversize trees. The per-CLI code names the entrypoint
and the expected layout; Codex additionally checks its `codex-package.json`.
Files become read-only before the object is published by rename. The tree
digest covers every relative path, its content and its executable bit; the
entrypoint digest is recorded separately. A switch rechecks the object's
digest; workers do not hash per turn.

### One lock and one launcher per store

Every store has one lock file, and every process of the CLI that can touch
its state starts through the same rule:

- A Hub start, model discovery and the Codex stdio fallback included, takes
  the lock shared, waiting a bounded time and otherwise refusing visibly. It
  refuses visibly and starts nothing while `pending.json` exists, because the
  switch's owner is then gone. It resolves the active selection, which is
  `current` or, for Codex, the manifest pin, to the real entrypoint path,
  starts that file as a child, and holds the lock until the child has exited.
  A running process keeps its file.
- Interactive use goes through Hub's launcher, which applies the same rule and
  forwards the CLI's arguments, terminal and signals. It depends only on the
  store, the manifest and the lock, not on running Hub services, so it works
  while Hub is down. The host update tool points every entry of a CLI with
  versioned shared state at it, emergency entries and every route of a
  wrapper included. While `pending.json` exists, no entry bypasses the
  refusal.
- A switch or rollback takes the lock exclusively without waiting; a busy lock
  means skip, which also covers an interactive session left open. It holds the
  lock through recovery, the final checks, the switch, the post-check and any
  restoration, until the commit.
- The next `cli-promote` or `cli-rollback`, at any time, recovers an
  unfinished switch before anything else. A pointer switch is restored to the
  old selection; a Codex switch follows its own commit rule below, so one
  whose window amendment is durable is completed. A pointer or manifest that
  matches neither recorded identity needs inspection.

A same-UID inventory under the exclusive lock remains the backstop for
processes started some other way: a switch of a CLI with versioned shared
state skips while any process of the CLI runs, matched by file identity so
that namespaced launches count.

The managed Codex app-server is not a client of this lock. It never takes
the lock and starts only through its service's start paths (ADR 0088 and the
switch start path below). Inside a switch, that start runs under the switch's
exclusive lock, bound to the pending record and the exact manifest digest,
without taking the lock again; any start outside a switch refuses while
`pending.json` exists, and the boot start resolves a pending record under the
exclusive lock. An ordinary start of the server takes the lock exclusively
for its checks and its start, so it cannot interleave with a switch. Before
the server stops, the inventory exempts only the
verified managed instance, the service unit's main process running the
pinned entrypoint; an interactive client, a stdio fallback or any other
process of the CLI makes the switch skip. After the stop, no server and no
client may remain.

An installation that starts a CLI through its own wrapper declares it in its
configuration. Hub and the launcher then run the wrapper with the resolved
absolute entrypoint as its first argument, followed by the CLI's arguments,
and the wrapper must execute exactly that file, for turns and model discovery
alike. The wrapper keeps its route and sandbox; Hub owns the selection. Hub
cannot inspect the wrapper, so this is a contract of the trusted
installation, not something Hub proves. A wrapper that cannot follow it leaves
that CLI unmanaged.

This amends ADR 0113 for Claude: its starts take the shared lock and refuse
during an unfinished switch, where before they ran the gated candidate.

### Pointer switch: Claude, OpenCode and Antigravity

These CLIs use ADR 0113's selection records, its one atomic `current` link and
its `pending.json`. Under the exclusive lock a switch recovers, checks the
window, scope and health, runs the inventory and, for a CLI with versioned
shared state, the fresh real-state check below, then writes the pending
record, replaces `current`, runs the post-check and commits; a failed
post-check restores and rechecks the old selection. A process that starts
after the commit runs the new version.

### Codex switch transaction

The private server manifest stays Codex's only runtime pointer; the Codex
store has no `current` link. A switch rewrites the manifest's `codex_binary`
pin to the entrypoint inside the selected object and its digest. The identity
checks in the service, `hub_deploy`, nightly maintenance and the host tool's
reader stay unchanged.

A switch is one transaction recorded in `pending.json` with the exact old and
new manifest identities, the run id, the target revision and the worker units
to start, written durably before any unit stops:

`selection record → pending → quiesce → stop server → real-state check → manifest → start → verify → commit → workers`

The manifest is replaced by a durable atomic write with directory
synchronization. Only a verified commit makes a promotion successful.
The commit point is the durable amendment of the active Hub window that binds
the old and new manifest digests (see
[Hub releases and the stores](#hub-releases-and-the-stores)); the pending
record is removed only after it. Recovery compares the manifest with both
recorded identities: a switch whose amendment exists is completed, any other
switch is restored to the old identity, and a manifest that matches neither
refuses automatic repair. Recovery records the resulting committed or
restored phase, with the worker units from the pending record, before it
removes that record, and never restores a switch whose amendment is
durable. Every manifest writer, including `hub_deploy`, resolves pending work
first.

The pending record is the maintenance fence. While it exists `hub_deploy`
refuses, and the boot start (ADR 0088) first resolves it by the same rule, so
a crash or reboot during a switch is repaired at the next boot.
No new fence in Hub state is needed: worker units stay stopped until the
commit, so nothing leases Codex work during the switch; Telegram input only
queues durably; and every other writer of the manifest or units passes
through the deploy lock or the boot start.

The stdio fallback follows the same pin: a worker verifies the manifest's
object when it starts and starts that entrypoint under the lock, so both
transports run the same software. An installation without a server manifest
keeps its configured stdio executable.

ADR 0088's own inventory replaces the operator receipt only for the first
start of a boot. A switch or rollback adds one start path, authorized by the
pending record bound to the expected manifest digest, after a fresh same-UID
inventory immediately before the start finds no server, no native Codex
client and no process able to lease Codex jobs. Queued work stays queued
(ADR 0105).

`codex-promote` steps, each with a bounded deadline:

1. Recover an unfinished switch.
2. Pick the candidate as in [Command](#command).
3. Take the lock exclusively. Preflight without changes: no Codex job in any
   state; the server-start gates (no unsettled controls, read claims or
   non-Telegram writers); scope; the server active with the pinned executable
   and listening, every worker healthy at the active revision, and no process
   of the CLI other than the verified managed server; the command does not run
   inside the server's process tree.
   Otherwise skip.
4. Write the selection and pending records. Stop the Codex worker units and
   confirm their processes are gone. Recheck the jobs: work queued after the
   fence stays queued; leased or executing work, which a stopped worker cannot
   create, means another writer and ends in step 10.
5. Stop the server unit with a bounded wait and confirm its process is gone; a
   stop that timed out is not a stop.
6. Run the fresh real-state check on a snapshot of the stopped state. A failed
   check quarantines the pair; a failed or inconclusive check ends in step 10.
7. Run the start inventory immediately before the start. Write the manifest
   and start the server through the switch start path.
8. Post-check: listener ready; unit executable equals the new pin and digest;
   the production client's handshake, capability check and version over the
   socket. Commit: write the window amendment durably, which is the commit
   point; record the committed phase and the intended outcome in the run
   record; then remove the pending record and release the lock.
9. Start every recorded worker unit that is not running and confirm its exact
   revision and socket transport. Record the service as confirmed: promoted.
   A worker that fails now is an ordinary worker failure on a committed
   switch: the run records inspection required and exits 2 without an
   automatic rollback, because healthy workers may already run work; an
   attended `cli-rollback` stays available.
10. On any failure in steps 4 to 8, before the commit: if a candidate server
    may be running, stop its unit with a bounded wait and confirm its process
    is gone; restore the old manifest if it changed; run the start inventory
    immediately before restarting the server through the same path; verify
    it; record the restored phase with the worker units to start and the
    run's intended outcome, reason and exit code; then remove the pending
    record. Only then start and verify every worker, as in step 9.
    That exits 1, or 0 skipped when only the real-state check was
    inconclusive. If the previous configuration cannot be verified, leave the
    pending record and the workers stopped, do not report restoration, and
    exit 2; the existing monitor alerts on the missing listener.

A version is confirmed at the commit, but a run is complete only when its
service is confirmed. Every `cli-promote` and `cli-rollback` takes a
caller-supplied `--run-id` and writes a durable run record in the store
before its first effect, advanced at every phase: started, committed or
restored, service confirmed, or inspection required. Its terminal entry for
each CLI holds the outcome, the reason and the exit code, no-switch results
included, and `cli-status --run-id` returns them, or `service_pending` for an
unfinished return to service, so the caller never needs another mutating call
to learn a result. When the process is lost between the commit or
restoration and the confirmed service, the pending record or the run record
still names the target revision, the worker units to start and the intended
outcome, reason and exit code, which a resumption preserves.

An unfinished return to service is a fence for every writer of the Hub
revision, the manifest or the units: Hub deploys and rollbacks, the nightly
executor and every other store action resolve it first or refuse. A later
call with the same run id resumes only that return to service; it starts only
the recorded worker units that are not running and confirms their revision
and transport, never rolls back a committed version for this, and neither
replays nor reassigns queued work, which workers lease again as usual. An
inspection-required result keeps the fence. Only a resumption that confirms
the service, or an explicit `cli-rollback` run as an attended resolution,
lifts it; that rollback first tries the resumption. A call with the run id of
a complete run returns the recorded result without new effects.

Acceptance covers: an idle healthy server allows a switch; an open
interactive client or stdio fallback makes it skip before anything stops;
after the client closes, both the candidate's start and the restoration of
the previous server succeed; a start outside a switch refuses while
`pending.json` exists; and the process is lost after the commit before the
first worker, after some workers, and after the last worker before the
service is confirmed, on the new and on the restored server, and between the
window amendment, the run-record update and the removal of the pending
record. Status then
tells an unfinished return to service from success, and resumption starts no
worker twice and replays no job.

### Gate without a model call

Every Hub release ships a model-free gate per CLI, the Claude gate of ADR 0113
included. It tests that release's own adapter against one candidate, with the
active object as predecessor, in the ADR 0113 `bwrap` isolation with its own
network namespace, a temporary home and a fictional local server of the CLI's
API that answers each turn with that turn's challenge. It drives the
production argv, environment construction and output parser. For every CLI
it requires:

1. `--version` names the admitted version, and the layout matches.
2. A new session completes with the expected message, identities and usage.
3. A session written by the predecessor resumes under the candidate, and the
   resumed request carries the earlier exchange.
4. **Reverse resume:** the predecessor continues both the session carried
   across the switch and a session the candidate created, so a rollback can
   continue sessions started after a promotion. This is new for Claude. The
   reverse legs run last; a rollback needs only the forward scenarios.
5. An overload the fictional server actually returned ends as Hub's provider
   failure, not success.

Codex additionally requires the service's start form (`app-server --listen
unix://`) with the production handshake and capability check, model
discovery that reads every page, a new turn under `danger-full-access` and
`never` whose exact terminal evidence Hub's rollout reader finds, an
interrupted stalled stream that ends as interrupted, and a stdio fallback turn
through the production fallback path, where an adopted thread resumes exactly
or refuses.

The candidate also continues a session it created itself, so evidence for a
transition covers everything that evidence for the candidate alone does.
When the candidate fails, the predecessor runs the same scenarios against
itself as a baseline, and the candidate runs once more. A pair is quarantined
only when the baseline passes and the candidate fails the same way twice, and
that verdict binds only that predecessor: from another one the candidate gets
its own verdict. Only a well-formed SHA-256 digest of the predecessor narrows
a record this way; a record whose predecessor is missing or damaged refuses
for the release, like an unreadable one, but is no verdict for pruning, which
keeps the build (2026-12-13). Among records without `scope`, only the shape
of one of their two writers is a verdict: an abandoned switch
(`abandoned_by_switch` with outcome `success` or `revert`) or a failed ADR 0113
gate of the same release and digest that names its failure and carries no
baseline run. Any other record, an empty one or another `scope` value
included, is damaged in the same way: it refuses the release but does not by
itself revoke the build's retention (2026-12-14). Ordinary retention expiry
still applies, and so does a valid refusal of any Hub release, not only the
active one: a candidate that another release refused may be deleted and then
needs a new admission and soak. A gate that timed out or could not run, a predecessor that
could not write its session, a broken fixture, a missing prerequisite, a
failure that does not repeat, a candidate that is its own predecessor (a first
seed or a new Hub release's check of the active object) or a predecessor that
fails too records an inconclusive run without a verdict: no promotion, a later
run tries again. This replaces ADR 0113's quarantine on any failure; its
existing quarantine records keep refusing for their release. Evidence names
the predecessor and is keyed by the Hub release whose gate ran it; it is
reused only for them. A failed post-switch check also quarantines the pair, so a
candidate that cannot start with the real configuration costs one switch, not
a retry every night. Gating an allowlisted copy of the real configuration, as
the first consultation suggested, is deferred because that projection would
need maintenance with every configuration change of the CLI. The post-switch
check proves the pointer, version, startup and, for Codex, protocol and
readiness; it does not prove credentials or inference routing.

### Fresh real-state check

For a CLI with versioned shared state, every switch except an automatic
restoration runs one more check on a fresh snapshot of the installation's
state, in the same isolation and with a bounded deadline. The snapshot takes
the databases through SQLite's backup interface, write-ahead log included,
plus the other state files that the CLI's own recipe names, never
credentials. The candidate completes a turn on
the snapshot; then the predecessor opens it, resumes the candidate's session
and an older real session, and completes a turn. A timeout or an
inconclusive run means no switch. The snapshot stays private to the check and
is removed after it.

This is rollback evidence for this installation's state at this moment, not
proof of general backward compatibility, so it is never cached. A CLI is
managed only after its snapshot recipe has been characterized and shown to
capture what its predecessor needs, including helper executables that the CLI
keeps or downloads outside its object. A CLI whose relevant state cannot be
captured and exercised stays unmanaged.

### Command

`scripts/hub_deploy.py` owns all stores under the deploy lock, so a promotion
never races a deploy, rollback or another promotion:

| Action | Effect |
| --- | --- |
| `cli-status [--cli NAME] [--run-id ID]` | Read-only: per CLI the active and previous object, version, candidates and eligibility, pair evidence, inconclusive runs, unfinished switch; with a run id, that run's recorded phase |
| `cli-promote [--cli NAME] --run-id ID` | Per CLI: recover an unfinished switch; in the window, admit the newest stable version if new and promote the newest eligible candidate |
| `cli-rollback --cli NAME --run-id ID` | Switch one CLI back to its rollback target |

An eligible candidate is aged, not superseded where that rule applies, not
quarantined, newer than the active object, and has passed the gate for the
active release and predecessor; the run executes the gate when that evidence
is missing. No eligible candidate means current. Claude candidates still come
from the host tool's download (`--candidate`); Hub fetches the others itself.

Every action except `cli-status` first refuses while an archive consumer
hold ([ADR 0127](0127-archive-consumer-gate-for-manual-deploys.md)) or an
unfinished Hub window exists. `cli-promote` takes a `--deadline`: it starts a
switch only when the remaining time covers that switch's bounded steps and a
restoration. Its JSON result carries, per CLI, an `outcome` (`promoted`,
`current`, `skipped`, `restored`, `service_pending`, `inspection_required` or
`refused`) and a `reason`, besides the exit code, so exit 0 never by itself
means that a version changed.

Without `--cli`, `cli-promote` handles every activated store in a fixed
order: Claude, OpenCode, Antigravity, then Codex, whose switch restarts a
server. Each CLI has its own result in the run receipt. A result that needs
inspection stops the remaining CLIs; a refusal or a restored failure does
not. The exit code is the most severe result, in the order 2, 1, 3, 0, with
ADR 0113's meanings. `claude-status`, `claude-promote` and `claude-rollback`
stay as aliases for `--cli claude`.

Automatic restoration never runs another gate: reverse compatibility was
established before the switch, and both objects are retained. A discretionary
rollback to an older selection first gates that pair with the active object
as predecessor, unless the active release promoted the active object from
that selection and the reverse legs of that run already proved it.

### Hub releases and the stores

Every Hub deploy runs the new release's gate for the active object of every
activated store before switching and refuses on failure. A CLI without an
activated store never blocks a Hub release.

After activation the server manifest's `codex_binary` belongs to the Codex
store, while its other fields stay with Hub's deploy window. A Codex switch
commits, under the deploy lock, by durably recording an amendment of the
active window that binds the exact old and new manifest digests. Window
recovery and rollback accept a manifest only in the window's own states or at
the end of such a chain of committed transitions; any other edit still
refuses as an unrelated edit, and a pending switch must be recovered first.

A Hub rollback never restores an old `codex_binary` from the window snapshot.
It writes the previous release's own fields and chooses the Codex object
deliberately: the active object when the rollback release has gate evidence
for it or passes the gate now; otherwise the newest retained object with
evidence for the rollback release, switched through the Codex transaction as
part of the rollback; otherwise it refuses for inspection. The per-turn CLIs
follow the same rule through their `current` link and pair evidence.
Acceptance covers the chain Hub release, committed `codex-promote`, Hub
rollback, together with a foreign manifest edit and an interruption before the
commit.

The 0.11.51 nightly planner, selector and executor refuse any installation
with a CLI store. Before a store is activated on an installation that takes
Hub releases at night, the nightly plan and ticket must bind every activated
store's active object and its pair evidence for the candidate release, and the
executor must recheck them under the lock. Store activation and these
semantics change the nightly compatibility contract (the `claude_store` epoch
and new store epochs), so they need a newly qualified nightly kit; a kit
qualified without stores does not cover them.

### Host update tool

> Historical design, superseded by [ADR 0152](0152-shared-host-cli.md).
> Do not implement the ordering below for shared installations.

Hub owns the CLI versions its workers run. The host update tool calls
`cli-promote` nightly, after the backup and Hub's own release window have a
definite outcome, and reads committed versions only from `cli-status`, never
from the manifest, which can change before a commit. It stops installing
Antigravity for Hub once Hub's Antigravity store is activated; until then it
keeps its current update, so there is no gap.

An interactive Codex, OpenCode or Antigravity shares that CLI's versioned
state, so it runs through Hub's launcher and therefore Hub's active
selection. It follows rollbacks too, and the real-state evidence stays valid.
An interactive CLI updated ahead of Hub would migrate shared state before any
check and could break Hub's rollback, so the host tool does not install one.
Pointing the interactive command at the launcher once replaces the host
tool's version alignment for these CLIs, downward after a rollback included.
The archive owner proposed aligning interactive CLIs only upward; the owner
chose exact following on 2026-12-13.
Claude, which keeps no versioned shared state, keeps ADR 0113's order: the
host first, Hub after the soak.

### Rollout, migration and retention

Implementation order changed on 2026-12-22. Codex comes directly after the
common core because its server, fallback and terminal share versioned state.
OpenCode follows. This changes development priority only.

Each CLI is enabled separately, in this order: Claude's open store items
first (the refused seed gate, the quarantine rule above, the capture
barrier), then the common core, then OpenCode, Codex and, once its wrapper
contract and state recipe are characterized, Antigravity. On an installation
that takes Hub releases at night, nightly support for stores with a newly
qualified kit precedes the first activation. A store is activated on the
owner's request as an installation step.

Activation seeds the store with the version in use, admitted from the
official source as a normal candidate and compared byte for byte with the
native executable that runs now, not a launcher or wrapper: the Codex
entrypoint with the manifest pin, the OpenCode and Antigravity executables
that the installation names. A mismatch or a version the publisher no longer
serves refuses activation of that CLI, which then stays on its current path.
The seed pair is gated with itself as predecessor. Claude keeps ADR 0113's
seeding from the active release.

Seeding changes no runtime pointer. Activation then points Hub at the store:
the OpenCode executable in Hub's configuration, the Antigravity wrapper
declaration together with the wrapper's own change, and the first Codex
switch, whose pending record names the original root-owned path as the old
identity and whose rollback target is the seeded object. After that switch
the root-owned tree is unused; removing it is the owner's choice.

Retention follows ADR 0113 and always keeps the active object and the rollback
target. An object is about half a gigabyte for Codex and about a third for
OpenCode and Antigravity.

## Consequences

These are consequences of the original proposal. Separate host and Hub
release timing is superseded for shared tools by [ADR 0152](0152-shared-host-cli.md).

- Hub's CLIs usually follow their publishers within about two nights without
  `sudo` or a Hub release. Gate availability, provider activity and release
  timing can stretch that.
- Antigravity reaches Hub about one day later than the host tool's direct
  update did, but only after a compatibility check, and Hub gains a rollback
  for it.
- A Codex switch restarts the app-server only when Codex is idle. Messages
  sent during a switch wait in the queue for a few minutes, the real-state
  check included; nothing is replayed. The switch closes the restart
  owner-step defect only for this narrow, independently run case; maintenance
  from inside a Codex turn keeps refusing.
- A turn of a per-turn CLI that starts during a switch waits up to a bounded
  time for the lock. After a crashed switch the CLI refuses work until the
  next command run recovers it.
- Interactive Codex, OpenCode and Antigravity follow Hub's version, downward
  after a rollback too, and an interactive session left open postpones that
  CLI's switch. A manual interactive update outside the launcher is undone by
  the host tool; Hub's nightly promotion moves both forward instead.
- The host backup captures, per store, the active object and one confirmed
  rollback target, the records needed to restore that pair and the Codex
  manifest, in one slice under the capture barrier without an unfinished
  switch; other candidates and objects are not needed. A restore rechecks the
  tree digests before use, and the first Codex rollback target is the seeded
  store object, not the original root-owned tree.
- Gates run each CLI offline. A version that cannot start without network
  produces inconclusive runs and is not promoted; characterizing each CLI's
  offline start comes before its gate.
- Approval-bearing Codex installations, Sigstore provenance and Hub monitor
  drift reporting are not part of this decision.

## Rejected alternatives

- **`sudo` per update** or a root-owned store: needs the owner each time.
- **A separate design per CLI:** four times the code and review for the same
  guarantees. **A generic descriptor language** for acquisition and gates:
  hides four different lifecycles behind configuration.
- **One store directory for all CLIs:** couples retention, failures and
  backup slices, and changes the Claude format.
- **A `current` link for Codex resolved at service start:** every identity
  check and the host tool's reader would have to resolve it, while a restart
  is needed anyway.
- **Switching Codex while a turn runs** or waiting for one: interrupts work or
  holds the deploy lock indefinitely.
- **An idle-job check instead of a lock:** a turn, a model listing or an
  interactive process can start right after it.
- **Proving the wrapper by `--version`:** two independently selected
  executables can report the same version. **Moving the wrapper's route and
  sandbox into Hub:** Hub should own the selection, not the installation's
  routing.
- **Interactive CLIs at or above Hub's version:** shared state migrated by an
  unchecked version voids rollback evidence. **Separate state directories for
  Hub and interactive use:** would break moving a Hub session into the
  terminal and back.
- **Cached or fresh-home-only rollback evidence:** proves nothing about the
  installation's current state.
- **Gating in the real state directories:** touches live state and
  credentials.
- **The host tool installing a CLI for Hub,** as it does for Antigravity
  today: keeps two owners of one version and checks no compatibility.
- **Approval simulation, staged rollouts or an upgrade ladder:** not needed
  for the authorized scope.
