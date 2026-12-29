# Immutable release manifest and schema gate

Status: repository tooling implemented; live activation not authorized
Last updated: 2026-10-24

The deployment manifest is private operational evidence. It binds two distinct
clean-tree wheel artifacts—candidate and rollback—to the exact configuration,
consistent state backup, and schema transition. It contains private paths and
therefore must never be committed.

## Artifact contract

Each wheel is inspected without installing or importing it. The gate requires:

- one wheel metadata version matching the embedded package version;
- a complete clean-tree build identity with exact Git SHA and timezone-aware
  build time;
- literal minimum and maximum supported SQLite schema versions;
- an exact SHA-256 digest of the wheel bytes.

The active and rollback wheels must be distinct releases. The active wheel must
support the backed-up schema and its own target schema. The rollback wheel must
also support that target schema, because ordinary runtime rollback retains the
migrated database and all accepted queue/outbox records.

For schema 59 and later, release inspection also binds the artifact-fixed
`EXPLICIT_ARTIFACT_LOSS_DECLARATION` capability. The active artifact must permit
new declarations. When the backup schema is older than the target, the distinct
rollback artifact must refuse them while still being able to read the ledger; a
migration pair that leaves declarations enabled in rollback is rejected before
staging or activation. Without a migration, the rollback artifact is the
previously installed release and keeps its own capability. Equal schemas do not
prove that identity: the deployment workflow binds it
([ADR 0094](../decisions/0094-one-command-hub-deploy.md#amendment-same-schema-rollback-is-the-previous-release)).

## Create and verify

For the service restart order, native Codex/tlive boundary and autonomous
outcome delivery, follow the [Hub restart procedure](HUB_RESTART.ru.md).

### Refresh the recovery checkout before release or deployment

Include this operation in every release/deployment preparation, before cutover.
The recovery checkout is a separate source working tree, not the running
release, a database backup or a published recovery capsule. Record its private
location and exact intended candidate revision in the local release checklist.

1. Confirm that the selected recovery root is the intended Git worktree, that
   no active session or local writer uses it, and that its origin matches the
   reviewed source. Inspect tracked, staged and untracked files, including
   ignored local state. Preserve private data outside version control.
2. Require a clean source tree. If it is dirty, detached unexpectedly, divergent
   or in use, stop the refresh and preserve it for investigation. Never use
   `reset --hard`, `clean`, a forced checkout or an automatic stash to pass this
   gate. Do not switch the working tree of an active recovery session.
3. Fetch the intended source through the approved Git route and resolve the
   exact reviewed candidate commit. On the recovery branch, update only with
   `git merge --ff-only CANDIDATE_SHA`; never substitute an unpinned moving
   branch. If fast-forward is impossible, stop and prepare a separate clean
   recovery worktree rather than replacing existing work.
4. Require clean status and exact `HEAD == CANDIDATE_SHA` after the update.
   Check the checkout's package/schema declarations against the candidate
   artifact and the separately retained compatible rollback artifact. This
   operation must not import new code against live state or migrate a database.
5. Verify the owning [recovery capsule](RECOVERY_CAPSULES.md) separately with
   the exact clean source SHA, package version and target schema. When the
   release changes its guide, topology, schema or recovery commands, publish
   and verify a fresh capsule from the clean owner revision through that
   procedure. Matching old hashes or freshness alone do not establish release
   compatibility.

Keep the before/after revisions, clean-tree check and capsule verification
privately with the release evidence. An outdated or unverified recovery
checkout leaves release preparation incomplete; a successful refresh does not
authorize deployment or establish live acceptance.

### Bind the artifacts

Prepare the two wheels, a mode-`0600` shadow configuration, and a
SQLite-consistent mode-`0600` backup outside the repository. Then create the
manifest without opening live state:

```bash
agents-projects-hub release-manifest create PRIVATE_MANIFEST \
  --active-artifact CANDIDATE_WHEEL \
  --rollback-artifact ROLLBACK_WHEEL \
  --config SHADOW_CONFIG \
  --backup STATE_BACKUP
```

Creation is exclusive: it refuses to overwrite an existing manifest and writes
the new file as mode `0600`. Verify all bound bytes and compatibility again:

```bash
agents-projects-hub release-manifest verify PRIVATE_MANIFEST
```

After a migration on a disposable copy, add `--state DISPOSABLE_STATE` to prove
that its exact `user_version` equals the manifest target and remains readable by
both artifacts. This option is read-only; it does not perform the migration.

## Stop conditions

Stop before activation if either wheel is dirty, identities or digests differ,
the configuration or backup changed, SQLite integrity is not `ok`, the backup
schema is newer than the candidate target, or the rollback artifact cannot read
the target schema. Do not compensate by restoring the pre-migration backup for
an ordinary runtime rollback, weakening the manifest, or rebuilding an older
release from a mutable checkout.

Manifest verification proves artifact identity and schema compatibility only.
It does not prove queue drain, service convergence, Telegram behavior, or a
live rollout.

The [installed backup input](INSTALLED_BACKUP.md) extends these entries with
passive installed-file/process readback and exclusive SQLite snapshots. It does
not turn a preactivation manifest into proof of successful installation.

## Reproducible runtime dependencies

`requirements-release.lock` is the hash-locked runtime plus `e2e` dependency
set exported from `uv.lock`. `scripts/validate.py` regenerates it offline and
fails when the checked-in export is stale. Create a release environment from
the lock at the exact candidate Git revision, then install the manifest-bound
wheel without resolving dependencies again:

```bash
uv venv RELEASE/venv --python 3.12
uv pip sync --python RELEASE/venv/bin/python --require-hashes requirements-release.lock
uv pip install --python RELEASE/venv/bin/python --no-deps CANDIDATE_WHEEL
```

Do not install the wheel with an extra specifier during deployment: that asks
the package index to resolve a new environment and can silently select newer
dependencies than the tested candidate.

## Automated offline rollout and rollback

Run the candidate and rollback wheels through the synthetic gate:

```bash
agents-projects-hub release-dry-run \
  --active-artifact CANDIDATE_WHEEL \
  --rollback-artifact ROLLBACK_WHEEL
```

The command accepts no config or state path. It generates a production-shaped
schema-20 database with queued, prepared-outbox, and indeterminate jobs under a
new temporary root, creates a consistent backup and manifest, unpacks both
wheels into digest-addressed release directories, and atomically switches a
temporary `active` symlink to the candidate. Candidate code migrates the copy to
its declared target schema. The manifest is verified against that migrated copy,
the pointer is switched back, and rollback-artifact code opens the retained target
schema. Exact durable work rows must match before, after rollout, and after rollback.

The report states `temporary_state_only: true`, `service_actions: false`, and
`network_actions: false`. The temporary root is removed on exit. Passing this
gate is synthetic fault/release evidence, not permission or evidence for a live
rollout.

## Schema 69 rollback qualification

Use the restricted 0.11.85 reader only for runtime rollback after migration.
Qualify it alongside 0.11.86 on a populated copy before the attended change.
Keep the old runtime available while the database still reports schema 66.
Schemas 67 and 68 are intermediate steps of one transaction. Exercise a
failure at each step and require the original schema and rows on failure.

Check both runtimes against the same migrated file. Keep receipted warning
choices bound to their original messages. On return, allow only the older
copy action on a fresh primary warning and leave reminders without new grants.
Settle all previously submitted Claude inputs, including the last uncertain
receipt. Admit at most one new correction per launch. Never replay a job.
Check the artifact ledger with both cleanup and loss declarations off.

Drain work before switching. Preserve callback history, held requests and
all personal panel operations. Check that group batches exclude private
cards before the limit. Expect project-wide holds on uncertain jobs during
rollback. An approved continuation can be held again by a different unresolved
job. Decision cards can show an older view until the install sender returns.
Check the queue with `/status` and inspect the recovery audit before acting.
Confirm that outstanding decisions have an available recovery path before
returning. A missing button is never permission to repeat a request.

## Schema 66 rollback qualification

Use 0.11.75 only for rollback after migration. Its 0.11.74 reader includes the
exact widened incoming file check. It keeps stored documents out of prompts
and cleanup and reports them as unavailable. Existing consumed rows stay
consumed. A job may finish with a notice. Returning to the install build must
not replay it. Check the retained rows and spool, topic and queue bindings,
database integrity and foreign keys before and after return. Keep one slot,
the original timeout and a compatible launcher throughout the rehearsal.

## Schema 65 rollback qualification

The first install pair was 0.11.73 with the separately reviewed 0.11.72
rollback based on 0.11.71. For a later candidate such as 0.11.74, verify
the latest stable tag on main and qualify its exact published wheel with
the rollback again. A generated rollback cannot preserve the new queue
obligations.
Keep both on topic routing. Require attended migration, a verified archive
reader and a populated-copy rehearsal before activation.

Check a saved result, a queued successor, a document, an unclaimed offer,
a claimed notice with and without a receipt, and a settled local decision
across both wheels and repeated restarts. Preserve attempts, spool, receipts,
private recipients and claims. The rollback blocks new inputs from joining
batches with private recipients. It permits the same explicit local
settlement with the unfinished-tail guard. It cannot send private offers or
copies, resume from an open event, declare new artifact loss or delete files.
New requests on rollback have no private recipient. On return, an unclaimed
offer may still be sent until expiry. A claimed offer is never reissued.
Check for a missed reopen before resuming the original delivery.

## Schema 64 rollback qualification

The recovery journal refers to saved delivery parts. Use a separately
reviewed rollback from the last schema 63 release. Preserve the late-receipt
guard and completed recovery decisions alongside the exact new schema. Keep
recovery sends, loss declarations and receipt-bound file deletion disabled.
Before activation, open both an incomplete and a completed recovery with the
rollback wheel, apply a late receipt, restart, and check for duplicate sends,
lost evidence or a renewed queue hold. Retain the spool and qualify the archive
reader on the target schema. Never restore a pre-migration database over new work.

During rollback, recovery buttons explain that recovery is unavailable.
Replying to the warning with `/delivery` still offers queue management.
Before returning to the install target, check uncompleted owner-authorized
sends. They may resume once the original sender is active. Exercise a lost
warning receipt followed by a confirmed fallback on the rollback version,
and an unfenced late receipt after session replacement.

## Prepare a migration rollback

For one additive schema step, use `scripts/rollback_artifact.py` from a trusted
tooling checkout. Run it in the source repository with full Git history and
release tags. The pinned predecessor must be the verified source commit of the
previous sealed install release. Use a separate branch for rollback; never
merge the rollback switches into the install target. See [ADR 0128](../decisions/0128-generated-migration-rollback.md).

1. Review the new migration and its writers. Supply a JSON file like this one
   with real source digests, an unused version between the two install versions,
   and a specific justification for **every** new table. The example values are
   fictional. Do not classify document-bearing state as a setting. If new
   inventory logic (even a separate reader change), cleanup, data changes or Python migrations are
   needed, stop and prepare a separately reviewed rollback instead.

```json
{
  "base": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "rollback_version": "1.2.3",
  "date": "2026-12-12",
  "migration_sha256": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
  "no_document_references": {"example_settings": "Only a numeric preference and its timestamp."},
  "capabilities": {
    "EXPLICIT_ARTIFACT_LOSS_DECLARATION": false,
    "RECEIPT_BOUND_ARTIFACT_CLEANUP": false
  }
}
```

2. Generate from a full candidate commit SHA. The digest covers the raw new
   `schema_*.py` blob. The patch includes the review record, identity changes,
   migration module and registration, inventory bound, switches and tests. On a
   clean, untagged branch tip with the **same tree** as the base release (normally
   its merge commit), apply the patch with `git apply --index`. Run the normal
   gates, commit and check the exact resulting SHA. The tool ignores working-tree
   edits. Keep the generator path pinned to the tooling checkout throughout.

```bash
python -I "$TOOL" generate --review "$REVIEW" --candidate "$CANDIDATE" > "$PATCH"
git apply --index "$PATCH"
# After the normal reviewed commit:
python -I "$TOOL" check --review "$REVIEW" --candidate "$CANDIDATE" --rollback "$ROLLBACK"
```

3. Use the [release sequence](RELEASE_METADATA.md#release-sequence) for each
   exact revision: independent review, full pre-push validation, hosted checks,
   immutable tag push, automated publication and sealing. Publish rollback first.
   If either run is missing, failed or uncertain, inspect it; do not move tags or
   retry blindly. Recheck against the final install SHA if it changed.
4. With the trusted GitHub repository name and both final SHAs, assemble one
   new private directory. This step downloads the exact successful workflows'
   catalogs and releases and **executes both trusted wheels** on synthetic state.

```bash
python -I "$TOOL" package --repo "$REPO" --review "$REVIEW" \
  --candidate "$CANDIDATE" --rollback "$ROLLBACK" --output "$PAIR"
```

`pair.json` names both sealed asset directories, tags, revisions, workflow
attempts, catalog and wheel digests, and hashes of the migration and the
committed classification record. An interrupted directory without the
receipt is unusable; start with a new destination. No live state is read. Use
the two recorded tags for [attended planning](HUB_DEPLOY.md); compare plan
identities and digests with the receipt. The planner independently verifies its
inputs. The package is not an activation ticket, a populated-state rehearsal,
a backup or evidence that any service changed.
