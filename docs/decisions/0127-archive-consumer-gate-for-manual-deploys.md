# ADR 0127: Gate the external archive consumer around a manual deploy

Status: accepted, 2026-12-11 (owner decision 2026-12-11: integrate the archive
consumer into the manual path first; never into unattended migrations).
Source implementation is separate from installed acceptance.
Amended by: [ADR 0130](0130-claude-store-archive-capture.md) (a hold does not stop
an archive capture).

## Context

An installation's archive owner may pin Hub inputs by hash and refuse a backup
after any difference ([external backup consumers](../operations/UPKEEP.md#external-backup-consumers)).
A schema migration moves the consumer's pin at a precise moment: before the
window the consumer must support the pair, and after an independently observed,
accepted window it must adopt the new release. Until now the agent ran the
consumer's read-only check by hand. A forgotten or mis-ordered step is found
only when the next scheduled backup is refused. A migration costs two releases
(the target and its rollback artifact), so a bad hand-off is expensive.

The consumer's command line was agreed with its owner: `migration-support FROM TO`
answers for its *current* pin, `adopt` takes the observed release once, and
`check` reads. All three print one JSON object and an exit code that must agree.

## Decision

`scripts/hub_archive_gate.py` is a separate, model-free tool beside
`hub_deploy.py`, which stays a hotspot and gains only the hold check below.
Its four verbs read the installation file and a private consumer description
(`schema_version`, and `migration_support`, `adopt`, `check` as absolute argv
arrays; owner-only mode, outside Git, opened without blocking or following a
final link, in a directory the owner alone can write; a replaced ancestor
directory is outside the tool's reach). The
description is separate from the installation file because `rollback --window`
and `reconfigure` refuse an installation file that differs from the window's
recorded copy. The consumer is never named in this repository.

- `preflight --plan DIR` is **advisory**. A same-schema plan needs nothing.
  Otherwise it admits only exit 0 with `format` 1, exact integer source and
  target and `supported` true. It speaks for the consumer's pin at that moment.
- `adopt` takes the independently observed release, manifest path and digest.
  Under the deploy lock it checks that Hub's own record of the newest
  accepted window agrees, writes a durable **hold** (`attempted`) and an
  exclusive **dispatch record** keyed by observation and consumer, releases the
  lock, and only then starts the consumer **once**. The dispatch record
  outlives the hold, so repeating the command after a confirmed adoption, or
  after a crash that lost the receipt, is refused; only an exec failure, which
  proves the command did not run, removes both. The child inherits the gate
  lock, so a dead gate cannot release it while the consumer still runs. Adopted or current is
  followed by one `check`; confirmation, under the deploy lock again, requires
  a still-matching identity and clears the hold. Refusal, an unknown outcome
  (exit 2, signal, timeout, oversized or corrupt body, exit and body that
  disagree) or a check that does not confirm leaves the hold with its state.
- `verify` runs `check` only. It is the sole way to resolve a hold and never
  repairs, retries `adopt` or rolls back. It confirms only exit 0, `format` 1,
  `state` ready, `inputs` match, `nightly_pending` false and the observed
  revision, manifest path and digest. Without a hold it only reports. A hold
  records the consumer (digest of its three argv arrays); `verify` with
  another description is refused, so one archive's check cannot clear
  another's hold.
- `supersede --owner-authorized --note` removes an obsolete hold with an
  audited receipt. Nothing ages a hold out.

While a hold exists, `deploy`, `apply`, `reconfigure`, the Claude store
commands and the nightly selection refuse through `_unfinished`, which runs
under the deploy lock. `rollback --window` and recovery are never blocked.

The tool starts the consumer with no shell, no stdin, discarded stderr, a fixed
minimal environment, a new process group killed after the call, per-verb time
limits and an output cap enforced while reading. Bodies must be one strict JSON
object: valid UTF-8, no duplicate keys, no trailing data, no `NaN`, and a
boolean never counts as an integer. Receipts are private, carry the bounded
consumer reason, and are not printed: public reports carry stable reason codes.

## Consequences

- Independence is the observer's: the gate cross-checks the caller's values
  against Hub's window record, which catches transcription and wrong-window
  errors but does not make the caller independent.
- A rollback after adoption or a later amendment that creates a new manifest
  changes the identity; the hold or a failed `verify` reports it and a new
  observation is needed.
- The hold is a pause with an owner-run exit, not a self-healing state. That is
  the intent: an unknown archive pin is worth stopping for.
- Exclusion with the consumer's own scheduler is the consumer owner's. An
  exempt writer that overlaps `adopt` is detected by the final identity check,
  not prevented.

## Alternatives rejected

- **Calls inside the window.** Adoption must follow independent observation and
  the lock release, which the window cannot provide, and it would grow the
  hotspot.
- **An installation-file key.** It would make recorded-copy comparisons refuse.
- **Runbook-only hold.** Bypassable; the lock-protected check is a few lines.
- **Nightly selection of real migrations.** The owner decided never.
- **Retrying `adopt` on an unknown exit.** A lost reply after success would
  adopt twice; `check` plus the consumer's receipt decide instead.

GPT Astra advised on the design on 2026-12-11 (a consultation, not review); its
two blockers, a durable hold before dispatch under the deploy lock and no
second dispatch, are implemented. The owner decides.
