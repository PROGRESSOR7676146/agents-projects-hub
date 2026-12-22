# Operations map

Status: active  
Last updated: 2026-08-30

Operational truth is split by purpose:

- Repository setup, commands, service topology, and configuration examples:
  [`README.md`](../../README.md).
- Owner-local repair of missing registry entries: [registry recovery](REGISTRY_RECOVERY.md).
- Independent Hermes/tlive health and recovery:
  [`RECOVERY_PLANE.ru.md`](../RECOVERY_PLANE.ru.md).
- Self-contained Hub recovery knowledge published for an independent Hermes
  channel: [`../../recovery/agents-projects-hub/RUNBOOK.md`](../../recovery/agents-projects-hub/RUNBOOK.md).
  Validate an installed copy with `scripts/verify-recovery-capsule.py` before
  using it; the owner project alone publishes new generations.
- Reciprocal ownership, freshness, and Hermes recovery:
  [`RECOVERY_CAPSULES.md`](RECOVERY_CAPSULES.md).
- Off-machine WSL backup and isolated cold-restore drill plan:
  [`WSL_OFF_MACHINE_RECOVERY.md`](WSL_OFF_MACHINE_RECOVERY.md).
- Pausing Hub for a WSL restart (drain, resume, verify):
  [`WSL_RESTART.md`](WSL_RESTART.md).
- Threat response and fail-closed behavior:
  [`SECURITY.ru.md`](../SECURITY.ru.md) and [`SECURITY.md`](../../SECURITY.md).
- Planned post-baseline sequence: [`ROADMAP.ru.md`](../ROADMAP.ru.md).
- Engineering debt and exact evidence rules:
  [`ENGINEERING_BASELINE.md`](ENGINEERING_BASELINE.md).
- Incremental maintenance refactoring sequence and package boundaries:
  [`REFACTORING_PLAN.md`](REFACTORING_PLAN.md).
- Complete validation gate: `python scripts/validate.py`.
- Routine upkeep that agents do without asking, and what stays with the
  owner: [`UPKEEP.md`](UPKEEP.md), [ADR 0087](../decisions/0087-autonomous-project-upkeep.md).
- Saved Codex session connection and deployment-local acceptance:
  [`SESSION_CONNECT.md`](SESSION_CONNECT.md).
- [Private provider workspaces](PERSONAL_CHATS.md) — prepare, verify, activate and roll back one bot.
- Project/group onboarding, private setup and live acceptance:
  [`PROJECT_GROUP_ONBOARDING_PLAN.md`](PROJECT_GROUP_ONBOARDING_PLAN.md).
- Artifact provenance: `agents-projects-hub release-info` succeeds only for a
  wheel with complete clean-tree release identity; run it before promotion.
- Release/version/tag truth and promotion order:
  [`RELEASE_METADATA.md`](RELEASE_METADATA.md). The canonical gate fails
  contradictions and reports missing tags as visible debt without creating or
  rewriting them.
- Immutable artifact manifest and schema-compatibility gate:
  [`IMMUTABLE_RELEASES.md`](IMMUTABLE_RELEASES.md).
- Pre-feature Claude schema55 consumer release and retained-work rollback drill:
  [`CLAUDE_CORRECTIONS_ROLLBACK.md`](CLAUDE_CORRECTIONS_ROLLBACK.md).
- Deployment diagnostics that never create or migrate state:
  `agents-projects-hub doctor HUB_CONFIG` reads it only, and
  `agents-projects-hub monitor HUB_CONFIG` records only its own health, alert
  and repair bookkeeping.
  Doctor's required `claude_session_modes` check compares resumable Claude
  conversations with the proposed access profile and session storage. It
  reports aggregate compatibility without exposing native identities or
  rewriting sessions; check it before a profile/storage rollout as described in
  the [Claude preparation procedure](CLAUDE_FILE_PERMISSIONS.md#prepare-an-isolated-candidate).
- Cache-only status and component health: `agents-projects-hub status HUB_CONFIG` reports
  the expected Controller and monitor, the standalone sender when configured,
  and every configured external provider worker as `healthy`, `degraded`,
  `stale`, or `unknown`. Their bounded release fields produce one deterministic
  deployment status: `converged`, `mixed`, or `unknown`. Only `converged` names
  one clean package version, exact Git SHA, and build time. This projection opens
  SQLite read-only, never creates or migrates it, and never invokes a provider,
  model, or optional account helper.
  Monitoring uses the same projection and sends one transition alert for a
  mixed/unknown episode to the configured Hub Operations topic, re-arming only
  after convergence.
- Telegram transport diagnosis is cache-first. Controller and standalone-sender
  health expose only `transport_operation`, `transport_failure_class`, optional
  safe status/retry-after, `transport_consecutive_failures`, and
  `transport_success_at`. `poll` identifies update ingress;
  `send_message`/`send_document` identify durable outbox delivery. Repeated
  identical failures create one `telegram_transport_error` event and one
  `telegram_recovered` event after success. Direct-provider pollers publish the
  same bounded events in their isolated state database. Raw exception text,
  token-bearing URLs, payloads, local paths, and chat identifiers are
  intentionally unavailable; do not reconstruct them in shared logs.
- For group-access warnings, inspect the monitor result's aggregate
  `telegram_access` counts and cached monitor transport fields. `unknown` means
  the check could not establish access; it preserves any prior open access
  episode without a fresh observation or a recovery claim. The monitor persists
  failed-cycle counts across its one-shot runs using the existing health row.
  Confirmed group rejection and a failed probe are separate diagnostics under
  [REQ-OPS-006](../product/PERSISTENCE_AND_RECOVERY.md). Hermes fallback uses
  `hermes send --to DESTINATION --quiet --file -` with the body on stdin;
  a positional `-` is literal message text in the supported CLI.
  An authentication rejection (401) also leaves group access unknown; its safe
  status/class remains in cached monitor health, and sustained failure degrades
  the monitor. HTTP 400/403 without a recognized Telegram rejection body is a
  failed probe, including responses from a proxy or network filter.
- External queue delivery: run one `agents-projects-hub sender HUB_CONFIG`
  alongside the selected provider workers, then set `outbox_runtime` to
  `external`. The default `controller` value preserves the previous deployment
  until that sender is ready. In external mode, the sender is the only process
  that delivers shared project-group outbox rows for all locally managed queue
  providers, including providers whose execution remains embedded.
  Attachment payloads are private immutable files under `artifact-spool` beside
  the configured state database. Do not relocate, edit, or clean a queued spool
  file manually; successful Telegram delivery removes it. Investigate retained
  files together with pending or failed outbox rows before reclaiming space.
- Optional Hub ingress: when `hub_bot` is configured, `agents-projects-hub
  controller HUB_CONFIG` polls project groups as Hub and stores its Telegram offset
  separately from Codex. Controller startup reads only that ingress token;
  provider tokens remain owned by response senders and direct-message services.
  Hub mode requires an external queue worker for every locally managed
  productive provider and the external outbox sender.
  `agents-projects-hub serve HUB_CONFIG --agent codex` remains a separate,
  direct-message-only Codex ingress with its own offset and credential boundary.
  Direct-message ingress does not overwrite the Controller health identity.
  Omitting `hub_bot` retains Codex ingress for rollback. Privacy Mode and live
  bot/menu changes remain an owner-coordinated deployment acceptance step.
- Public Telegram menu drift: `agents-projects-hub telegram-commands HUB_CONFIG`.
  Apply the exact scoped menus with
  `agents-projects-hub telegram-commands HUB_CONFIG --sync`.

## Operating rules

- Keep real configuration, state, tokens, OAuth material, sockets, logs, and
  provider sessions outside Git with restrictive permissions.
- Repair only the failed component. Do not make Hub, Hermes, tlive, or a shared
  Codex app-server mandatory dependencies of each other.
- The Codex daemon serves its shared app-server socket from
  `/tmp/codex-daemon-UID`. Units with `PrivateTmp` see it only through the
  `BindPaths` line in the shipped templates; without it the Hub silently runs
  Codex on the stdio fallback and the monitor cannot refresh the model catalog.
  Start the shared app-server before the Hub units, and restart the Hub units
  after the daemon recreates that directory (for example after a reboot). The
  `agents-projects-hub-codex-socket-dir.service` oneshot prepares that directory
  again on every dependent start and has no start rate limit, so several quick
  restarts do not leave it failed.
- The Codex multi-auth integration is retired
  ([ADR 0047](../decisions/0047-retire-codex-multi-auth.md)). Delete its keys
  from the Hub configuration before upgrading; removing a leftover helper,
  data directory or drop-in from a host is a separate authorized task.
- Back up SQLite consistently before migration and verify recovery artifacts.
- Do not restart services, alter bot/privacy settings, or run live Telegram E2E
  as part of a documentation-only task.
- External upgrades require a backup, contract tests, smoke test, health gate,
  and rollback path.
- Exact in-flight turns are not recoverable after machine loss; communicate this
  limit instead of inferring success from stale state.
- Durable queue, sender, socket, and replacement-host procedures:
  [`QUEUE_RECOVERY.md`](QUEUE_RECOVERY.md).
- Owner-coordinated final queue cutover, acceptance, and rollback:
  [`LIVE_CANARY.md`](LIVE_CANARY.md).
- Service `SIGTERM` and `SIGINT` handlers only request shutdown. Controller and
  direct-provider ingress stop polling at the next bounded return. Workers and
  the sender check stop state around lease acquisition and return work observed
  before invocation without consuming an attempt. Cleanup waits are bounded.
  A signal can still race after the final safe-boundary check; if supervision
  terminates work past that boundary, provider recovery keeps it
  `indeterminate` unless provider-specific evidence proves a safe result.
  Telegram delivery may be duplicated after transport ambiguity, but provider
  execution is never repeated for that reason. Never manually reset ambiguous
  work to `queued` merely because shutdown occurred.

## Queue write failures

For a worker cycle error, check the same process's local journal for
`queue_write_error`. This diagnostic needs no database write. The operation
describes why the scheduler entered the write path after its initial read.
`scheduler_refresh` means an idle declaration was missing, stale or changed,
`job_lease` means the normal claim path, and `stale_recovery` means a scan for
expired leases. Work may arrive between the initial read and the transaction.

`phase=begin` means the writer transaction could not start. `phase=transaction`
covers work after entry, including commit or rollback. `elapsed_ms` measures the
whole attempt up to the error, capped at 60,000 ms. `code` distinguishes
`SQLITE_BUSY`, `SQLITE_LOCKED`, other codes and missing codes. `sqlite_code`
retains the numeric extended result when available. The journal groups repeats
by operation, phase and code class for one minute. A record cannot identify
the competing writer or prove how long it held a lock. It authorizes no retry.

## Hermes Telegram drift and liveness

`agents-projects-hub doctor HUB_CONFIG` reports whether all registered project
chat IDs are present in both Hermes Telegram group allowlists and whether the
gateway event-loop heartbeat is fresh.

`agents-projects-hub monitor HUB_CONFIG --repair` additionally checks the
private Hermes Bot API status. A non-empty update queue is sampled twice before
repair. Missing registered groups are merged into Hermes configuration without
removing unrelated groups, and policy drift, a stale heartbeat, or a persistent
queue can trigger one Hermes-only restart per cooldown. API/network failure by
itself is alerted but does not cause a restart loop.
