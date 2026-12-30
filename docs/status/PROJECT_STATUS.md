# Project status

Status: active alpha
Release: v0.11.88

The attended upgrade supports [delivery choices](../decisions/0147-delivery-warning-actions.md),
[serial corrections](../decisions/0150-serial-claude-corrections.md) and
[decision-card edits](../decisions/0153-isolated-recovery.md). The schema-69
[rollback reader](../operations/IMMUTABLE_RELEASES.md#schema-69-rollback-qualification)
is v0.11.85. Live acceptance remains installation-specific.

Source checkpoint: [0.8.0](../operations/RELEASE_0_8_0.md); earlier entries
are historical. The PR/tag own combined source gates; live acceptance is separate.

Repository capabilities only; deployment inventory and live evidence stay private.

## Capability summary

Offline evidence only; live checks: [backlog](../operations/STABILIZATION_PLAN.md#live-acceptance-backlog).

| Capability | Repository state | Live acceptance | Contract |
| --- | --- | --- | --- |
| Persistent private workspaces | Opt-in with the external queue. Controller, worker and sender tested with fake transports. [Four-bot transitions](../operations/PERSONAL_CHATS.md#four-bot-window) and [independent confirmation](../decisions/0149-personal-window-confirmation.md) have offline coverage with simulated services and archive. | Pending per installation, including file backup | [REQ-ID-008](../product/IDENTITY_AND_INTERACTION.md), [ADR 0143](../decisions/0143-personal-chats.md) |
| Claude corrections during execution | Opt-in, up to eight serial corrections. [Offline native tests](../testing/CLAUDE_STREAM_INPUT.md) verified the host parser with two corrections across tool calls, a running command and a late input on Claude Code 2.1.316, 2.1.357 and 2.1.358. Restricted 2.1.357 qualification remains open. | Pending | [REQ-ROUTE-010](../product/IDENTITY_AND_INTERACTION.md), [ADR 0150](../decisions/0150-serial-claude-corrections.md) |
| [Codex CLI discovery](../operations/CODEX_CLI_STORE.md#read-only-discovery) | Passive installer and doctor comparison of native targets, listener and stdio. [Guarded fallback amendment](../operations/CODEX_CLI_STORE.md#guarded-codex-stdio) with offline return checks | Installed fallback acceptance, shared installation, adoption and updates pending | [ADR 0152](../decisions/0152-shared-host-cli.md) |
| Multiple Codex worker slots | Implemented | Pending (three projects) | [REQ-QUEUE-002](../product/DURABLE_QUEUE_AND_CONTROL.md), [ADR 0038](../decisions/0038-multiple-codex-worker-slots.md) |
| Claude Code CPA worker | Text-only default; opt-in developer and workstation implemented; confined linked worktrees; subscription route: ADR 0082 | Bounded ordinary-root developer acceptance complete; workstation live-accepted on 0.11.5; linked-worktree productive acceptance and full parity remain separate | [REQ-AUTH-009/SEC-008](../product/ACCOUNTS_CONTROL_AND_SECURITY.md), [ADR 0067](../decisions/0067-claude-editor-first.md) |
| Managed Codex permission-profile continuity | External queue slice and immutable schema-39 snapshots; native offline adapter coverage | Pending scoped live checks; global helper/admin isolation not claimed; unsupported local boundaries remain refused | [REQ-SEC-001](../product/ACCOUNTS_CONTROL_AND_SECURITY.md), [ADR 0055](../decisions/0055-managed-codex-profile-continuity.md) |
| Claude/Codex lead and advisor | Retired from Hub scope; not implemented | Not required | [Retired IDs](../product/IDENTITY_AND_INTERACTION.md#explicit-claude-codecodex-collaboration), [ADR 0065](../decisions/0065-retire-hub-lead-advisor.md) |
| Minimal outcome journal | Read-only projection and schema-45 owner assessments implemented offline | Assessment/correction canary pending | [REQ-EVAL-010](../product/EVALUATION_AND_ALLOCATION.md), [ADR 0062](../decisions/0062-owner-outcome-assessments.md) |
| Participant evaluation and allocation | Broader scoring/allocation foundation accepted; not implemented | — | [Requirements](../product/EVALUATION_AND_ALLOCATION.md), [ADR 0037](../decisions/0037-evidence-based-task-allocation.md) |
| Stop certainty and independent notices (schema 36) | Implemented; canonical checks and independent review at `d3be874` | Pending | [REQ-QUEUE-005/013](../product/DURABLE_QUEUE_AND_CONTROL.md), [ADR 0049](../decisions/0049-task-visibility-and-stop-certainty.md) |
| Final/progress send certainty (schema 43) | Included in 0.8 source gates | Pending | [REQ-QUEUE-005](../product/DURABLE_QUEUE_AND_CONTROL.md), [ADR 0060](../decisions/0060-final-and-progress-delivery-certainty.md) |
| Receipt-bound document retirement (schema 58) | Published source artifacts v0.11.25 plus schema-compatible rollback v0.11.26: append-only proof for terminal v1 document delivery; rollback retains spool files. On schema 60, install target v0.11.29 removes proved spool copies after final delivery and rollback v0.11.28 turns that cleanup off | Pending compatible consumer and installation readback | [REQ-QUEUE-005](../product/DELIVERY_AND_RECEIPTS.md), [ADR 0108](../decisions/0108-receipt-bound-document-artifact-retirement.md) |
| Explicit document-loss attestation (schema 59) | Historical source release v0.11.27 (not an install or rollback target), reviewed at its merge head; carried by schema 60, where install target v0.11.29 permits and rollback artifact v0.11.28 refuses new declarations: immutable owner attestation and closed-snapshot inventory distinguish degraded loss from receipt proof | Pending compatible consumer, installation readback and recovery acceptance | [REQ-QUEUE-005](../product/DELIVERY_AND_RECEIPTS.md), [ADR 0109](../decisions/0109-explicit-artifact-loss-attestation.md) |
| Exact delivery control (schema 47) | Explicit consent and consumers included in 0.8 source gates | Activation pending | [REQ-QUEUE-005](../product/DURABLE_QUEUE_AND_CONTROL.md), [ADR 0063](../decisions/0063-delivery-control-reconciliation.md) |
| Queue snapshots and accepted Codex activity (schema 37) | Implemented slice; focused offline validation, final canonical evidence and required review pending | Pending | [REQ-QUEUE-012](../product/DURABLE_QUEUE_AND_CONTROL.md), [ADR 0051](../decisions/0051-accepted-turn-activity-and-queue-notices.md) |
| tlive card/server lifecycle | Source candidate | Pending | [ADR 0073](../decisions/0073-tlive-approval-evidence-and-server-custody.md) |
| Codex server start with historical uncertainty | Offline start/refusal coverage; uncertainty and fences retained | Pending installation and restart | [REQ-OPS-005](../product/PERSISTENCE_AND_RECOVERY.md), [start procedure](../operations/TLIVE_RELIABILITY.md) |
| Codex approvals observed before acceptance (schema 40) | Separate fenced observation slice under validation; accepted execution authority is unchanged | Pending | [REQ-QUEUE-012/013](../product/DURABLE_QUEUE_AND_CONTROL.md), [ADR 0051](../decisions/0051-accepted-turn-activity-and-queue-notices.md) |
| Claude preparation retry | Implemented offline with a disposable CLI and simulated Telegram | [Installed check pending](../operations/STABILIZATION_PLAN.md#live-acceptance-backlog) | [ADR 0148](../decisions/0148-claude-preparation-retry.md) |
| Telegram decision for uncertain Claude work (schema 57) | Implemented offline; `REMOTE_UNCERTAIN_DECISION` enabled from v0.11.23 (v0.11.22 ships it off as rollback) | Pending installation and Telegram acceptance of both buttons | [REQ-QUEUE-004](../product/DURABLE_QUEUE_AND_CONTROL.md), [ADR 0107](../decisions/0107-telegram-decision-for-uncertain-claude-work.md) |
| Personal session card | Provider DM topics, optional pin, native widget or HTML refresh, and passive Antigravity usage. Controller and sender covered together with a fake Bot API. | Pending on supported clients | [REQ-UX-011](../product/IDENTITY_AND_INTERACTION.md), [ADR 0154](../decisions/0154-personal-session-widget.md) |
| Personal current-turn widget | Owner selects a project in the Hub bot's DM. One pinned card tracks work and links to the confirmed result (schema 62). Controller and sender covered together with a fictional Bot API. | Pending in Telegram, including pinned preview | [REQ-UX-011](../product/IDENTITY_AND_INTERACTION.md) |
| Unavailable forum topic | Schema 65, first install pair 0.11.73 with 0.11.72 rollback. Saved text copy to the requesting owner and per-topic queue pause | Disposable Telegram exercise with a simulated incoming press. Installed acceptance [pending](../operations/STABILIZATION_PLAN.md#revised-delivery-scope) | [ADR 0140](../decisions/0140-unavailable-topic.md) |
| Missing final parts in the source topic | Schema 64 with offline transport tests and separate 0.11.60 rollback; the topic-preserving 63→64 migration needs a deployer with [ADR 0137](../decisions/0137-topic-routing-across-migration.md) | Pending archive qualification and live acceptance | [ADR 0136](../decisions/0136-topic-part-recovery.md) |
| Standing topic delivery policy | Local owner setting per topic (off by default, schema 63, ADR 0126): an unknown saved final answer stops blocking later work and session controls without being resent; a separate notice offers the private copy. Source candidate, offline fixtures only. | Pending: independent review, release and one-topic live pilot | [REQ-QUEUE-005](../product/DELIVERY_AND_RECEIPTS.md) |
| Topic status panel, read-only first delivery | Install target v0.11.29 with schema-60 rollback artifact v0.11.28, same code, behind the default-off `topic_panel` flag: `/panel`, `/panel off`, owner «Обновить», low-priority sender edits with per-operation evidence | Owner live-accepted on 0.11.29 (2026-11-23); compact text and idle last-result fix installed with 0.11.31 | [REQ-UX-010](../product/IDENTITY_AND_INTERACTION.md), [ADR 0110](../decisions/0110-read-only-topic-status-panel.md) |
| Agent mail between topics (schema 61) | Install target v0.11.31 with schema-61 rollback artifact v0.11.30 (mail off by capability), same code, behind default-off `agent_mail` routes: per-turn addresses, one staged text letter per answer committed with the result, Hub-bot display with owner-only «Обработать», failure notice to the source, no passive delivery or wake | Installed on 0.11.31 with the first route enabled; owner live-accepted both directions (2026-11-24); a second press on a used button not exercised live | [REQ-CTX-008](../product/IDENTITY_AND_INTERACTION.md), [ADR 0112](../decisions/0112-agent-mail-between-topics.md) |
| Custom reply and handoff choices | v0.11.51: «Свой вариант» asks for text without starting a model. Only the handoff card stores a pending choice (schema 63 unchanged). | Technical Telegram E2E check passed for both paths on v0.11.51 (2026-12-13, ADR 0121); owner intent look open | [REQ-UX-006 and REQ-CTX-009](../product/IDENTITY_AND_INTERACTION.md) |
| Topic executors and single-job handoff | v0.11.58: independent topic settings, saved sessions, fresh handoff and shared writer exclusion. Offline two-topic and rollback fixtures. | First attended update, installed rollback and Telegram acceptance pending. | [ADR 0134](../decisions/0134-topic-recipients.md) |
| One-tap new session with handoff | Released in v0.11.32 behind default-off `session_handoff`, no schema change: `[[handoff]]` marker, Hub-bot control after the answer, owner press archives the session and admits the answer as its successor's first input in one transaction, stale and repeated presses refused. From v0.11.35, the original card also works after Codex `/model`, using the empty session created by the selection | Installed and enabled in the acceptance installation. Claude accepted. Direct Codex continuation and stale-session refusal observed on earlier releases. Codex handoff after model selection awaits Telegram acceptance | [REQ-CTX-009](../product/IDENTITY_AND_INTERACTION.md), [ADR 0114](../decisions/0114-one-tap-new-session-with-handoff.md), [acceptance backlog](../operations/STABILIZATION_PLAN.md#live-acceptance-backlog) |
| One-press attended installation | v0.11.64, off by default. Hub replies to the original request, verifies a single owner press and fences the prepared plan. Offline Controller, listener and rollback fixtures. | [Installation package, bootstrap and live acceptance pending](../operations/STABILIZATION_PLAN.md#one-press-owner-installation) | [ADR 0135](../decisions/0135-owner-install-command.md) |
| Supervised same-schema recovery | Offline fault tests for [attended return](../operations/NIGHTLY_HUB_ADMISSION.md#attend-an-interrupted-supervised-return) during service starts and preservation of the first refusal | Joint stand, independent notification and actual polling pending. Inactive by default. | [ADR 0141](../decisions/0141-supervised-nightly-recovery.md) |
| Evening release selection | Model-free selection of the highest stable tag on main, workflow-bound catalog, declared compatible transition, rollback rehearsal and one expiring backup window | Joint sealed-kit and archive-runner qualification and scheduled installation pending | [ADR 0123](../decisions/0123-model-free-nightly-release-selection.md) |
| Backup-bound nightly Hub release | Read-only admission plus source executor and independent observation for same-schema plans. Offline fault tests cover admission, exact run binding, interrupted recovery and snapshot readback. In v0.11.55 the executor bounds monitor startup by the current phase and refuses unsafe repeat recovery before stopping restored services. [Supervised recovery](../decisions/0141-supervised-nightly-recovery.md) adds an opt-in observer with isolated fault tests | Compatible Base-produced receipt, topology timing and scheduler acceptance pending | [REQ-OPS-010](../product/PERSISTENCE_AND_RECOVERY.md), [ADR 0117](../decisions/0117-nightly-hub-admission-evidence.md), [runbook](../operations/NIGHTLY_HUB_ADMISSION.md) |
| Generated migration rollback | Offline tool in v0.11.51: exact-tree check, reviewed table inventory and attended two-release package | First independently published generated pair and installed rehearsal pending | [ADR 0128](../decisions/0128-generated-migration-rollback.md), [procedure](../operations/IMMUTABLE_RELEASES.md#prepare-a-migration-rollback) |
| Archive consumer gate for manual deploys | Source release v0.11.51 (ADR 0127): `scripts/hub_archive_gate.py` `preflight`, `adopt`, `verify`, `supersede`; durable hold before a single hand-off, strict body and exit parsing, bounded child process, deploy-lock identity recheck; offline tests with a fake consumer | First real `adopt` and `verify` confirmed after the same-schema v0.11.51 install (2026-12-13); first use on a migrating install pending | [REQ-OPS-010](../product/PERSISTENCE_AND_RECOVERY.md), [ADR 0127](../decisions/0127-archive-consumer-gate-for-manual-deploys.md), [runbook](../operations/HUB_DEPLOY.md#archive-consumer-gate) |
| Shared user-installed provider tools | Product direction only | Discovery, coordinated updates and real installation acceptance pending | [ADR 0152](../decisions/0152-shared-host-cli.md) |
| Codex CLI qualification | Inactive store, signed admission, isolated pair gate with exact saved-answer verification, launch resolver and offline switch recovery. Inactive systemd adapter, worker socket proof, start and deploy fences, amendment-aware rollback. Offline tests simulate systemd. | Pending isolated service and reboot drills, archive and nightly qualification, separate activation | [REQ-OPS-015](../product/PERSISTENCE_AND_RECOVERY.md), [host interface](../operations/CODEX_CLI_STORE.md) |
| Claude CLI store and nightly promotion | Released in v0.11.32 for the `host` profile: digest store outside releases, one `current` pointer, publisher-manifest admission, one-day soak on Hub's clock, release-bound model-free gate per pair, `hub_deploy` claude-status/promote/rollback with host-tool exit codes, migration seed from the sealed binary | Pending installation, migration deploy, host update tool integration and the first nightly promotion. Archive capture under the deploy lock (`claude-capture`), owner-reserved `claude-restore` (cold, before Hub starts) and the rollback boundary are released in v0.11.52; optional `--as-baseline` is in v0.11.54 with offline coverage; activation waits for a joint cold restore with the archive owner | [REQ-OPS-015](../product/PERSISTENCE_AND_RECOVERY.md), [ADR 0113](../decisions/0113-claude-cli-store-and-nightly-promotion.md), [ADR 0130](../decisions/0130-claude-store-archive-capture.md) |
| Local no-tlive mode | Released in v0.11.33 (ADR 0116): `tlive_enabled: false` loads only with Codex `full` and no confined Claude profile; doctor and monitor then treat Hermes as the only recovery channel, the app-server check and the ADR 0017 marker are unchanged; reconfigurable | Pending the switch of an installation | [REQ-OPS-005](../product/PERSISTENCE_AND_RECOVERY.md), [ADR 0116](../decisions/0116-local-no-tlive-mode.md) |
| Claude process observations (schema 42) | Ordinary quiet notices implemented; offline candidate under publication validation | Pending | [REQ-QUEUE-012](../product/DURABLE_QUEUE_AND_CONTROL.md), [ADR 0059](../decisions/0059-claude-process-observation-notices.md) |
| Durable local-root blockers (schema 35) | Implemented | Pending | [REQ-WRITER-008](../product/ACCOUNTS_CONTROL_AND_SECURITY.md), [ADR 0036](../decisions/0036-durable-local-root-blockers.md) |
| Codex ingress-loss precautions (schema 52) | Live observer and existing maintenance integration under exact-source validation; native offline witness passed | Pending | [REQ-QUEUE-014](../product/DURABLE_QUEUE_AND_CONTROL.md), [ADR 0064](../decisions/0064-codex-control-loss.md) |
| Exact Codex turn recovery (schema 34) | Implemented | Pending | [REQ-QUEUE-004](../product/DURABLE_QUEUE_AND_CONTROL.md), [ADR 0035](../decisions/0035-exact-terminal-turn-reconciliation.md) |
| Inbound Telegram materials (schema 33) | Implemented | Pending | [REQ-UX-009](../product/IDENTITY_AND_INTERACTION.md), [ADR 0032](../decisions/0032-durable-inbound-telegram-materials.md) |
| Context and quota telemetry | Implemented | Pending | [REQ-CMD-001](../product/ACCOUNTS_CONTROL_AND_SECURITY.md), [ADR 0033](../decisions/0033-truthful-context-and-quota-telemetry.md) |
| Early understanding and Claude progress | Implemented offline: contract v3 for Codex and Claude, Claude interim texts delivered through the progress outbox | Pending (genuine Claude turn shows an early understanding message) | [REQ-UX-001](../product/IDENTITY_AND_INTERACTION.md), [ADR 0099](../decisions/0099-early-understanding-and-claude-progress.md) |
| Claude context cost visibility | Implemented offline: one-hour cache default, per-request usage footer and `/status`, 429 split | Pending (genuine turn with one-hour writes) | [REQ-CMD-001](../product/ACCOUNTS_CONTROL_AND_SECURITY.md), [ADR 0098](../decisions/0098-claude-context-cost-visibility.md) |
| Observed goal footer | Goal-only offline candidate; `/fast` remains open | Pending | [REQ-CMD-001](../product/ACCOUNTS_CONTROL_AND_SECURITY.md) |
| Topic worktrees and active Codex corrections | Opt-in per project, separate files and branches, explicit idle rotation. Full-profile socket input with exact receipt checks. Offline Git, SQLite and worker fixtures. | Live correction, concurrent topics and compatible rollback pending | [ADR 0138](../decisions/0138-topic-worktrees-and-steering.md) |
| Root exclusion, bounded concurrency, worktree lanes (schemas 31–32) | Implemented | Pending | [REQ-QUEUE-003](../product/DURABLE_QUEUE_AND_CONTROL.md), [ADR 0031](../decisions/0031-bounded-root-concurrency.md) |
| Saved Codex session connect | Implemented | Pending | [REQ-CMD-008](../product/ACCOUNTS_CONTROL_AND_SECURITY.md), [ADR 0023](../decisions/0023-deterministic-session-connect.md) |
| CLI session adoption and replacement | Implemented | Pending | [REQ-WRITER-009](../product/ACCOUNTS_CONTROL_AND_SECURITY.md), [ADR 0022](../decisions/0022-explicit-codex-session-adoption.md) |
| Explicit Codex provider routing | Implemented | Pending | [ADR 0028](../decisions/0028-explicit-codex-provider-routing.md) |
| Summary-free Codex `/local` and `/return` | Implemented | Required per deployed revision | [REQ-WRITER-006](../product/ACCOUNTS_CONTROL_AND_SECURITY.md), [ADR 0011](../decisions/0011-explicit-native-session-ownership-transfer.md) |
| Project-group provisioning | Implemented offline; deployment opt-in | Pending canary | [REQ-ONBOARD-006](../product/ONBOARDING_AND_ACCEPTANCE.md), [ADR 0024](../decisions/0024-user-authorized-project-group-provisioning.md) |
| Missing registry entry recovery | Implemented offline | Live use not verified | [Owner-local registry recovery](../operations/REGISTRY_RECOVERY.md) |
| Registered-project editing (schema 29) | Implemented offline | Pending canary | [REQ-PROJECT-EDIT-001](../product/ONBOARDING_AND_ACCEPTANCE.md), [ADR 0027](../decisions/0027-no-silent-session-rebind-on-project-relocation.md) |
| Scoped acceptance actor | Implemented | Live authorization pending | [AC-F-011](../product/ONBOARDING_AND_ACCEPTANCE.md), [ADR 0003](../decisions/0003-scoped-telegram-acceptance-actor.md) |
| Immutable releases and rollback rehearsal | Implemented offline | Deployment-owned | [REQ-OPS-010](../product/PERSISTENCE_AND_RECOVERY.md), [ADR 0012](../decisions/0012-verifiable-immutable-deployments.md) |
| Installed backup | Source slice | Adoption pending | [Contract](../operations/INSTALLED_BACKUP.md) |
| Codex multi-auth account pool and rotation | Retired | Not applicable | [ADR 0047](../decisions/0047-retire-codex-multi-auth.md) |
| Application recovery/handoff | Planned; full-host infrastructure externally owned | Bounded Hub restore pending; host drill not claimed | [REQ-OPS-012](../product/PERSISTENCE_AND_RECOVERY.md) |
| Incidents | Journal + default-off notices/dismiss; Analyze open | Pending | [REQ-OPS-013/014](../product/PERSISTENCE_AND_RECOVERY.md), [runbook](../operations/HERMES_INCIDENT_NOTICES.md) |

## Quality checkpoint

Minimal Claude developer closure is recorded at source `2f6fa35`; linked-worktree
follow-up `bfa08b6` passed canonical 3,434 tests and independent Opus review.
The [continuation plan](../operations/NEXT_DEVELOPMENT_SESSION.md#current-goal-and-order)
owns the bounded acceptance limits and next priorities. Temporary Bash consent
and immediate protected-card settlement have source regression coverage under
[ADR 0077](../decisions/0077-temporary-claude-bash-consent.md); their installation
and live callbacks remain pending. The current foreground-heartbeat follow-up
adds reader-local regression coverage; installed long-command acceptance remains
open in the continuation plan. [ADR 0081](../decisions/0081-claude-workstation-host-view.md)
workstation: live-accepted on 0.11.5. Earlier checkpoints are
[historical](PROJECT_STATUS_HISTORY.md) and do not override this checkpoint.

External Codex slots have offline admission, root-exclusion, fairness and health
coverage; deployment and live three-project acceptance remain pending. See
[REQ-QUEUE-002](../product/DURABLE_QUEUE_AND_CONTROL.md#implemented-queue-compatibility-and-local-provider-worker-isolation)
and [ADR 0038](../decisions/0038-multiple-codex-worker-slots.md).

Claude's original editor and visibility source evidence remains in
[ADR 0050](../decisions/0050-claude-native-invocation-evidence.md),
[ADR 0051](../decisions/0051-accepted-turn-activity-and-queue-notices.md) and the
[native editor fixture](../testing/CLAUDE_NATIVE_EDITOR.md#recorded-offline-evidence).
The current developer/linked-worktree checkpoint above supersedes their older
editor-only pending status; later parity and live increments retain their gates.

Participant evaluation and resource-aware task allocation are an accepted
product foundation; implementation and acceptance remain pending. See
[the owning requirements](../product/EVALUATION_AND_ALLOCATION.md) and
[ADR 0037](../decisions/0037-evidence-based-task-allocation.md).
Hub lead/advisor roles and their review workflow are retired by
[ADR 0065](../decisions/0065-retire-hub-lead-advisor.md), not implemented.
Independent cross-provider project review remains outside Hub orchestration.
The minimal outcome journal stays an independent milestone; source baseline
`c55ef97eca700c6728e26ee3f82adb5ec8cba0e2` includes the bounded projection and
schema45 owner assessments under ADR 0062. P6 retains provenance/live closure.
The minimal developer goal is closed; full parity, scoring and parallel
writers remain outside that completed scope. [ADR 0072](../decisions/0072-trusted-personal-installation.md) stops the
global same-UID/admin custody study; that stronger claim is not pending.

Schema35 root-blocker admission is implemented offline; deployment/live
acceptance remain pending under
[REQ-WRITER-008](../product/ACCOUNTS_CONTROL_AND_SECURITY.md) and
[ADR 0036](../decisions/0036-durable-local-root-blockers.md).

Schema 34 Codex recovery and exact already-open local reconciliation are in
repository implementation, pending immutable deployment and live Telegram /
provider acceptance. Offline tests exercise exact terminal evidence,
inspection-first continuation, paused queue work and ownership checks; see
[REQ-QUEUE-004](../product/DURABLE_QUEUE_AND_CONTROL.md#implemented-queue-compatibility-and-local-provider-worker-isolation)
and [ADR 0035](../decisions/0035-exact-terminal-turn-reconciliation.md).

Schema 66 supports [scoped Antigravity turns](../decisions/0142-antigravity-turns.md).
Installation and Telegram checks remain pending. Use 0.11.75 for rollback.

Antigravity native `/local` now pins the session model and effort with the same
argument builder used by productive turns. Existing effort suffixes are replaced
without duplication. Local CPA/direct profile isolation remains deployment-owned;
each deployment must prove migration, atomic settings persistence and a same-session
Telegram/TUI/Telegram round trip separately from these offline regressions.

Execution-time root validation still requires deployment and live continuity
verification; deployment and schema-compatible rollback remain separate gates.
Runtime rollback needs an artifact compatible with retained state; restoring an
old database is not a runtime rollback procedure.

## Implemented

- [Large Claude images](../decisions/0144-claude-image-copies.md) have offline
  coverage for copy selection, verified originals, native receipt checks and
  saved notices. Installed Telegram acceptance remains open.

Passive recovery diagnostics now compare the running Hermes Hub-plugin import
source with the exact clean Hub release and live database schema. A mismatch
is optional-channel degradation in doctor, but blocks deployment acceptance.
Schema rollouts include the idle gateway as a database consumer without changing
its native providers. Bootstrap refuses an existing Hub installation and no
longer installs legacy multi-auth ordering. Both owners' recovery capsules must
be republished after topology changes; see the recovery operations guide.

The administrative `session attach-codex` preview/apply interface remains
available for recovery. Earlier implementation and validation checkpoints
are retained in [project status history](PROJECT_STATUS_HISTORY.md).

- Numeric project/topic identity, canonical allowlisted roots, idempotent
  routing, persistent provider sessions, bounded visible context, and writer
  leases backed by versioned SQLite migrations.
- Additive durable provider-job, result, and Telegram-outbox schema with atomic
  idempotent enqueue, strict per-topic FIFO leases, canonical-root execution
  exclusion, conservative stale-job recovery, and a feature-gated embedded
  compatibility consumer. `dispatch_mode`
  defaults to `inline`; `queue_runtime` defaults to `embedded`.
- Isolated queue workers are available for locally managed Codex, OpenCode, and
  Antigravity behind `dispatch_mode: "queue"` and `queue_runtime: "external"`.
  `external_worker_agent_ids` selects each isolated provider independently and
  defaults to `codex`, preserving rollback and embedded compatibility for every
  other provider. Each worker owns only its adapter/process and SQLite execution,
  writes results and outbox rows, and neither reads Telegram credentials nor
  sends Telegram. `outbox_runtime` defaults to the stage-5 `controller` delivery
  path for safe rollback. When explicitly set to `external`, a standalone fair
  outbox sender owns every locally managed queue agent's
  Telegram identities and durable delivery retries; it has no provider adapter
  or RPC capability. The controller neither constructs adapters for isolated
  agents nor delivers their prepared rows. Direct-message provider services remain
  separate endpoints. Hermes remains externally managed
  and out of worker scope. Controller status/account commands never invoke a
  provider or account helper. No live queue cutover is implied by
  this repository change. Controller, direct-provider, worker, and sender
  processes handle `SIGTERM`/`SIGINT` as stop requests, use bounded Telegram
  polling and cleanup joins, release work when stop is observed before
  invocation, and preserve work past the final cooperative boundary for
  conservative ambiguity recovery. Managed-socket ownership guards remain part
  of the service/recovery stage.
- Additive SQLite runtime-health cache and bounded state APIs cover Controller,
  sender, monitor, and provider-worker identities. Wheel builds embed package
  version, exact Git SHA, build time, and a clean-tree assertion; each required
  process publishes that identity with its heartbeat. Cache-only `status`
  deterministically reports a converged, mixed, or unknown deployment without a
  provider/runtime probe. Monitoring emits one transition alert for a mixed or
  unknown revision episode and re-arms only after convergence. Existing
  heartbeat/error/provider-state classification and the single configured Hub
  Operations destination remain unchanged.
- A private mode-`0600` deployment manifest binds distinct active and rollback
  wheel digests and embedded clean-tree identities, the private configuration
  digest, the SQLite-consistent backup digest/schema, and the intended target
  schema. Its read-only gate re-inspects both wheels and rejects promotion or
  runtime rollback unless both immutable artifacts support the target schema;
  it never migrates state, starts services, or contacts a provider.
- Telegram polling and durable-send failures retain bounded operation/class,
  optional HTTP status/retry-after, failure count and success time. The third
  failure degrades once; successful transport clears and re-arms the episode.
  Direct-provider pollers share the contract without becoming required health
  components; best-effort chat actions do not block execution. See
  [REQ-OPS-006](../product/PERSISTENCE_AND_RECOVERY.md).
- Central Telegram ingress routes ordinary group input and Replies to the selected
  topic executor. Mentions do not route. Forwarded messages remain passive.
- Versioned provider-neutral Telegram interaction instructions now seed new
  Codex, Claude, OpenCode, Antigravity, Gemini-compatible, and Hermes sessions. Codex
  receives Contract v3 through native app-server `developerInstructions` on
  thread start and resume. Claude receives the full v3 contract and its note
  through `--append-system-prompt` on every Hub-owned start and resume, which
  its CLI capability check requires (ADR 0013); behavioral acceptance is open.
  Neither embeds the stable contract in the user turn. Other providers retain
  the bounded prompt fallback until their
  native channel passes separate capability and behavioral acceptance. Except
  for Claude, existing sessions receive the full current contract once after
  rollout; its version is acknowledged only after a successful provider turn,
  then compact reminders avoid paying the full contract cost repeatedly. Both forms explicitly require
  one focused question before drafting when missing audience, facts, format, or
  language materially changes the requested deliverable. Provider-specific notes tune
  presentation without changing safety authority. Local `doctor` diagnostics
  list the acknowledged version and binding state for at most 100 current
  active/retained provider sessions, identified by their Hub session ID;
  archived sessions and raw provider thread IDs are omitted. This provenance is
  informational and does not expand the ordinary mobile `/status`. Private-chat
  queue admission and external sender refresh use Telegram's native ephemeral
  `Thinking…` draft; project groups retain the bounded `typing` action because
  Bot API drafts are private-chat only. Receipt ticks remain Telegram-owned and
  are not imitated with reactions.
- Long provider results are split into ordered, independently valid Telegram
  HTML messages instead of being truncated. Queue-backed delivery persists each
  part and resumes at the first part without a recorded Telegram message ID;
  provider execution is never repeated for a delivery retry.
- Queue-backed project turns accept deliberate artifacts only from the exact
  per-job staging directory. Accepted files are copied into a private Hub-owned
  spool and bound to the durable outbox by size and SHA-256; the sender verifies
  the snapshot again immediately before upload and removes it only after Telegram
  acceptance. Valid files are bounded by aggregate bytes rather than an arbitrary
  attachment count. Shared stale files, symlinks, unsafe filenames, archives, and
  secret-like names are rejected with a bounded visible notice. Hub-owned
  direct-message and legacy inline turns use the same isolated staging,
  validation, and immutable spool boundary with immediate delivery. Hermes retains
  its independent native Gateway transport rather than sharing Hub credentials.
- Providers declared `managed_externally` retain their native admission path
  and are never enqueued into the local worker queue, preventing accepted jobs
  without an eligible consumer. All-external productive routes remain unclaimed
  by Hub, mixed routes admit only their locally managed target set, and model
  menus use cached/configured data without invoking the external runtime. Codex
  remains the locally managed primary provider. Startup detects nonterminal
  queue rows left by a prior ownership configuration and fails visibly until
  they are drained or explicitly reconciled.
- Optional separate Hub Telegram controller identity for project-group ingress,
  commands, callbacks, and menu ownership. It persists a distinct `hub` update
  offset, keeps Codex as the default productive provider, and does not replace
  provider response/outbox identities. The controller loader opens only the Hub
  token when configured, or only Codex's token for legacy ingress; omitted
  `hub_bot` configuration preserves the prior Codex controller behavior.
- Telegram token files are validated as a single credential rather than merely
  containing a colon, so labels or copied surrounding text fail preflight. The
  operational timer schedules its first run relative to activation and every
  later run relative to the monitored unit, including a post-cutover start.
- Automatic inter-agent handoff and unseen-dialogue injection are disabled at
  both routing and SQLite boundaries. Provider/model switches are deterministic
  local state changes. The bounded topic journal remains available only through
  the explicit advanced `/context [agent_id] [1..20]` request; it is intentionally
  absent from the compact Telegram command menu. User-forwarded messages retain
  their separate passive-quote semantics for the next productive turn.
- The scoped MTProto acceptance actor has fixed checks for deterministic
  commands, full model selection, provider connectivity, Reply provenance,
  passive forwarded quotes, rapid multi-message bursts, and bounded
  emergency-stop recovery. The stop check accepts either an active-turn stop
  acknowledgement or an explicit nonzero queued-job cancellation before it
  verifies a fresh provider response. A Codex-only Contract v2 scenario selects
  the exact aligned Codex identity and evaluates four delivered behaviours: a bounded
  short answer, focused clarification, ordered complex-task approach and
  recommendation, and exact artifact attachment. Repository tests cover the
  evaluator; each deployment still requires its own private live evidence. An
  aligned two-provider scenario verifies that a
  switch injects no history and `/context` retrieves only explicitly selected
  visible history. It accepts no arbitrary prompt from configuration
  and fails fast on the first failed scenario or when unrelated senders
  contaminate the dedicated canary topic.
- Its opt-in `p0_p1_live` scenario now replaces the deployment-local runner for
  seven P0/P1 checks. It proves provider-visible document/album bytes, FIFO
  admission during an active turn, durable cardinality across a controlled
  Controller/worker restart, the explicit over-20-MB notice, truthful response
  context/quota labels, and read-only status/account output. Private state and
  restart authority remain explicit deployment inputs; repository tests prove
  the actor logic, not a live Telegram or provider result.
- Hub-owned stop acknowledgements for affected work are persisted through the
  shared Telegram outbox and delivered by the Hub identity. Idle stop replies
  remain immediate. Release environments use the checked-in hash-locked
  runtime dependency export, whose exact derivation from `uv.lock` is enforced
  by the repository validation gate.
- Codex app-server, Hermes Gateway integration, OpenCode, and Antigravity
  adapters with isolated failure boundaries. Contract tests pin structured CLI
  output, safe argv/approval modes, app-server RPC shapes, Hermes hook fields,
  and Antigravity statusline cache safety; incompatible output fails only the
  owning adapter/worker.
- The Codex worker selects the official stdio fallback before `turn/start` when
  the shared app-server socket is absent or refuses connections. Transport transfer
  starts a new thread with bounded visible context instead of attempting to
  resume a thread still writer-locked by the shared server.
- Shared Codex sockets retain `on-request` approvals for their companion client.
  The isolated stdio fallback uses `never` inside `workspace-write` and
  explicitly declines any unexpected server approval request, preventing a
  headless turn from waiting forever on a companion that cannot reach it.
- Hub-owned Codex turns carry an approval-only transport marker. A compatible
  tlive companion still forwards their Allow/Deny requests, but suppresses
  duplicate prompt/completion cards and reply-to-continue. Interactive Codex
  sessions on the same shared socket retain the full Agent Session Remote UX.
- Compact `/status`, `/accounts`, cached and paginated `/model`, confirmed
  single-session `/new`, `/local`, and `/return` controls. Codex, Antigravity and
  [Claude host](../decisions/0101-claude-local-cli-handoff.md) return ownership
  without invoking a model or copying a transcript. Claude lock and context checks
  have offline coverage. Installed acceptance remains open. OpenCode retains bounded summaries.
- Private last-known-good provider catalogs with bounded callback keys. The
  deterministic monitor refreshes stale Codex, OpenCode, and Antigravity
  catalogs hourly while the Hub is in use and every 12 hours when idle, without
  invoking a model; failed discovery waits for the same interval and preserves
  the last good snapshot and raises one edge-triggered warning. The monitor
  never executes an account helper; a Codex catalog cached from the retired
  multi-auth matrix is replaced by native `model/list` metadata on the next
  refresh.
- Route-checked model menus (ADR 0120, source; installed acceptance pending).
  With `catalog_route_environment`, each refresh interval reads the loopback
  route's model metadata and the Codex and Antigravity menus leave out models
  whose wire name it does not serve; AGY levels include `xhigh`; an Antigravity
  launch with a recently confirmed unserved model is refused before start; an
  unserved default raises a warning; a model the route starts serving is marked
  new. Checks of models in use (`models check`, live checks of open sessions'
  models, first-turn marking) are planned.
- Complete model menus (ADR 0122, source; installed acceptance pending). With a
  route, the Antigravity menu lists every exact ID the account serves, grouped
  by level, and turns and native resume launch AGY's exact selector
  (`gemini-api://`); the Claude menu lists every Anthropic model on the route,
  newest per family first; Codex discovery reads every `model/list` page.
- Menus learn from real turns (ADR 0124, source; installed acceptance pending).
  Each menu ranks the current and default model first, then models with a
  completed turn in the last seven days, then unverified ones, and models the
  provider refused in that time last with a ⚠️ mark, the date and the
  provider's vetted sentence; nothing is hidden or blocked and no request is
  made. A Claude model refusal notice quotes the provider's reason. Codex and
  Antigravity model refusals are not yet classified; checking a model before
  first use would need a separate owner decision (background inference).
- Provider-supplied OpenCode reset telemetry. The isolated OpenCode worker watches only runtime-log bytes
  appended after its owned process starts, recognizes the provider's exact
  usage-limit/reset phrase even when the CLI omits HTTP status, terminates a CLI
  that otherwise remains alive, and releases topic FIFO with a cached quota
  failure instead of waiting for the general turn timeout.
- Operational notifications are edge-triggered: unchanged deployment, catalog,
  and provider conditions are sent once and re-arm only after recovery. A
  configured Hub bot owns these service messages. Provider bot identities are
  never used for Hub-owned
  operational notifications, and an operations topic without `hub_bot` is
  rejected during configuration loading. Automatic Codex session context-size advice is
  disabled; compaction remains user initiated. Alert episodes left by the
  retired Codex account pool are released on the next notifying cycle.
  Doctor also checks a configured loopback Codex provider proxy without probing
  remote provider URLs or disclosing the configured endpoint; monitoring emits
  one alert per unreachable episode and re-arms after recovery.
- Durable masked Codex account snapshots for provider-free Controller status,
  plus private masked account hints and honest unknown-limit display for other
  providers. Cached quota and live worker availability remain separate signals:
  `/status` and `/accounts` surface a known provider/network failure in red even
  when a telemetry cache still reports unused quota; a newly started worker
  remains yellow/unknown until a provider turn proves availability. Stale quota
  values remain labeled as cached and cannot trigger low-quota alerts.
- Provider replies use one compact identity/model line and omit unavailable
  context/quota telemetry; see [interaction](../product/IDENTITY_AND_INTERACTION.md).
- Provider failure notices use the same durable Telegram outbox without being
  misclassified as successful model results. Antigravity consumes only a
  per-turn private diagnostic log, recognizes the provider's unsupported-network
  precondition without exposing raw logs, and reports the safe cause promptly;
  unknown post-invocation failures remain non-retryable and visibly uncertain.
  All generic uncertain notices state what happened, what Hub saved, and the next
  safe action.
- Declarative Telegram command-menu synchronization.
- Durable bounded Telegram burst collection keeps an unaddressed continuation
  within the same active provider session; socket-backed
  Codex steering and deterministic FIFO fallback; see [REQ-ROUTE-010](../product/IDENTITY_AND_INTERACTION.md).
  Exact-utterance stop uses provider/process interruption.
- Schema version 21 bounds diagnostic `runtime_events` to 30 days and the newest
  10,000 rows, pruning atomically with each insertion and independently of
  current health, alert state, and provider work. Upgrades first create a private
  SQLite-consistent backup; the migration and `user_version` update share one
  immediate transaction, so faults roll back without overwriting concurrent commits.
- Optional read-only Antigravity structured status/quota cache integration for
  compact `/status` and `/accounts`; private-file and freshness checks fail to
  unknown without invoking a model, and `doctor` reports each cache as fresh,
  stale, missing, malformed, oversized, or permission-unsafe.
- Recovery diagnostics accept the independently managed Hermes Gateway's fresh
  local heartbeat and bounded tlive status markers as liveness evidence while
  reporting supervisor state separately as active, confirmed inactive, or
  unavailable. A failed supervisor-bus probe is never labeled as an inactive
  unit, and independently healthy runtime evidence remains visible alongside
  it. Token-bearing tlive dashboard URLs are neither returned nor logged by the
  probe.
- [Queued Antigravity ACP](../decisions/0145-antigravity-acp-queue.md) is opt-in. The offline
  [worker matrix](../research/ANTIGRAVITY_ACP.md#reproduce-the-model-checks) covers
  14 explicit Flash, Neon, Carbon and Hydrogen selections with ordered corrections,
  exact route checks, a single final delivery and native resume. Separate cases cover stream loss.
  [Native questions](../decisions/0146-acp-native-questions.md) add optional Hub buttons
  and a free-text Reply within the same invocation. The sender makes one
  best-effort edit to close an unanswered card and remove its buttons, without
  delaying stop or replacing an accepted answer. At `bb4652a` a single test bot
  delivered live replies for all 14 pairs. Separate cases covered both answer paths,
  unrelated input during a question, stop, ordered corrections, resume and stream loss.
  The terminal handback used a simulated local reply between two live turns.
  Two interrupted Telegram trials are excluded. Fresh requests on those routes passed.
  [Installed multi-bot acceptance](../operations/STABILIZATION_PLAN.md#live-acceptance-backlog)
  remains open.
- Sandboxed Antigravity `accept-edits` with scoped execution, bounded streaming, optional
  additional workers and native file paths for verified images, PDF and XLSX. Source only.
  See [ADR 0142](../decisions/0142-antigravity-turns.md) for rollout and acceptance limits.
- Official Codex login with a shared-socket preference and official stdio
  fallback; the `codex-multi-auth` integration is retired and its configuration
  keys are rejected ([ADR 0047](../decisions/0047-retire-codex-multi-auth.md)).
- Independent Hub, Hermes Gateway, and tlive diagnostics and monitoring.
- A clean-tree Hub-owned recovery capsule publishes a self-contained schema-33
  immutable-deployment triage guide, source revision, timestamp, and content
  hashes into a neutral local store for the independent Hermes channel. It
  carries no private deployment inventory and creates no service dependency.
- Canonical validation and CI audit release metadata consistency; missing tags
  remain non-mutating debt. Exact Git SHA identifies deployed source.
- Privacy gate that rejects deployment identities, raw histories/session dumps,
  owner-specific paths, Telegram secrets/identifiers, and local runtime files.
  Commit authorship (author, committer, tagger, `Name <email>` trailers and the
  hosted merge source owner) is publishable under ADR 0085; message prose and
  files remain scanned.
- Documentation validation inventories normative requirement IDs, protects
  numbered baseline sections by content hash, and checks local Markdown
  files/anchors repository-wide. The product index routes capability modules;
  the manifest records their current integrity inventory.

## Acceptance still required per deployment

- Summary-free same-session Codex return from ADR 0011 has automated coverage
  for active-work rejection, local-writer Telegram rejection, duplicate return,
  restart persistence, absence of a model call, and same-session continuation.
  Each deployed revision still requires its own Telegram → native CLI →
  Telegram acceptance. Other providers are outside this acceptance claim.
- Dedicated-user bounded Telegram baseline after deployment-local MTProto
  authorization. Repository checks define the safe scenarios; each deployment
  must still produce its own private live evidence.
- Natural or controlled Codex quota transition.
- Telegram privacy/admin policy, restart continuity, and reply provenance after
  any material provider or routing upgrade.

Live acceptance results belong in private operational records, not this public
repository.

## Planned recovery exercise

- REQ-OPS-012 separates bounded Hub application restore/handoff from externally
  owned host/WSL export, storage, keys and full-host drill. The retained external
  recovery guide is interface context, not unfinished Hub automation or proof of
  a cold restore. Hub restore must preserve captured scope and uncertainty.

## Deferred

- Automatic Antigravity account rotation pending a stable supported headless
  pool interface.
- Provider-neutral Session Bridge.
- Full provider parity for semantic remote companions.

## Rejected

- Automatic approval or sandbox relaxation.
- Telegram-selected filesystem paths or silent project rebinding.
- TUI screen scraping and message-by-message CLI transcript mirroring.
