# 0128: Generate a distinct rollback release for an attended migration

Accepted, 2026-12-12. [REQ-OPS-010](../product/PERSISTENCE_AND_RECOVERY.md),
[release procedure](../operations/IMMUTABLE_RELEASES.md#prepare-a-migration-rollback).

## Decision

Keep the equal-target-schema rule. Generate the rollback patch from the exact
previous install release, not by subtracting features from the new candidate.
The rollback still has its own version, review, clean commit, immutable tag,
canonical validation, publishing run and sealed assets. The generator does not
publish, change a checkout, run a migration on disk or control an installation.
Use the existing pre-push and tag workflows rather than a second publisher.

Admit one new literal SQL module and its exact import and tuple entry. Accept
only new tables and simple immutable-row triggers on them. A reviewed record
binds the base, migration digest, explicit off switches and a reason why each
new table holds no external documents. Refuse candidate inventory edits except
the schema bound and its immediately preceding comment lines. Pin the loss
schema, ledger, receipt and capability helpers byte for byte between the base
and candidate and check both wheels against their own sources. Enumerate
actual SQLite tables on an
empty in-memory database; never derive their meaning from SQL. A generated test
also checks the delta against the populated schema structure and reopens it.
Reviewers must still check the application's write obligations, including
references stored indirectly, and test candidate-populated rows separately.
Any new artifact semantics, extra runtime edit, unsupported DDL or incomplete
classification needs a separately reviewed hand-written release instead.

Compare the complete rollback Git tree (names, modes and blob identities) with
regenerated output, not a list of permitted paths. A new version cannot import
the feature, change dependencies, enable new declarations of lost documents or
remove spool files. Existing evidence remains readable. The install target must
permit declarations. Reject drift before assembling the two published releases;
the final receipt follows both downloads and a synthetic retained-state rollback.
No receipt means no package. An interruption never moves a tag or retries a
publication. Reconcile the existing tag and run before continuing.

## Alternatives and limits

A compatibility window is deferred. The previous runtime is a writer: even
additive SQL can introduce obligations it ignores. A schema marker cannot
change its baked-in cleanup and loss-declaration behavior. Revisit only with
measured migration cost, an explicit bilateral compatibility contract and a
working rollback role. The release agent owns that reassessment.

This is preparation, not migration authority. [Manual deploy](../operations/HUB_DEPLOY.md)
still verifies the installed predecessor, backup, both releases, independent
observation and archive-consumer hand-off. An uncertain hand-off holds later
writers. Recover against the quiesced live schema; restoring a backup remains
an owner decision. Neither the nightly selector nor its admission contract changes.
