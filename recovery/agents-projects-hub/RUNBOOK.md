# Agents Projects Hub recovery capsule

Maintained for Hub `0.11.87`, state schema `69`. This capsule is a bounded local
recovery guide, not authority to weaken policy, retry ambiguous work, expose
private state, or perform a rollout.

## Safety boundary

- Diagnose read-only first. Do not restart all components as a bundle.
- Never edit SQLite queue/outbox tables or reset `executing`/`indeterminate`
  work to `queued`.
- Never copy a live SQLite file; use the Hub backup command/API.
- Do not delete sockets, locks, artifact spool files, releases, or rollback
  artifacts during first response.
- Hermes is an independent recovery channel, not an approval authority.
- Exact in-flight turns cannot be reconstructed after process or machine loss.

## Discover the live deployment

Do not assume a legacy shared `venv` exists. The current topology runs an
immutable release selected by each systemd unit. Resolve it from the unit:

```bash
systemctl --user show agents-projects-hub.service \
  -p ActiveState -p SubState -p ExecStart -p FragmentPath
systemctl --user cat agents-projects-hub.service
systemctl --user list-units 'agents-projects-hub*' --all
```

Take the absolute `agents-projects-hub` executable from `ExecStart` and use
that same executable for `release-info`, `status`, and `doctor`. Take the
configuration argument from the same argv; do not guess a path.

```text
ACTIVE_BIN release-info
ACTIVE_BIN status HUB_CONFIG
ACTIVE_BIN doctor HUB_CONFIG
```

Acceptance requires `release-info.ok=true`, `clean_tree=true`, an exact Git
SHA, schema `69/69`, and `deployment_revision.status=converged`. A live process
or package version alone is not deployment identity.

## Classify before repair

- Controller down: new ingress stops; committed queue work and other recovery
  channels remain.
- One worker down: only that provider stops taking work.
- Sender down: completed results remain durable; never repeat provider work to
  compensate for Telegram delivery.
- Monitor down: routing may still work, but automated health alerts stop.
- Project provisioner down while enabled: project/group creation stops; ordinary
  routing continues and ambiguous Telegram work must not be retried blindly.
- Mixed/unknown revision: stop promotion and use immutable manifest/rollback
  gates; do not reinstall from a dirty checkout.
- Schema/integrity failure: stop database users and preserve evidence before a
  reviewed restore. After a separately authorized schema-69 migration,
  ordinary runtime rollback retains that state schema; do not open
  schema 69 with an older executable. A rollback must keep the recovery fence
  when late receipts arrive. Preserve all original spool files and recovery evidence.
- Keep unavailable-topic results, private notice claims and waiting work intact.
  Verify the queue barrier and completed local decisions before resuming a rejected send.
- Keep the v0.11.85 return runtime available after migration. It leaves
  personal cards and decision edits pending. Verify the queue and decisions
  in Hub state before switching back. Preserve prior receipts and pin requests.
- Schema 69 records edits for delivered interruption and held-request cards.
  Keep the original receipts and decisions. Retry only the edit on its original
  message. An unavailable card never authorizes a second job or a fresh send.
- Schema 68 preserves multiple Claude corrections per invocation. A rollback
  reader must settle all submitted inputs from the saved parent result. Keep
  each uncertain submission blocked and never resend it automatically.
- Schema 67 retains per-message recovery choices. Preserve the exact owner decision,
  late receipts and copy fence. Do not reactivate a declined or attempted copy.
- Schema 66 admits verified incoming documents. A rollback reader must preserve
  their pending and consumed records and refuse unsupported formats visibly.
  Preserve the private spool. Confirm that no old worker or local CLI still
  owns the session before resuming it. Never replay an uncertain turn.
- An explicit artifact-loss record is degraded owner evidence, not a delivery
  receipt or an update-ready backup. Preserve it, but do not use it to satisfy
  a recovery-required activation gate; a reappeared artifact is required again.
- Retained Codex origins: never delete origin records or change a provider
  thread ID to bypass a resume failure. Inline/embedded execution is unsupported
  while any origin remains, including archived bindings. Schema compatibility
  alone does not prove a rollback artifact preserves this policy.

Inspect the failed unit and bounded journal, then restart only that unit:

```text
systemctl --user restart agents-projects-hub.service
systemctl --user restart agents-projects-hub-worker@AGENT.service
systemctl --user restart agents-projects-hub-sender.service
systemctl --user restart agents-projects-hub-project-provisioner.service
systemctl --user start agents-projects-hub-monitor.service
```

After repair, rerun `release-info`, `status`, and `doctor`. Do not call the
deployment recovered until all required components report one identical clean
revision and the required checks pass. Live Telegram/provider acceptance is a
separate evidence level.

An owner installation request can outlive its Controller connection. Inspect
the independent installer, its request and plan fences, the window and the
observer before any intervention. Never submit a replacement for an uncertain
request. Keep the listener stopped during recovery. A return across the first
supporting release drops the local route amendment. Verify the restored
configuration, manifest and archive consumer before another window.

## Immutable rollback and deeper recovery

Hermes's Hub plugin and turn-export hook also consume this state. Include the
idle gateway in every schema rollout/rollback. `HERMES_PROJECT_HUB_SOURCE`
must select the same clean immutable release as Hub, never a mutable checkout.
After changing it and restarting the affected gateway, require doctor's
`hermes:hub_plugin_compatibility` check. A mismatch blocks deployment acceptance,
but Hermes's independent private channel and native providers remain rescue
routes. Do not overwrite its model/auth/fallback configuration.

Do not rerun the bootstrap installer over a deployment or restore legacy
multi-auth PATH/ordering from an older guide. The installer refuses an existing
Hub unit before mutation. Republish both owners' capsules independently after
topology changes; peers must not rewrite each other's published generations.

When an explicit Codex route uses CLIProxyAPI, preserve the local provider
definition, exact-session routing and a verified direct Codex rescue launcher.
CPA failure is not permission to rewrite origins, start replacement sessions or
route Hermes/other runtimes through CPA. Consult the local proxy runbook for
its passive doctor, pinned release and distinct management/client credentials.
Never restart the shared Codex app-server under an active local writer.

For deployments with separate Antigravity CPA and direct profiles, the configured
executable must identify the CPA profile consistently for worker turns and `/local`.
Preserve conversation ID, root, model, effort and one writer. Whole-directory
profile mounts allow atomic settings saves; never restore a single-file settings
mount or toggle a shared provider beneath running clients. Native direct history
and CPA history diverge after migration. Do not synchronize stores or promise
automatic continuation across them. Consult the deployment's AGY profile recovery
guide for canonical paths, validated snapshots and manual versioned updates.
Antigravity `/return` still invokes a bounded model summary. It is not model-free.

For a worker inventory interruption, preserve the polling hold and the
reservation. Inspect both failure stages and any archive intent. Only a
qualified worker recovery supervisor can finish a pre-handoff return.
Confirm the original archive and open pollers before preparing a newer
attended release. See the worker procedure in `docs/operations/HUB_DEPLOY.md`.

Use the full repository runbooks when the checkout is available:

- `docs/operations/QUEUE_RECOVERY.md`
- `docs/operations/IMMUTABLE_RELEASES.md`
- `docs/operations/LIVE_CANARY.md`
- `docs/operations/WSL_OFF_MACHINE_RECOVERY.md`

An immutable rollback requires the private deployment manifest, distinct
active/rollback wheels, their digests, configuration digest, consistent state
backup, and schema compatibility. Never synthesize these facts from filenames.

Use the `topic-reader` deployer for an attended switch to independent topics
on schema 63. Return to `project-reader` only through the original eligible
window, not a reverse deploy. An unfinished paired closeout blocks that return;
with divergent topic selections, so does an unanswered handoff text choice.
Keep the compatible reader running and let the original action finish. Never
clear waits, rewrite selections or restore a database to force a return.
If the reader cannot be verified, stop and inspect.

If the checkout is unavailable, preserve current services/state and restore
the repository from its remote or encrypted recovery set. Do not use this
capsule as a substitute for missing artifacts or private configuration.
