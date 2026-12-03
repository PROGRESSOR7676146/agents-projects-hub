# Decision map

Status: active  
Last updated: 2026-11-08

This directory is the durable entry point for consequential product and
architecture decisions. New records should be named `NNNN-short-title.md`.
Accepted records are not rewritten to hide a changed decision; supersede them
with a new record.

## Accepted decisions already established

| Decision | Current outcome | Source |
| --- | --- | --- |
| Local Codex full access | Explicit local `full` uses full access and no approval requests, with fail-closed runtime verification. | [ADR 0096](0096-codex-full-access-profile.md) |
| Impact-classified incidents and owner paging | The monitor separates work-stopping incidents from noise and pages the owner only for them; analysis starts only from the owner's «Разобрать», never automatically. | [ADR 0084](0084-impact-classified-incidents-and-owner-paging.md) |
| Late receipts and notice ordering | Exact late receipt evidence survives lease expiry; new unknown execution notices do not block later saved finals. | [ADR 0069](0069-late-receipts-and-notice-ordering.md) |
| Proven-not-sent Telegram retry | Native initial socket failures may retry through existing fenced delivery; post-connect and historical unknown evidence stays conservative. | [ADR 0068](0068-proven-not-sent-telegram-retry.md) |
| Product identity | Agents Projects Hub; internal `hermes_codex_router` remains for compatibility. | Product requirements |
| Project topology | One private forum group per registered local project; numeric topic identity. | Product requirements and tests |
| Routing | One central ingress; ordinary → active, Reply → author, mention → target, selected/pasted quote → active. | Product requirements; tests and commit history |
| Context | No automatic handoff or unseen-dialogue injection; bounded visible history is supplied only by explicit user request. | [ADR 0009](0009-explicit-context-no-automatic-handoff.md) |
| Provider identity | One bot identity per runtime, not per model or account. | Product requirements and tests |
| Codex accounts | Official Codex login only; the multi-auth integration is retired and its configuration keys are rejected. | [ADR 0047](0047-retire-codex-multi-auth.md) |
| Headless Codex approvals | By default shared sockets use companion-backed `on-request`; isolated stdio denies escalation. Local `full` is the ADR 0096 exception. | [ADR 0006](0006-headless-codex-fallback-approvals.md), [ADR 0096](0096-codex-full-access-profile.md) |
| Shared Codex socket boot | Readiness requires a successful Unix connection; stale socket inodes cannot release tlive ordering. | [ADR 0007](0007-connectable-shared-socket-readiness.md) |
| Resident Codex proxy lifetime (superseded) | systemd owned the multi-auth proxy helper's cleanup; retired with the integration. | [ADR 0008](0008-resident-codex-proxy-lifetime.md), superseded by [ADR 0047](0047-retire-codex-multi-auth.md) |
| Recovery plane | Hermes Gateway and Agent Session Remote/tlive are independent service channels, not project groups or mandatory Hub dependencies. | Product requirements; `RECOVERY_PLANE.ru.md` |
| Operational alerts | One explicit Hub Operations/Alerts topic; configured Hub bot primary, legacy Codex fallback when no Hub bot exists, Hermes recovery fallback to the same topic; no automatic session-size advice. | Product requirements REQ-OPS-006 |
| Local frontend | Native CLI is preferred; one-writer lease is mandatory; tmux remains fallback. | Product requirements and tests |
| Publication privacy | Deployment identities and live transcripts remain outside Git; automated privacy scan is mandatory. | Product requirements and security policy |
| Durable execution isolation | Planned deterministic Controller, SQLite queue, strict topic FIFO, isolated provider workers, and outbox; unknown in-flight turns become `indeterminate`, not automatic retries. | [ADR 0001](0001-durable-provider-job-queue.md) |
| Live input semantics | Durable burst collection, capability-aware Codex steering, FIFO fallback, and model-free emergency stop. | [ADR 0004](0004-durable-input-batching-steering-and-stop.md) |
| Runtime health | Components publish bounded last-known state to SQLite; status classifies the cache without provider or model calls. | [ADR 0002](0002-durable-runtime-health-cache.md) |
| Telegram transport health | The third consecutive transport failure degrades health once; a proven success recovers and re-arms the episode. | [ADR 0015](0015-telegram-transport-health-threshold.md) |
| Runtime-event retention | Diagnostic events retain at most 30 days and 10,000 newest rows without touching current health, alerts, or provider work. | [ADR 0014](0014-bounded-runtime-event-retention.md) |
| Telegram interaction | Providers own conversational meaning; the Hub owns Telegram UI effects and delivery guarantees. | [ADR 0005](0005-telegram-interaction-contract.md) |
| Provider instruction channel | Codex receives Telegram Contract v2 through native thread developer instructions; prompt fallback remains only for providers without an accepted native channel. | [ADR 0013](0013-native-provider-interaction-instructions.md) |
| Messenger task start | Complex work publishes a concise approach and proceeds without a mandatory timer; pause only for a real decision or authority boundary. | [ADR 0010](0010-no-mandatory-grace-period.md) |
| Native session transfer | `/local` and `/return` transfer exclusive ownership of the same provider session; return performs no automatic summary or handoff. | [ADR 0011](0011-explicit-native-session-ownership-transfer.md) |
| Deployment provenance | Every runtime reports an immutable Git revision; production never executes from a mutable development checkout. | [ADR 0012](0012-verifiable-immutable-deployments.md) |
| Single-owner runtime (withdrawn) | ADR 0016 proposed collapsing the Controller, worker and sender into one runtime; it was accepted and withdrawn on 2026-09-05 when ADR 0017 kept the isolated topology. The file was deleted; its text remains in Git history (`a100c3b`). | Withdrawn ADR 0016 |
| Hub sessions in tlive | Hub owns project conversation and continuation; tlive remains approval-only for marked Hub Codex turns while retaining full UX for interactive Codex. | [ADR 0017](0017-tlive-approval-only-hub-sessions.md) |
| Handled provider failure | Retain bounded visible partial text in an incomplete outbox notice, distinguish preparation failure, and persist Telegram cooldowns without replaying work. | [ADR 0018](0018-visible-results-on-provider-failure.md) |
| Codex process-loss recovery | Schema-22 execution/visible checkpoints and exact-turn read-only reconciliation preserve results without productive replay; rollback must support schema 22. | [ADR 0019](0019-durable-codex-execution-checkpoints.md) |
| Uncertain-work resolution | Schema-23 immutable operator annotations close reviewed `indeterminate` cases without changing evidence or authorizing replay. | [ADR 0020](0020-immutable-indeterminate-resolutions.md) |
| Long-task progress | Schema-24 provider progress queue delivers bounded commentary without completing or replaying work, and supersedes stale pending progress at terminal state. | [ADR 0021](0021-durable-rate-limited-progress.md) |
| Saved Codex session adoption | Schema-25 immutable origins, local preview/apply, atomic replacement and first-return boundary; exact resume without conversation substitution. | [ADR 0022](0022-explicit-codex-session-adoption.md) |
| Deterministic saved-session connect | Schema-26 unifies topic, Hub-private and local-code selection; a real marker receipt atomically activates Telegram without `/return`, while unknown sends preserve the old binding. | [ADR 0023](0023-deterministic-session-connect.md) |
| Project/group provisioning | Schema-27 lets the owner-only Hub queue bounded local-root and forum creation through a separately enabled, pinned Telegram user session; ambiguous external operations stop for exact local reconciliation. | [ADR 0024](0024-user-authorized-project-group-provisioning.md) |
| Provisioning fencing and owner membership | Schema-28 snapshots every configured owner, fences the private user session and workflow lease, centralizes project resolution, and persists command/result delivery recovery. | [ADR 0025](0025-provisioning-fencing-and-owner-membership.md) |
| Public commit authorship | Author, committer, tagger, `Name <email>` trailers and the hosted merge source owner are publishable; message prose and files stay scanned. Supersedes ADR 0026. | [ADR 0085](0085-public-commit-authorship.md) |
| No silent session rebind on project relocation | Schema-29 project editing preserves immutable group identity, blocks live provider state, and recovers the registry/SQLite commit without rewriting provider-native roots. | [ADR 0027](0027-no-silent-session-rebind-on-project-relocation.md) |
| Explicit Codex provider routing | Schema-30 retains source provenance while a local provider setting pins start/resume and native CLI transfer without replacing the thread. | [ADR 0028](0028-explicit-codex-provider-routing.md) |
| Execution root validation | Recheck the registered canonical allowlisted Git root before Hub-owned execution; invalid roots fail before invocation with no automatic replay. | [ADR 0029](0029-execution-time-root-validation.md) |
| Root execution exclusion | Schema-31 transactional ownership permits at most one Hub-owned productive writer per canonical root across topics/providers; unresolved uncertainty retains the scope. | [ADR 0030](0030-canonical-root-execution-exclusion.md) |
| Bounded root concurrency | Schema-32 global capacity and durable fairness permit parallel Hub workers only on independent canonical roots or explicitly bound and revalidated worktree lanes. | [ADR 0031](0031-bounded-root-concurrency.md) |
| Durable inbound Telegram materials | Schema 33 atomically binds verified text/image snapshots to queue jobs and session/root identity; albums are one turn, late files stay FIFO, forwards remain passive, and unavailable content is explicit. | [ADR 0032](0032-durable-inbound-telegram-materials.md) |
| Truthful context and quota telemetry | Current Codex context comes from the latest `last` snapshot; quota labels come from reported duration, while missing/stale data stays explicitly unknown/cached. | [ADR 0033](0033-truthful-context-and-quota-telemetry.md) |
| Maintenance validation | Cheap contracts fail before expensive checks; focused iteration and one canonical pre-push run preserve independent CI without a receipt cache. | [ADR 0034](0034-fail-fast-maintenance-validation.md) |
| Exact Codex turn recovery | Schema 34 separates provider terminality from incomplete job history, enables explicit same-session continuation, and gates adoption of an already opened CLI. | [ADR 0035](0035-exact-terminal-turn-reconciliation.md) |
| Durable local-root blockers | Schema 35 refuses new blocked input, holds already accepted queue work for an exact owner decision, and delivers Hub notices independently of provider execution. | [ADR 0036](0036-durable-local-root-blockers.md) |
| Evidence-based task allocation | Accepted foundation for participant evaluation and resource-aware allocation; implementation pending, optional judges and bounded experiments. | [ADR 0037](0037-evidence-based-task-allocation.md) |
| Multiple Codex worker slots | Separate Codex processes share a bounded queue while retaining one client/connection per slot, root exclusion, fairness and exact revision health. | [ADR 0038](0038-multiple-codex-worker-slots.md) |
| Limited Claude CPA workers | Separate Claude CLI slots share queue bounds; the initial adapter is text-only until human/native and scoped installation gates pass (ADR 0072). | [ADR 0039](0039-claude-cpa-worker-scaffold.md) |
| Bounded Claude/Codex collaboration (retired) | Hub role and review orchestration withdrawn; project instructions own independent review. Claude parity remains deferred; scoped installation and the general journal remain. | [ADR 0065](0065-retire-hub-lead-advisor.md), [ADR 0072](0072-trusted-personal-installation.md), superseding [ADR 0040](0040-bounded-claude-codex-lead-advisor.md) |
| Parallel isolated test modules | Canonical tests run every module in its own discovery process in parallel; focused selectors import sibling fixtures as discovery does. | [ADR 0041](0041-parallel-isolated-test-modules.md) |
| Pre-commit gate | A versioned pre-commit hook refuses unvalidated working-tree content and runs cheap contracts, the history scan and the full parallel suite; Pyright stays at push. | [ADR 0042](0042-pre-commit-gate.md) |
| Survived-failure diagnostics | Deliberately survived failures log only exception class and a static site label, rate-limited, to stderr/journald; Ruff S110/S112 forbid new silent handlers. | [ADR 0043](0043-bounded-diagnostics-for-survived-failures.md) |
| Hotspot growth ratchet | Every module ≥1,500 lines and function ≥200 lines needs a bounded exception in `docs/operations/hotspots.json`; growth past its bound fails validation. | [ADR 0044](0044-hotspot-growth-ratchet.md) |
| Provider-expansion gate withdrawn | New provider work, including Claude parity, no longer waits for live acceptance of existing providers; evidence levels and security boundaries are unchanged. | [ADR 0045](0045-withdraw-provider-expansion-gate.md) |
| Topic-wide emergency stop | `stop` cancels every unstarted job in the topic and interrupts the running turn of whichever provider owns it, not only the active agent. | [ADR 0046](0046-topic-wide-emergency-stop.md) |
| Codex multi-auth retirement | Account pool, rotation, pool alerts and helper calls removed; retired keys fail at load before any path or helper access; no schema change. | [ADR 0047](0047-retire-codex-multi-auth.md) |
| Out-of-band update and incident plane | Hub observes (incident journal, stack drift); Hermes sends model-free incident cards and analyzes only on the owner's press; a deterministic tool, independent of both runtimes, switches the stack only from an owner-confirmed plan. Planned in four stages. | [ADR 0048](0048-out-of-band-update-and-incident-plane.md) |
| Task visibility and stop certainty | Unknown interruption retains the root; durable control notices are independent of provider results and preserve ambiguous delivery. | [ADR 0049](0049-task-visibility-and-stop-certainty.md) |
| Claude native invocation evidence | Persist the exact session/root before invocation and validate bounded structured output without inventing native turn IDs. | [ADR 0050](0050-claude-native-invocation-evidence.md) |
| Accepted-turn activity and queue notices | Schema 37 binds passive Codex progress to exact execution identity and delivers admission snapshots through the existing Hub sender. | [ADR 0051](0051-accepted-turn-activity-and-queue-notices.md) |
| Protected Claude file permissions | An opt-in native hook uses a bounded pinned tlive extension; the existing worker/SQLite own binding, one-use receipt consumption and cleanup. | [ADR 0052](0052-protected-claude-file-permissions.md) |
| Claude editor-first delivery | Deliver project reading and editing first; full parity, native transfer, saved-session connect and images require a later owner-triggered extension. Existing safety gates remain. | [ADR 0067](0067-claude-editor-first.md) |
| Claude authority custody (amended) | Global same-UID/admin exclusion study stopped for trusted installation; scoped launch/native/human checks remain. | [ADR 0053](0053-claude-custody-reference-deployment.md), [ADR 0072](0072-trusted-personal-installation.md) |
| Notice-bound work retry reports | Candidate passive Reply control reports the existing job through the durable notice sender; independent review and deployment remain separate. | [ADR 0054](0054-notice-bound-work-retry-reports.md) |
| Managed Codex profile continuity | Immutable selection snapshots and passive native confirmation preserve named profiles without claiming complete custody or enabling unsupported writers. | [ADR 0055](0055-managed-codex-profile-continuity.md) |
| Provider-neutral process namespace | Shared pinned builder preserves the Claude facade and adds a provider-free read-only/private-network witness; scoped installed checks remain open under ADR 0072; advisor work is withdrawn (ADR 0065). | [ADR 0056](0056-provider-neutral-process-namespace.md) |
| Sealed review material capsules | Retained offline primitive; advisor integration withdrawn by ADR 0065, no productive authorization. | [ADR 0057](0057-sealed-review-material-capsules.md), [ADR 0065](0065-retire-hub-lead-advisor.md) |
| Bounded review pipe primitives | Retained offline framing/gate/fixtures; advisor integration withdrawn by ADR 0065. | [ADR 0058](0058-bounded-review-pipe-primitives.md), [ADR 0065](0065-retire-hub-lead-advisor.md) |
| Final/progress delivery certainty | Schema43 fences sends, preserves unknown outcomes and multipart receipts, and separates late native proof from delivery replacement. | [ADR 0060](0060-final-and-progress-delivery-certainty.md) |
| Explicit document-loss attestation | Schema59 records a local owner’s exact missing-artifact attestation without changing delivery evidence; recovery coverage stays explicitly degraded. | [ADR 0109](0109-explicit-artifact-loss-attestation.md) |
| Local owner delivery holds | Schema44 records exact immutable permission to continue past unknown delivery, preserving receipts, results and independent safety boundaries. | [ADR 0061](0061-owner-delivery-hold-dispositions.md) |
| Worker operations-drain control | Default-off bounded local socket binds one exact incarnation and request; operation-only receipts grant no native or deployment authority. | [ADR 0070](0070-worker-operations-drain-control.md) |
| Trusted personal installation | Accept trusted same-UID/admin residual risk; keep scoped controls and human permissions, one-root editor closure and independent reciprocal Hermes repair. | [ADR 0072](0072-trusted-personal-installation.md) |

The table is an index, not a substitute for the normative product requirements.
Create an individual decision record when a future change supersedes any row or
introduces a durable trade-off whose rationale must outlive its implementation.

- [0094: One-command Hub deploy](0094-one-command-hub-deploy.md) — proposed; first source slice fixture-tested.

- [0073: Passive card evidence and independent Codex custody](0073-tlive-approval-evidence-and-server-custody.md) — source candidate; live acceptance pending.

- [0074: Owner-closed historical blockers](0074-owner-closed-history.md) — source candidate; preserves raw uncertainty and permanent send fences.

- [0075: Personal Claude developer profile](0075-claude-personal-developer-profile.md) — minimal ordinary-root goal closed; later increments retain separate acceptance.

- [0077: Temporary Claude Bash consent](0077-temporary-claude-bash-consent.md) — explicit per-session consent until worker/tlive restart; prompt card settlement.

- [0079: Long human permission waits](0079-long-human-permission-waits.md) — human waiting is separate from productive deadlines; installed acceptance pending.

- [0080: Claude workstation profile](0080-claude-workstation-profile.md) — wide readonly view with masks; superseded before installation by 0081.

- [0081: Claude workstation host view](0081-claude-workstation-host-view.md) — whole host readonly, Docker shared, preauthorized foreground Bash, no masks; installed and live-accepted on 0.11.5.

- [0082: Claude subscription route](0082-claude-subscription-route.md) — explicit `auth_route`, native subscription token without CPA, optional fixed account per project without pools or switching, `developer` excluded; installed acceptance pending.

- [0083: Durable Claude corrections](0083-durable-claude-corrections.md) — opt-in streamed text, durable input ownership and same/next result boundaries; source candidate.

- [0087: Autonomous project upkeep](0087-autonomous-project-upkeep.md) — agents close superseded PRs, merge green Dependabot updates, deploy released revisions with a rehearsed rollback and settle stale state without asking, then report; backup restores, credentials, permanent deletion and trust changes stay with the owner.
- [0088: Boot-time external Codex server start](0088-boot-time-codex-server-start.md) — the monitor alerts when the external Codex app-server is not listening; an opt-in boot start lets the first start of each boot prove closed clients itself and remove only the previous boot's dangling socket link.
- [0089: Prepared release switching](0089-prepared-release-switcher.md) — source candidate for a standalone grouped switch/rollback primitive; trusted-runtime and deployment integration remain separate.
- [0090: Native installed backup input](0090-installed-backup-input.md) — artifact-bound readback and inspectable SQLite snapshots; installation publication and full recovery adoption remain separate.
- [0091: Workstation project without a trust scan](0091-workstation-project-not-trust-scanned.md) — `workstation` admits hardlinks, special files and large trees in the project like Codex; bind aliases with the session HOME still refuse; installed and live-accepted on 0.11.5.
- [0092: Session hygiene and agent-run procedures](0092-session-hygiene-and-agent-run-procedures.md) — each session removes the worktrees, branches, kits and processes it created; agents run every technical procedure, and a step that still needs the owner is a tracked defect.
- [0093: Hub-owner delivery-hold recovery](0093-hub-owner-delivery-hold-recovery.md) — a configured Telegram owner can release only one exact unknown saved-result FIFO hold through a Hub-bound preview/callback; delivery remains unknown and deployment/acceptance are pending.

- [0095: Claude host profile](0095-claude-host-profile.md) — explicit unconfined, prompt-free owner authority.
- [0097: Reply choices as Telegram buttons](0097-reply-choice-buttons.md) — a provider's last `[[choices: …]]` line becomes session-bound Hub-bot buttons; a press is the owner's ordinary reply.
- [0098: Claude context cost visibility](0098-claude-context-cost-visibility.md) — one-hour prompt cache by default, per-request usage in the reply footer and `/status`, honest 429 notices and cost-aware working practice.
- [0099: Early understanding and Claude progress](0099-early-understanding-and-claude-progress.md) — contract v3 for Codex and Claude asks for an early understanding message and regular updates; Claude interim texts are delivered as progress.
- [0101: Claude local CLI hand-off](0101-claude-local-cli-handoff.md) — `/local` for the Claude host profile opens the same session in the terminal through a Hub command under a shared writer lock; no credential in Telegram.
- [0102: Images for the Claude host profile](0102-claude-host-images.md) — with streamed input enabled, images ride in the initial frame of that channel under the existing bounds and replay check.
- [0103: Claude model catalog from the route](0103-claude-route-model-catalog.md) — without an explicit catalog, the newest Anthropic model per family from the loopback route's model list, read by the monitor without inference.
- [0104: Boot start reconciles interrupted Codex executions](0104-boot-start-reconciles-interrupted-codex-executions.md) — the first boot start of the pinned server first settles executions left by a crash through the worker's own model-free recovery, then applies the unchanged idle gate; no replay, queued work untouched.
- [0105: Boot start leaves queued Codex work in place](0105-boot-start-leaves-queued-codex-work.md) — after that reconciliation, queued work that never started no longer refuses the first boot start when no Hub process that could lease it is observed; leased and executing work still refuse.
- [0106: Quiet, short Russian notices](0106-quiet-short-russian-notices.md) — acceptance and handoff notices are recorded but not sent, ordinary queue waits only after a delay; failure and uncertainty notices are short Russian text with one action and collapsed detail.
- [0107: Telegram decision for uncertain Claude work](0107-telegram-decision-for-uncertain-claude-work.md) — after proof that its process ended, an uncertain Claude job offers one-tap «Проверить и продолжить» or «Закрыть без повтора» through the Hub bot, recorded in an immutable schema57 ledger; the artifact switch ships off.
- [0108: Receipt-bound document artifact retirement](0108-receipt-bound-document-artifact-retirement.md) — schema58 preserves exact v1 terminal document-delivery evidence after Hub removes its private spool copy; legacy/incomplete records stay blockers and consumer integration remains separate.
- [0110: Read-only topic status panel as the first delivery](0110-read-only-topic-status-panel.md) — `/panel` keeps one edited Hub-bot status message per topic with only an owner «Обновить» button; activity kinds stay distinct, silence is never a reason to intervene, and panel failures stay isolated; default-off.
- [0111: Reply, quote and forward context](0111-reply-quote-forward-context.md) — the replied-to message's bounded text and author kind and each burst part's own quote reach the turn as labelled quoted data; a forward joins the turn its burst is still collecting, else waits for the next.
- [0112: Agent mail between configured topics](0112-agent-mail-between-topics.md) — default-off owner-configured routes let an agent send one staged text letter per answer to another topic; the Hub bot shows it there with an owner-only «Обработать» button that admits it once as the owner's ordinary message; no passive delivery, wake or obligations (schema 61).
- [0114: One-tap new session with handoff](0114-one-tap-new-session-with-handoff.md) — default-off; an answer ending with `[[handoff]]` gets a Hub-bot «Новая сессия с handoff» (and «▶ option») control; the owner's press archives the session that wrote it and admits that answer as its successor's first input in one transaction; no file, schema change or automatic handoff.
- [0115: Day deploys only on the owner's request](0115-owner-requested-day-deploys.md) — amends ADR 0087 rule 3: outside the installation's scheduled deploy window an agent deploys only a release the owner explicitly asked to install, or a named change asked to go live; others wait (for the owner until the unattended window exists); no urgency exception; rollback and restarting a failed component stay immediate.
- [0116: Local no-tlive mode](0116-local-no-tlive-mode.md) — `tlive_enabled: false` loads only with Codex `full` and no confined Claude profile; tlive is then neither read, probed, polled nor alerted, Hermes is the only recovery channel, the app-server expectation and the ADR 0017 marker stay; reconfigurable; only `tlive.service` is stopped, nothing removed.
- [0113: Claude CLI store and unattended nightly promotion](0113-claude-cli-store-and-nightly-promotion.md) — owner's standing authorization: the Claude CLI of unconfined workers lives once per digest outside releases behind one `current` pointer; nightly promotion of the newest one-day-old, manifest-verified candidate after the release's model-free gate, automatic rollback; supersedes the Claude part of ADR 0048's updater.
- [0100: Background work with automatic resume](0100-deferred-background-resume.md) — deferred by the owner; agents keep bounded waits; reopening criteria recorded.
- [0117: Exact inputs for nightly Hub admission](0117-nightly-hub-admission-evidence.md) — read-only plan and archived-baseline evidence for the first same-schema profile. Executor and activation pending.
- [0118: A private pinned current-turn widget](0118-personal-turn-widget.md) — one owner-selected project in the Hub bot's DM, with navigation to its source topic or delivered result.
- [0119: Stale worktrees are archived and removed by every sweep](0119-stale-worktree-sweep.md) — amends ADR 0087 rule 4 and ADR 0092 rule 4: `scripts/prune-worktrees.py` removes clean merged worktrees after a day and any other after seven idle days, once its staged and unstaged changes and files are archived and verified and its commits kept by refs; locked worktrees, possible Hub lanes, missing directories and worktrees in use stay; the commit gate counts linked worktrees.
- [0120: Model menus follow what the route serves](0120-model-menus-follow-the-route.md) — Codex and Antigravity menus leave out models whose wire name the configured loopback route does not serve; AGY levels use one closed vocabulary and wire rule; an Antigravity launch with an unserved model is refused before start; the built-in Antigravity list is gone; a planned `models check` adds baseline diffs and explicit live checks.
- [0121: Agents run technical live checks; the owner accepts intent](0121-agents-run-technical-live-checks.md) — owner decision 2026-12-02, amends ADR 0087 and ADR 0092 rule 1: assigned interactive sessions run technical live checks (Telegram E2E through the owner's test accounts, with the provider turns the check needs) without asking, in verified test places only, with existing credentials in place, small spend, no approvals and private per-criterion evidence; direct model probes stay owner-invoked; the owner accepts new interfaces and other intent items from one prepared scenario; background automation stays model-free.
