# Reciprocal recovery capsules

Hub and Hermes are independent recovery channels. Each project owns a small,
credential-free runbook and publishes it from a clean Git revision into:

```text
~/.local/share/recovery-capsules/PROJECT/versions/GIT_SHA
~/.local/share/recovery-capsules/PROJECT/current
```

The receipt binds the owner revision, clean-tree flag, UTC publication time,
and SHA-256 hashes. `current` is replaced atomically. A peer reads but never
edits or republishes the owner's capsule. This shared storage creates no
runtime dependency: the last verified guide is readable while either service,
source checkout, or virtual environment is unavailable.

Before Hub-side recovery of Hermes, verify and read the Hermes-owned guide:

```bash
scripts/verify-recovery-capsule.py hermes
less ~/.local/share/recovery-capsules/hermes/current/RUNBOOK.md
```

Stop on a missing, stale, dirty, tampered, or escaping generation. The capsule
is procedure only—not an approval, executable recovery artifact, secret store,
state backup, or evidence of live acceptance.

The generic command proves only the published capsule's own hashes and
freshness. Before using it as evidence for a particular release or schema,
bind all three expected identities; partial identity checks fail closed:

```bash
scripts/verify-recovery-capsule.py agents-projects-hub \
  --expected-source-git-sha EXACT_CLEAN_GIT_SHA \
  --expected-package-version X.Y.Z \
  --expected-state-schema N
```

That still proves neither an installed runtime nor live acceptance.

The owner must republish within 30 days and whenever service topology,
release/schema, restore commands, or safety boundaries change. Installer
publication plus peer-side daily auditing provides the normal exchange loop;
Git review remains the maintenance and provenance boundary.

## Publish the Hub guide before every release

The Hub release owner publishes the guide twice, once for the release and
once for each installation that adopts it. A tag can exist while a machine
still runs an older release. Its recovery instructions must keep working.

1. **Before creating or pushing the tag**, review the runbook and manifest
   in `recovery/agents-projects-hub/`. Check service topology, recovery steps,
   rollback limits, package version and schema against the reviewed commit.
   Use that clean checkout even for a patch with unchanged instructions.
   Set `GUIDE_ROOT` to a fresh private directory outside the checkout and
   the installed capsule store. Take the three expected values from the
   reviewed commit, package metadata and target schema independently of the
   capsule. Run with error checking enabled.

   ```bash
   set -eu
   python scripts/publish-recovery-capsule.py --destination "${GUIDE_ROOT:?}"
   python scripts/verify-recovery-capsule.py agents-projects-hub --root "$GUIDE_ROOT" \
     --expected-source-git-sha "$CANDIDATE_SHA" \
     --expected-package-version "$PACKAGE_VERSION" \
     --expected-state-schema "$TARGET_SCHEMA"
   ```

   Keep the guide, manifest, receipt and verification result with the release
   evidence. Stop on missing files, a dirty checkout, a mismatch or a failed
   check. Repeat for any changed commit. Leave the installed `current` alone.
2. **Before GitHub Release creation**, the Release workflow repeats publication
   and verification for the tag commit in isolation and uploads the verified
   generation as a workflow artifact. Any failure blocks the release. An
   artifact on a runner cannot update a machine's installed guide.
3. **After verified activation or rollback**, read the running revision,
   version and schema. Verify the shared `current` against all three using the
   command above without `--root`. If it still points to the previous release,
   preserve that generation, publish from the clean checkout of the observed
   release with `python scripts/publish-recovery-capsule.py` and verify again.
   When an installer already published it, verify the existing generation.
   Record the result before closing the operation. If the pointer is unexpected,
   the generation is damaged or verification fails, leave closeout open and
   investigate. Never replay the deployment to repair a guide.

## Trusted reciprocal repair

[ADR 0072](../decisions/0072-trusted-personal-installation.md) keeps Hermes as an
independent native product and project participant. The peer may perform assigned
administrative repair within granted scope, preserving queue/outbox/uncertainty
and coordinating native/admin writers on the same root. Hub lease protection is
not host-wide enforcement over arbitrary native Hermes. A capsule grants no
human approval or uncertain-work replay.

The checked-in monitor unit's model-free `--notify --repair` is retained as an
installation-authorized deterministic mechanism. Record its actual timer state,
expected Gateway restart/cooldown and interventions in reciprocal drills; any
policy change needs appropriate authorization. Monitor repair does not change
versions, links or source/environment pins or perform rollback. Reciprocal repair
is not authorization for such a switch; pin/version coordination uses the separately
authorized owning release procedure (planned updater REQ-OPS-015; Hub releases
REQ-OPS-010/011). A Gateway restart applies its current environment, including a
changed/missing source pin during rollback. An unavailable Hub import/DB must
be tested for bounded project-integration failure while the native/private channel
remains usable; loader behavior needs separate evidence, not an independence claim
from unit topology alone. The installer is bootstrap-only, not a repair tool.

## Schema consumers and optional model proxies

The Hermes Hub plugin and turn-export hook are database consumers, even though
Hermes inference and its private channel are independent. For every schema
rollout or rollback, include the idle gateway in the consumer inventory. Point
`HERMES_PROJECT_HUB_SOURCE` at the same clean immutable release as Hub, restart
the affected gateway and require `hermes:hub_plugin_compatibility` to pass.
Doctor reads bounded build/schema metadata without importing foreign code or
printing process environment. This optional-channel warning does not stop Hub,
but a deployment must not be accepted while it is mismatched.

Never repair a deployed Hub by rerunning the bootstrap installer: it refuses an
existing unit before mutation. Do not restore the retired multi-auth ordering
drop-ins or a Hermes PATH shim from old capsules.
Check the current owner guide, not only the validity of an old capsule's hashes.

An optional CLIProxyAPI route belongs to Codex's local provider configuration;
it must not become a mandatory Hub/Hermes service dependency. Keep a separately
verified direct Codex launcher and Hermes's native providers and credentials.
Proxy recovery must preserve immutable thread identity, writer leases and
uncertain work. Management, client and upstream credentials are distinct;
never copy or print them. Monitoring remains passive, without live model probes.

When Antigravity also uses CPA, its deployment may keep independent permanent
CPA/direct stores. Both Hub turns and native local resume must select the same
CPA executable/store and pin model/effort. Recovery must preserve that directory
isolation and atomic settings rename, never restore a single-file bind, mirror
histories, replace fresh OAuth from snapshots or overwrite live SQLite/WAL.
Direct rescue is an independent history after the initial consistent migration.
Document exact local paths and staging-restore evidence outside the repository.
