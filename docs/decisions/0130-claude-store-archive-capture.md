# ADR 0130: Archive capture of the Claude CLI store

Status: accepted direction, 2026-12-13 (owner decision on restore proof,
agreement with the archive owner, GPT Astra consultation). The capture barrier
and the capture command are implemented in source; restore activation and the
rollback boundary are specified here and not yet implemented. Nothing is
released or installed.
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
not initialized or has no current selection, when the active release does not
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

- `store.json`, a new `current` link and the five fixed directories;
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
(`included`) unless one of rollback's static refusals applies: same CLI as
current (`same_cli`) or quarantined for the active release after the current
CLI (`quarantined`). A rollback may still run its gate and refuse an included
target. Without `previous` the disposition is `none`. After successive
rollbacks retention can remove the selection that `previous` names; rollback
then refuses, and the capture records `missing` and proves the current
selection only. A target that exists but is invalid, a missing admission
receipt or an unsafe record refuses the capture instead of producing a smaller
one; so does any lookup error other than a missing entry, the unfinished-switch
check included.

The frozen capture holds a random capture ID, the time, the store path and
marker, the active Hub revision, the policy versions (store schema 1,
quarantine scope rule 2 of ADR 0129), the current selection, the rollback
target with its disposition, the rollback boundary and every path with its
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
`hold_ms`, `inventory` and `inventory_sha256`. The inventory lists every path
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
  selection has no `previous`;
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

### Restore and the rollback boundary (next step)

Restoring data is reserved for the owner; the agent runs it on the owner's
decision. `claude-restore --from DIR` will take the deploy lock, require an
absent or empty store path, verify the slice against the contract above,
build the store beside its final path, write `boundary.json` and move it into
place, so that no unverified store is ever usable.

The boundary records the capture ID and the unproven predecessors: each
restored selection's `previous` that was not restored. A rollback refuses a
target listed there, whichever selection names it; this survives rollback,
which writes a new selection copying the target's `previous`. Local promotions
after the restore stay eligible, and a rollback to the restored current
selection is allowed. A new selection never takes a listed ID. Every later
capture includes the boundary, and a later restore keeps the inherited
predecessors and adds its own, so a proof limit never widens. Status reports
the boundary and distinguishes it from a lost selection. Before restore is
implemented, this contract fixes the exact boundary format in the capture
record and in `boundary.json` and how a later capture carries an inherited
boundary, and a test shows that restore, rollback, capture and restore again
never widen the allowed rollback targets. A rollback disposition `included`
says that the target was captured, not that a rollback to it will succeed.

Activating the Claude store on an installation stays prohibited until restore
activation is implemented and a joint cold restore with the archive owner has
passed.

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
