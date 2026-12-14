# ADR 0130: Archive capture of the Claude CLI store

Status: accepted direction, 2026-12-13 (owner decision on restore proof,
agreement with the archive owner, two GPT Astra consultations). The capture
barrier, the capture command, restore and the rollback boundary are
released in v0.11.52. The optional new history (2026-12-14) is implemented in
source. Activation still waits for a joint cold restore.
Date: 2026-12-13.
Amends: [ADR 0113](0113-claude-cli-store-and-nightly-promotion.md) (its backup
consequence) and [ADR 0127](0127-archive-consumer-gate-for-manual-deploys.md)
(a consumer hold does not stop a capture).
Extends: [ADR 0129](0129-provider-cli-stores-and-nightly-promotion.md), whose
other stores adopt this contract when they are built.

## Context

ADR 0113 said only that the host backup must capture the selection record and
each object once. A file-by-file copy of a live store can mix two states: a
`current` link from one switch, a selection or object from another, or an
object that prune removed between two reads. The archive owner's upload takes
minutes, so no barrier can last until its snapshots exist.

Every store file is published as a new inode: written to a fresh temporary
file, synced and renamed. Nothing is reopened for writing, truncated or
chmod-ed after publication; prune and recovery only unlink. A hard link to a
published file therefore keeps its bytes.

Two store writers ran outside the deploy lock: the run receipt of
`claude-promote`, `claude-rollback` and `claude-status`, written after the
lock was released, and store preparation in `plan` and `deploy` (seed,
recovery and pair gates), which ran after the deploy action had released the
lock.

The owner decided on 2026-12-13 that a cold restore proves only the current
selection and, optionally, one rollback target captured with it ("variant B").
A causal history chain is not built unless the owner asks for it separately.

## Decision

### The barrier is the deploy lock

Every store write holds the deploy lock: store preparation in `plan` and
`deploy`, every Claude store command including its run receipt, deploy and
rollback windows, and later restore activation. Store preparation rechecks
under the lock that the release it discovered earlier is still active and
otherwise refuses, so a recovery never runs another release's check. A capture takes the same lock.
ADR 0129's per-store lock orders CLI starts, which only read, so a capture does
not take it. When ADR 0129's other stores exist, one acquisition of the deploy
lock captures every activated store.

Lock waits are bounded, make no attempt after the wait has expired and end
with the distinct reason `deploy lock is busy`:

| Action | Wait |
| --- | --- |
| `claude-capture` | 60 s by default, `--wait` up to 600 s |
| `claude-promote`, store preparation in `plan` and `deploy` | 30 s |
| `claude-rollback` | 10 s |
| `claude-status` and every other deploy action | none, as before |

### Phase 1 under the lock: freeze and link

`hub_deploy.py claude-capture --installation FILE --into DIR [--wait S]`
refuses before linking anything when the store has an unfinished switch, is
not initialized, has no current selection or no valid boundary, when the
active release does not
run the store, or when a Hub deploy window or configuration amendment is
unfinished. An archive consumer hold does not refuse a capture, which changes
nothing in Hub and may be what the consumer needs to clear the hold. The
capture never changes the hold.

`DIR` must be an existing, empty, canonical directory owned by the user with
mode 0700, outside the store and on its filesystem, whose ancestors pass the
store's own ancestor rule (owned by the user or root, not writable by others
unless sticky). The caller uses it
exclusively until the command ends. Under the lock Hub discovers the active
release, freezes the capture and builds `DIR/store/`:

- `store.json`, `boundary.json`, a new `current` link and the five fixed
  directories;
- the current selection and, when the rule below includes it, the rollback
  target: the selection directory, its record, a new `claude` link and the
  object it names;
- for each included digest its admission receipt (required) and every pair
  record for that digest (any release);
- every quarantine record.

Regular files are hard links; links are recreated from their stored text,
never followed; directory modes are copied. Results, other candidates and other
objects are left out.

The rollback target is the current selection's `previous`. It is included
(`included`) unless one of rollback's static refusals applies: listed in the
store's restore boundary (`boundary`, whether or not a selection of that name
exists), same CLI as current (`same_cli`) or quarantined for the active release
after the current CLI (`quarantined`). A rollback may still run its gate and
refuse an included target. Without `previous` the disposition is `none`. After
successive rollbacks retention can remove the selection that `previous` names; rollback
then refuses, and the capture records `missing` and proves the current
selection only. A target that exists but is invalid, a missing admission
receipt or an unsafe record refuses the capture instead of producing a smaller
one; so does any lookup error other than a missing entry, the unfinished-switch
check included.

The frozen capture holds a random capture ID, the time, the store path and
marker, the active Hub revision, the policy versions (store schema 1,
quarantine scope rule 2 of ADR 0129), the current selection, the rollback
target with its disposition, the boundary its restore writes and every path with its
type, mode and link text. Nothing after the lock reads the live store again.

The work under the lock checks a 10-second monotonic deadline between steps,
also while listing pair and quarantine records, and refuses as soon as the
listed records and linked files exceed 10,000. Content hashing is never done under
the lock. A slow or stalled filesystem call can still exceed the deadline, so
the command reports the measured lock time (`hold_ms`), which includes the
release discovery. In a local measurement with two 340 MB objects the work
under the lock took about 10 ms, and about one second with 9,990 quarantine
records; hashing afterwards took two to four seconds. The deadline is a
target, not a guarantee.

### Phase 2 without the lock: hash and publish

Hub checks that `DIR/store` holds exactly the frozen paths with the frozen
types, modes and link texts, syncs its directories, hashes every file, checks
that each object hashes to its name, that the current and target records match
the frozen ones, including the current selection's `previous`, and that each
admission receipt names its selection's digest and version and its object's
size, and writes `DIR/capture.json` last. Its presence marks a
complete slice. Exit 0 prints `captured`; any failure exits 3, `refused`, and
Hub removes what it created after releasing the lock: only `DIR/store` and
`DIR/capture.json`, after checking that `DIR` is still the directory it
validated. Removal never changes the mode of a linked file. A directory that was refused before linking
is never touched.

Hub never deletes a completed slice. Its hard links keep the captured objects
on disk, at most two objects, until the archive owner removes `DIR` after
uploading it.

### Record and verifier contract

`capture.json` holds `kind` (`hub-claude-store-capture`), `schema` 1,
`capture_id`, `captured_at`, `store`, `marker`, `hub_git_sha`, `rules`,
`current`, `rollback` (`previous`, `disposition`, `target`), `boundary`,
`hold_ms`, `inventory` and `inventory_sha256`. `boundary` is the boundary that
an ordinary restore of this slice writes, in the format below; the slice's own
`boundary.json` is the inherited part. The inventory lists every path
under `DIR/store` once, sorted, as relative POSIX paths: directories with
`mode`, files with `mode`, `size` and `sha256`, links with `target`.
`capture.json` itself is outside it. `inventory_sha256` is the SHA-256 of the
inventory encoded as JSON with sorted keys, separators `,` and `:` and ASCII
escapes.

An independent verifier accepts a capture only when:

- the restored tree has exactly the inventory, with those types, modes, sizes,
  digests and link texts;
- `store.json` equals the marker, `current` names the recorded current
  selection, each selection's record matches the recorded summary and its link
  names `../../objects/<sha256>/claude`, and each object hashes to its name;
- each included digest has its admission receipt with that digest, the
  selection's version and the object's size; pair and quarantine records are
  present as listed;
- the rollback target is present exactly when the disposition is `included`,
  and it is the current selection's `previous`; with `none` the current
  selection has no `previous`; with `boundary` the slice's `boundary.json`
  lists it;
- `boundary` equals the merge below of the slice's `boundary.json`, the capture
  ID and the captured selections;
- `hub_git_sha` equals the release of the independently restored Hub tree.

Directory sizes, inode numbers, link counts and change times are not part of
the contract. A slice proves its own consistency, not that it holds every
quarantine record of the live store; an archive that needs that must keep its
own expectation.

### Archive owner, phase 2

The archive owner uploads `DIR` as is, binds the capture ID, the SHA-256 of
`capture.json`, its own expectation and both full snapshot IDs (Hub tree and
home tree), restores independently and verifies before advancing its accepted
pair, and keeps the previous accepted pair when that fails. Hub's own status is
not the acceptance oracle. The archive owner removes `DIR`, including one left
by an interrupted capture.

### The rollback boundary

Every store has `boundary.json`, created empty before the marker when the
store is initialized: `{"schema": 1, "captures": [], "unproven": []}`, exactly
these keys. `captures` lists the capture IDs of the restores behind this store,
oldest first, without repeats; `unproven` lists selection IDs, sorted and
unique; each list holds at most 1,000 entries. A missing or invalid record is
damage, never an empty boundary: rollback, selection writing (promotion) and
capture refuse, and status reports `damaged`. A restore writes the record once;
nothing changes it afterwards. Stores initialized by earlier releases have no
record and refuse until they are initialized again; none was activated.

A capture freezes the store's boundary as inherited and records the boundary
an ordinary restore will write. With `S` the captured selections:

```text
captures = inherited.captures + [capture_id]
unproven = sorted(inherited.unproven ∪ {s.previous | s in S, s.previous not null, s.previous not in S})
```

A captured selection whose ID is listed refuses the capture. The restore
recomputes the merge from the slice and refuses unless it equals the record,
so the archive owner knows the restored proof limit before restoring.

A rollback refuses a listed `previous` before any lookup or gate, whichever
selection names it; this survives rollback, which writes a new selection
copying the target's `previous`. Local promotions after a restore stay
eligible, and a rollback to the restored current selection is allowed.
Selection writing skips listed IDs, suffixes included, and refuses when none is
free, so a `previous` never comes to mean another selection. The boundary binds
IDs, not digests: it denies an identity, and an unproven predecessor's digest
may be unknown.

`claude-status` reports `boundary` and `rollback` with `previous` and a state:
`none`, `boundary`, `missing` (pruned), `present` (a selection exists, not a
promise that rollback succeeds) or `unknown` (damaged boundary). It no longer
refuses when `previous` was pruned. A rollback disposition `included` likewise
says that the target was captured, not that a rollback to it will succeed.

### Restore

Restoring data is reserved for the owner; the agent runs it on the owner's
decision. `hub_deploy.py claude-restore --installation FILE --from DIR` takes
the deploy lock without waiting and refuses, like other store writers, an
unfinished window or amendment and an archive consumer hold. It binds the
capture to the configured release: the release root that the managed drop-ins
select, its Claude config and its embedded `release-info`, read from files
without asking any unit (2026-12-14). That release must run the store, and
its revision must equal the capture's `hub_git_sha`.

Restore is cold. The archive owner first restores the Hub tree, the
installation file, the managed drop-ins and the Hub configuration of the same
capture pair. Hub services stay stopped, with no manual or automatic
activation (timer, socket, dependency or login), from then until the restore
has finished and the user manager has reloaded its configuration. This is the
operator's precondition, not a check: a worker still running another release
would execute the restored CLI at once, a pair that release may never have
gated, and a check that ran only when a service manager answers would promise
what it cannot keep in the cold case. Nothing else needs to run: no queue,
Telegram, network or credentials; `release-info` and the post-check are
offline and model-free. Deploy, status, promotion with its pruning, rollback
and capture keep the residency check: every unit of the restart order must
run the configured release.

The store path is absent or an empty private directory; this is the
only command whose installation may name an absent store path. Restoring to a
path other than the captured one is allowed: links are relative.

Before anything is created, Hub checks `DIR` (canonical, owned, not writable by
others, safe ancestors, exactly `capture.json` and `store/`, not overlapping
the store path), the record (at most 16 MiB, exactly the schema 1 fields, this
kind, marker and these rules, a valid boundary and the inventory digest), the
inventory (sorted and unique; only the store's own layout of fixed names,
digests, selection IDs and record files; parents listed; links only
`current -> selections/<id>` and `../../objects/<sha256>/claude`; objects named
by their content digest; the mode policy below) and the tree, which must hold
exactly the inventory with its types, modes, sizes and link texts, read without
following links; an unreadable directory refuses. `DIR` must not be the store
path's parent or one of its ancestors by filesystem identity, which also
catches a bind mount.

Capture and restore share one mode policy, so a capture always restores: no
group or other write and no special bits; the owner can read every entry and
search every directory, and can write the five store directories; objects and
their directories are `0555`. A capture refuses an entry that breaks it. Both
also share the record reader: JSON with a repeated member or excessive nesting
is invalid, and schema and rule versions compare with their exact types.

Hub then builds the store in a new private sibling `.<name>.restore-<random>`:
it opens every source file through its directory chain without following links,
copies it and hashes the copy, so a source that changes after checking cannot
enter; it recreates the links and applies the modes. The store's own rules then
check the copy: the semantic slice check that capture phase 2 also runs (only
the captured selections, objects, receipts and pair records; records matching
the capture; integer selection and admission times; pair records readable as
deploys read them; a current selection not naming itself; a captured target
obeying rollback's static rules and not naming the current selection as its
`previous`; the boundary merge), the current
link resolving to its object, and the configured release's model-free post-check of
the staged `current/claude`. Hub writes the merged `boundary.json`, an empty
`results/` with the run receipt, syncs everything and renames the sibling onto
the store path: the commit point. A failure before it removes only that
sibling and changes nothing else; `DIR` is never modified. After it, a failure
to sync the parent reports `needs_inspection` with `published: true`, never
`refused`; so does a failure to release the lock afterwards. The sibling's
identity is checked before the rename and before cleanup, so a replaced
directory is never published or removed. Other directories with the sibling
prefix, except `DIR`, are named in `abandoned_staging` as possibly left by an
interrupted restore, never removed automatically. Exit 0 `restored`,
2 `needs_inspection`, 3 `refused`.

A test chain shows that the proof limit never widens: after a restore,
rollback reaches the restored target and stops at the boundary; a capture of
that store records `boundary`, and its restore keeps the inherited IDs. A local
promotion after a restore, captured with the restored current selection as
target, keeps an inherited ID that neither captured selection names, and the
restored store allows the rollback to the old current selection and refuses
the next one.

### Start a new rollback history

Owner decision, 2026-12-14: after machine loss it is enough to recover the
exact saved active CLI and retain protection against a failed *next* update.
Restoring an eligible predecessor by default remains useful for other recovery
cases. `claude-restore --as-baseline` opts into the new history. Neither mode
edits the archive or falls back to the other. Capture, its schema and the
ordinary restore result are unchanged. Merely forgetting `previous` but
keeping the old candidate would allow it to be promoted again.

The same cold preconditions, lock, complete inventory, copy, hashes and semantic
checks apply **before** the new history is built. An invalid included target A
still refuses. For the captured active B, require saved positive pair evidence
for this exact release and digest with B's version. A release-wide ban or
unreadable verdict for B refuses. A valid predecessor-specific verdict remains
scoped to that transition; creating a root is not a transition from A. No
publisher lookup, admission, new gate run or post-check can replace the evidence.

In the verified private copy, take the ordinary merged boundary and additionally
retire the captured selection IDs (B and, if included, A) into `unproven`,
sorted and unique. Keep the same capture list; refuse on overflow rather than
forgetting a restriction. Allocate one new `baseline` selection of B with no
`previous`. Remove the retired selections and A's object, admission and pair
records from this copy only. Retain B's original object, admission time and
pair records, and **all** quarantine records unchanged. Verify the final stable
path and run the same offline post-check before the single publication rename.

The result and run receipt report `mode: baseline`, `capture_id`, `hub_git_sha`,
`source_current` (captured ID), `source_rollback` (original disposition),
`current` (new ID), `sha256`, `version`, `rollback: none` and the actual
`boundary`. The next promotion keeps the normal admission clock and checks;
a failed switch returns to B and rechecks it. After a successful promotion and
rollback to B there is still no older target, including after capture and
ordinary restore. The new history applies only to CLI selections, not sessions,
user data, holds or uncertain operations.

### Damaged quarantine record of the active CLI

A quarantine record without a readable verdict (unreadable, or of a shape
that [ADR 0129](0129-provider-cli-stores-and-nightly-promotion.md) does not
define) refuses its release for that CLI and so every deploy of that release,
but does not by itself let pruning delete the build it names. Status lists such records
(`damaged_quarantine`, at most 20 names and a count). There is no repair
command: lifting a refusal is a trust decision of the owner for the exact
release and digest. The agent then sets the record aside, never deletes it, as
the [runbook](../operations/HUB_DEPLOY.md#damaged-quarantine-record) describes,
together with that pair's gate evidence so that the next deploy gates the pair
again. A restored store carries such records unchanged.

Activating the Claude store on an installation stays prohibited until a joint
cold restore with the archive owner has passed.

## Consequences

- A capture blocks store writers for well under a second in the usual case.
  A rollback that meets a capture waits for it; one that meets a deploy
  refuses after 10 s instead of at once.
- `plan` and `deploy` in store mode now refuse while an archive consumer hold,
  an unfinished window or another deploy-lock holder exists, as other store
  writers already did.
- A store whose rollback target was pruned after successive rollbacks still
  captures, with `missing`, and proves only its current selection.
- An outstanding slice keeps up to two Claude objects (about 0.7 GB) on disk
  until the archive owner removes it.
- The no-in-place-modification rule becomes a tested contract: a store change
  that writes, truncates or chmods a published file would alter every
  outstanding slice.
- A restore copies up to two objects (about 0.7 GB) and hashes them while it
  holds the deploy lock; it is a rare, owner-decided action.
- Rollback after a restore stops at the boundary even when an older selection
  would still be on disk elsewhere; only local history after the restore
  widens it.

## Rejected alternatives

- **A separate capture lock:** every writer already holds the deploy lock; a
  second lock adds ordering rules and nothing else.
- **Holding a lock until the snapshots exist:** blocks rollbacks for the length
  of an upload.
- **Copying objects under the lock:** seconds of I/O per object under the
  barrier; hard links are immutable by the publication rule.
- **A copy fallback across filesystems:** reintroduces copying and its hold
  time; the caller picks a directory on the store's filesystem.
- **The archive owner choosing the rollback target:** two implementations of
  rollback eligibility would drift; Hub applies its own rule and records the
  outcome.
- **A store generation counter or echoing the owner's expectation:** neither
  stops a stale capture without an expectation the archive owner keeps itself,
  and a counter adds a mutable record to recover.
- **A causal history chain (variant A):** not required by the owner; it needs
  kept record bytes, separate history and rollback graphs and an external
  commitment.
- **Every deploy action waiting for the lock:** an emergency rollback during a
  deploy would wait for nothing.
- **Only the inherited boundary in the capture record:** the archive owner
  would need its own implementation of the merge to know the restored limit.
- **A missing `boundary.json` meaning an empty boundary:** one deleted file
  would silently lose every inherited restriction at the next capture.
- **Binding the boundary to digests:** would allow a reused ID with another
  digest, and an unproven predecessor's digest may be unknown.
- **Hard-linking the restored files to the archive directory:** a later change
  to the archive copy would change the store; a copy hashed as written cannot.
- **A fixed staging name removed at the next restore:** a directory of that
  name is not proven to be Hub's; a unique sibling is removed only by the call
  that created it.
- **A repair command for damaged quarantine records:** rare, owner-decided and
  needs no new code path; the runbook keeps the evidence.
