# Stabilization plan

Source: [0.8.0](RELEASE_0_8_0.md); PR/tag record gates. Earlier entries: historical.
Live acceptance open. [Delivery](DELIVERY_RELIABILITY.md).

Maintenance: [0.7.1](STABILIZATION_RELEASE_0_7_1.md).

Status: active; stages 0–2 and 3b done, stage 3 in progress
Date: 2026-09-27; scope updated 2026-10-10
Owner: repository owner (decisions); primary agent implements/merges under
[AGENTS.md](../../AGENTS.md#review-merge-and-scope).
Pre-0.8 integrated checkpoint: `3750ccfb0f8eb98333f9219f3a697d6328890d04`.
The schema-38 protected file tools are implemented offline; follow
[ADR 0052](../decisions/0052-protected-claude-file-permissions.md) and the
[candidate runbook](CLAUDE_FILE_PERMISSIONS.md). Publication/review gates and
separately authorized native/Telegram acceptance remain open. Authority-isolation
source `6a848c7a326b35e4c3ea552339e8c5c3d7beba53` is included in 0.8;
activation remains separate.
Scoped installed/native checks remain open under
[ADR 0072](../decisions/0072-trusted-personal-installation.md) and the
[finite installation checklist](CLAUDE_CUSTODY.md). Global same-UID/admin custody
is not claimed; the former infrastructure study is stopped.
Next trigger: [revised delivery scope](#revised-delivery-scope) and the
[continuation plan](NEXT_DEVELOPMENT_SESSION.md); live/[backup adoption](INSTALLED_BACKUP.md) stays separate.
Keep deployment and live evidence private.

## One-press owner installation

Owner decision, 2026-12-18 ([ADR 0135](../decisions/0135-owner-install-command.md)).

- **Night.** Install eligible releases in the window under
  [ADR 0123](../decisions/0123-model-free-nightly-release-selection.md).
- **Day.** On an ordinary owner request ([ADR 0115](../decisions/0115-owner-requested-day-deploys.md)),
  the agent runs one reviewed command. It qualifies the newest tag, builds
  and rehearses the plan with rollback and any migration pair, then hands
  it to the independent installer. Use verified release evidence, keep
  deployment pins private and refuse gaps with a reason and no effect.
- **Button.** Hub offers "Install vX.Y.Z" in the requesting topic, releases
  the agent and waits without a deadline. Only the configured owner's press
  authorizes installation. No typing or second confirmation. The Controller
  claims the single-use callback through `HubState`, rechecks the press,
  release and plan digest, then hands that exact plan to the installer.
- **Destination.** Resolve the request's topic unambiguously from trusted
  Hub state or refuse. Model output has no authority. Shared-server sessions
  need no provider change ([owner-step defect](OWNER_STEP_DEFECTS.md)).
- **Source checkpoint (2026-12-18):** ADR and REQ-OPS-010 amended. Offline tests
  cover a long wait after the job ends, General and a numbered topic, admission over
  a real local socket, release and rollback gates. The
  [supervisor entry](HUB_RESTART.ru.md#одна-кнопка-владельца-adr-0135) needs a
  separately qualified installation package. Next, bind its fixed launcher,
  local checks and observer, rehearse the complete path, bootstrap a supporting
  release and obtain owner approval before widening the topic configuration.
  The old exact pin remains binding. No installed or Telegram acceptance yet.

Close after one ordinary owner request ends in a press in that topic, and the
press yields an independently verified installation. The agent runs only the one
command.

## Model-free nightly release selection

[Supervised recovery](NIGHTLY_HUB_ADMISSION.md#supervised-recovery) has
isolated fault coverage. Qualify the
[attended return](NIGHTLY_HUB_ADMISSION.md#attend-an-interrupted-supervised-return)
with the archive runner and sealed kit before activation. Check repeated loss,
retained work, unchanged archive pins, independent notification and real polling.
The existing runner still pauses for explicit recovery.

The approved [nightly selection design](../decisions/0123-model-free-nightly-release-selection.md)
extends the prepared-plan executor present at `d7c17f5`. The Hub publisher and planner,
an expiring handoff, and the archive runner's sealed toolchain and morning readback require
joint qualification. For the v0.11.55 executor, exercise slow monitor starts in both phases,
monitor overlap, late completion after timeout, interrupted and repeated recovery, lost executor
output, rollback and successful re-pin on the isolated stand before enabling the schedule.
Verify forward and recovery budgets separately and check restored services stay up.
For the v0.11.56 [reader bridge](../decisions/0131-paired-handoff-rollback.md),
verify recipient and session across controller startup, interrupted return, old
buttons, retained waits and delivered closeouts with the exact sealed kit.
Close after one real backup-bound install with independent observation and
confirmed archive adoption ([ADR 0123](../decisions/0123-model-free-nightly-release-selection.md)).

## Trusted-installation execution

Current sequence and fixed checkpoint weights: [P1–P7 execution plan](TRUSTED_INSTALLATION_PLAN.md).
It supersedes older global-custody, UID/VM-study and source-integration next
triggers below. Historical evidence is not current deployment acceptance.

## Revised delivery scope

[Unavailable forum topic](../decisions/0140-unavailable-topic.md) uses
[a separately qualified schema-65 rollback](IMMUTABLE_RELEASES.md#schema-65-rollback-qualification).
A disposable Telegram exercise observed a rejected send to a deleted topic,
a private notice and text readback, and delivery in a sibling topic. The
incoming button update was simulated. An administrator's send to a closed
topic succeeded, so closing a topic alone cannot prove rejection.
Before attended installation, verify the published pair on a populated
copy and qualify the archive reader. After installation check an actual
owner press, duplicate refusal and, where Telegram rejects a reversible
destination, reopening without provider replay. Keep working topics intact.

[Topic recovery](../decisions/0136-topic-part-recovery.md) needs
[rollback qualification](IMMUTABLE_RELEASES.md#schema-64-rollback-qualification)
and archive compatibility. For [warning actions](../decisions/0147-delivery-warning-actions.md)
qualify a schema-67 pair. Installed checks remain open for both choices,
late receipts, duplicates, the next handoff and owner review of the wording.

Current checkpoint, 2026-10-27: minimal developer goal closed; Bash consent/card
settlement published at `16694c3`, live acceptance pending. Active goal:
[developer tools/consultations](CLAUDE_DEVELOPER_TOOLS.md). The
[continuation plan](NEXT_DEVELOPMENT_SESSION.md#current-goal-and-order) owns
evidence, weights and closure. Broader stabilization remains open.
The older integration/editor-only next triggers below are historical.

Current owner order (2026-10-26): integrate stop/tlive tails, minimal Claude
developer in project groups, steer and extensions, local CLI and images,
personal project chat, then five independent sessions. The
[current goal](NEXT_DEVELOPMENT_SESSION.md#current-goal-and-order) owns execution
criteria and supersedes the historical editor-only next triggers below.
Later developer increments retain their own source and live gates;
the plan does not enable tools. Existing safety and unrelated backlog remain.

Owner decision under [ADR 0067](../decisions/0067-claude-editor-first.md): deliver
Claude project reading/editing first. This supersedes older Claude parity,
native-transfer and image next triggers below. The finite
[editor matrix](CLAUDE_LEAD_REVIEW_PLAN.ru.md#конечная-матрица-первого-этапа)
is the current Claude completion criterion. Full parity, native local/return,
saved-session connect and image enablement are deferred pending an observed
need and new owner decision; safety and other goal milestones are unchanged.

The opt-in [Claude image candidate](../decisions/0066-verified-claude-image-input.md)
builds on published corpus `6e88caede24351e30991cb4059f47cd42aab03ef`.
Offline evidence covers receipts, worker uncertainty and material-notice recovery.
Preserve its source evidence; image enablement and Telegram acceptance are
deferred by ADR 0067, not prerequisites for project-file editing.
Live activation, file tools, paid fallback and Hub roles remain excluded.

Owner decision: remove Hub-managed lead/advisor roles from the current goal and
release scope; cross-provider review belongs to project rules. See
[ADR 0065](../decisions/0065-retire-hub-lead-advisor.md). This section supersedes
older role/transport next triggers below; historical source evidence remains.
Last inspected source base: `851714b5005553906b29c771fcd095de133f776b`.
Owner: Hub maintainer, sole writer. Current trigger: P1–P7 above; retain the
[dependency inventory](RETAINED_PROVIDER_DEPENDENCIES.md) without repeating it. The
source base below is historical and does not select an installed candidate.

| Original goal item | Remaining scope |
| --- | --- |
| 1 — integration | Reviewed source integration, dependency selection, separately authorized exact-revision rollout and post-restart acceptance |
| 2 — authority | Managed-profile continuity and scoped launch/live checks; global same-UID/admin/helper custody is not claimed. Unsupported local/steering routes remain refused |
| 3 — visible control | Remaining provider progress, approvals, retry/stop and live control-loss acceptance |
| 4 — Claude project editor | Protected Read/Glob/Grep/Write/Edit, configured model/effort, exact Hub-owned sessions, human write approvals, stop/results/recovery and subscription without paid fallback; full parity deferred |
| 5 — roles | Withdrawn, not implemented; general outcome/time/usage journal remains an independent supporting milestone |
| 6 — live acceptance | Three independent projects, queue/approvals/stop, restarts and denied-access scenarios; connect and Telegram ↔ CLI for supported providers, deferred for Claude |
| 7 — operations/release | Hermes incidents/controlled updates, bounded Hub restore and external recovery handoff (REQ-OPS-012), remaining refactoring/release; full-host drill externally owned |
| Added footer visibility | [Existing /goal and /fast follow-up](STABILIZATION_CANDIDATES.md#planned-final-response-mode-indicators) |

Roles are withdrawn; the goal stays open. Preserve source/tests and independent
review. Scoring, judges and parallel writers stay excluded.

## Source candidates

Candidate and prerequisite sections, from the source integration checkpoint to
the final-response mode indicators, are kept unchanged in
[stabilization source candidates](STABILIZATION_CANDIDATES.md), each with its own
status. Still open there, with their next triggers:

- [Final/progress delivery certainty prerequisite](STABILIZATION_CANDIDATES.md#finalprogress-delivery-certainty-prerequisite)
- [Delivery control storage and preview prerequisite](STABILIZATION_CANDIDATES.md#delivery-control-storage-and-preview-prerequisite)
- [Coordinated delivery control authority](STABILIZATION_CANDIDATES.md#coordinated-delivery-control-authority)

The [original audit](STABILIZATION_CANDIDATES.md#why) and [owner decisions](STABILIZATION_CANDIDATES.md#owner-decisions-2026-09-27) accompany the source checkpoints.

## Stages

| Stage | Scope | State | Evidence |
| --- | --- | --- | --- |
| 0 | Fix the lifecycle test broken since `2d24e82`; review the Codex branch | Done: #80 | Canonical gate at `6ce927e`; review findings 1, 3, 4 fixed |
| 1.1 | Parallel isolated test modules; working focused selectors; pre-commit gate | Done: #81 | ADR 0041, ADR 0042; suite ~45 s instead of ~340 s |
| 1.2 | Bounded diagnostics for survived failures; Ruff S110/S112 | Done: #83 | ADR 0043 |
| 1.3 | CI from `uv.lock`; non-required coverage report | Done: #82 | Hosted run on 3.11–3.13 and coverage job green |
| 1.4 | README version checked by the release metadata audit | Done: #82 | Audit test |
| 2a | `CLAUDE.md`; review/merge rules; risk register; ADR 0016 tombstone; this plan | Done: #84 | — |
| 2b | Hotspot growth ratchet in every validation profile; rules 12 and 14 amended | Done: #85 | ADR 0044; 21 recorded hotspots |
| 2c | Capability summary table in project status; closure sections for six completed plans | Done: #86 | Prose still to move into owning modules |
| 3 | Extract `_handle_update`, `load_hub_config`, `cli.main`; remove dead code; tests for weak modules; injected clocks in timing tests | In progress: read-only `status`, `doctor` and monitor (#97); `cli.main` split into command handlers (#99); `run_monitor_once` and `evaluate_operational_alerts` below the hotspot line (#100); onboarding lease test on an injected clock (#101); `load_hub_config` split into section parsers (#103) | Dispatcher coverage 316 → 359 of 421 (#89) |
| 3b | Retire the multi-auth integration (reliability package B): migration contract, retired keys rejected before helper access, superseded ADRs | Done: #100 | ADR 0047; no schema change; host leftovers are a separate authorized task |
| 4 | Release 0.8.0; branch and worktree hygiene | Source promotion authorized; cleanup separate | Release PR/tag |

Prepared-release switching: [candidate](PREPARED_RELEASE_SWITCHER.md); review and integration pending.

## Live-acceptance backlog

- [Claude retry](../decisions/0148-claude-preparation-retry.md#installed-check)
  awaits installation and the duplicate-press check.

- [Claude image copies](../decisions/0144-claude-image-copies.md) await installation.
  On a route with images enabled, send a large screenshot as a document and a
  mixed album. Check the small labels, caption, image order, one visible copy
  notice and an unchanged next turn. Include a conversion refusal and verify
  that recovery preserves the saved notice without another provider call.

- [ACP canary](../decisions/0145-antigravity-acp-queue.md) awaits installed opt-in. Use the
  [isolated lab](../testing/ACCEPTANCE_LAB.md) for changed boundaries first.
  Check title refusal,
  two ordered corrections, one final, print/local continuity, stop, scope cleanup, loss without
  replay and rollback. For [forms](../decisions/0146-acp-native-questions.md) check a button and
  a text Reply in separate turns, one job each, retained unrelated text and stale taps after stop.
- Antigravity workers with schema 66 await the [scoped turn and attachment checks](../decisions/0142-antigravity-turns.md#acceptance).

Assigned agent sessions run the technical items through the owner's test
accounts; the owner accepts what depends on intent, such as the widget's look
([ADR 0121](../decisions/0121-agents-run-technical-live-checks.md)).

- [Personal chats](PERSONAL_CHATS.md) — verify file backup before activation, then test two bots, restart and drained rollback.
- Personal current-turn widget (REQ-UX-011), an owner intent check: the agent first verifies the
  API side in a designated test destination. On an explicitly authorized installation, select a
  registered project in the owner's private Hub chat, scroll away from its pinned card, then
  finish a turn in the project topic. Check which caption the pinned banner actually displays,
  tap back to the card and open the exact delivered message and files. Record client and version,
  and check the unsupported-client caption separately. A server receipt proves the API operation;
  only the client check establishes what the owner sees. Telegram currently refuses bot
  widgets in production (`INPUT_MEDIA_WIDGET_NOT_ALLOWED`); the owner then gets one notice.
- Claude contract channel (ADR 0013): after installation, a Claude topic receives the Telegram
  contract through `--append-system-prompt` on every start and resume. Check a short, an
  ambiguous, a long and an artifact-producing task, the long one in a resumed session: an early
  understanding message, progress updates and the artifact rules hold without the contract in
  the user turn.
- Definite Claude refusal: after installation, a Claude turn on a model the route refuses
  before any output ends as failed with one "choose another model: /model" notice, and the
  project is not paused. An Antigravity model refusal still pauses unless the launch check of
  ADR 0120 refuses it first.
- Route-checked menus (ADR 0120): with `catalog_route_environment` set for Codex and
  Antigravity, the menus show only models the route serves, a newly served alias appears within
  one monitor cycle, and an Antigravity turn with an unserved model ends with one "choose
  another model: /model" notice and no pause; a model the route starts serving appears within
  an hour with the "new" mark. Layer C (`models check` with a diff and an explicit `--live` check
  of open sessions' models only; other models checked by a new session's first turn) is the next
  source slice; every stack update and Hub deploy acceptance runs its passive part once it
  exists, and its live part only in an interactive session (ADR 0121).
- Complete model menus (ADR 0122): after installation, the Antigravity menu lists the route's
  model families with their levels, and two different levels of one family complete through the
  queue with the exact ID on the route; an existing session keeps its model and level; the Claude
  menu offers an older Anthropic version that completes a turn; the Codex menu still matches the
  route.

- [Codex store](CODEX_CLI_STORE.md) (ADR 0129). The inactive service
  integration has offline fixtures. Exercise real user units on an isolated
  installation, recovery after reboot, every terminal and helper entry,
  stopped-state checks and Hub release → Codex change → Hub rollback.
  Qualify the forward release gate, cold restore and a new nightly kit. Activation requires a separate owner request.
- Claude CLI store (ADR 0113, v0.11.32): pending the migration deploy, the host update
  tool's nightly `claude-promote` call and the first promotion and rollback in
  the installed system. Capture and ordinary cold restore with a rollback
  boundary shipped in v0.11.52. Before activation, exercise the [new history](../decisions/0130-claude-store-archive-capture.md#start-a-new-rollback-history)
  with the archive consumer on an isolated target: use a capture with a real
  predecessor, verify the independent expectation before start, then check the
  active CLI, status and refusal of the old rollback. Automated tests cover
  soak, both next-update outcomes and recapture; they do not replace that drill.
- Local no-tlive mode (ADR 0116, v0.11.33): pending the switch of an installation in the
  order of the [deploy runbook](HUB_DEPLOY.md#switching-tlive-off): the doctor
  reports tlive switched off before the service stops, a monitor run raises no
  tlive alert, the next owner-initiated Codex turn completes, and the way back
  is rehearsed.
- [Topic worktrees and Codex input](../decisions/0138-topic-worktrees-and-steering.md)
  need a compatible rollback rehearsal before creation is enabled. In a test project verify
  concurrent writes in two topics, same-topic FIFO, General, rename, restart, /status, live
  socket correction before the first answer, stop priority and a queued attachment. Compare
  configured and observed global and per-provider slots after all workers refresh.
  [Attended worker windows](HUB_DEPLOY.md#attended-worker-windows) have offline
  transaction coverage. Require separate supervisor review, both directions
  with held ingress, interrupted recovery, exact archive confirmation, a
  saturated queue with an extra waiting job and a restart before live acceptance.
- Codex clarifications ([REQ-UX-002](../product/IDENTITY_AND_INTERACTION.md) and
  [reply choices](../decisions/0097-reply-choice-buttons.md)): on a fresh and a resumed
  Telegram session, leave one material fact unspecified. Check for a delivered question
  before any dependent work, an idle worker, and one continuation of the same session
  after a typed answer or button press. A refused native input request must supply no
  answer and show no wait. Where native input is supported, check that concurrent
  question and permission waits are both visible in the widget until each resolves.
- [Independent topic recipients](../decisions/0134-topic-recipients.md): on an isolated
  project, switch A by command, model picker and handoff while B has a different model,
  effort and pending choice. Verify B’s next input and native session, a fresh C, Reply
  to an old author, restart, stale and repeated presses, and no concurrent writer on a shared checkout.
  Check Gateway admission separately. Rehearse rollback with mixed selections and a
  pending text choice before the first attended installation. No new pairs.
- One-tap new session with handoff (ADR 0114, v0.11.32): installed and enabled.
  Owner acceptance from a phone in a Claude topic at revision `6080628`
  (2026-11-26): the control appeared after an answer ending with
  `[[handoff: ...]]`, and a «▶ option» press opened one new session whose first
  turn carried that answer and the option. The owner confirmed that a second
  press, a press during a turn and a press after `/new` were refused.
  In a Codex topic, the owner observed the stale-session refusal after
  `/new` and `/model`. An owner press on v0.11.33 started a fresh Codex
  session with the saved answer, the same model and the same effort.
  The owner approved reusing the existing control after a Codex `/model`
  selection. Automated coverage exercises the fixed request as the first input
  of that successor and refusal after other input or `/new`. Live acceptance
  still needs a model selection followed by a press on the original control,
  including the option and repeat checks.
- Agent mail (ADR 0112): owner live-accepted on 0.11.31 (2026-11-24) for both
  directions of the first route. Each letter appeared in the other topic as a
  Hub-bot document with «Обработать», and one phone press started exactly one
  turn of that topic's agent, which read the whole letter. Still open: a second
  press on a used button was not exercised live (offline tests cover it).

- Reply, quote and forward context (ADR 0111): after deployment, from a real
  phone client, a Reply to an agent's earlier message in a new session, a Reply
  with a partial quote, and a forward with a comment must each reach the
  agent's turn. Offline tests do not close this item.

- tlive approval surface and independent Codex server custody: exact-source review,
  canonical/CI gates, then separately authorized migration, genuine human card
  delivery and tlive-only restart with unchanged external server and retained
  unknown controls. Offline tests do not close this item. See the
  [operator procedure](TLIVE_RELIABILITY.md).

- Claude `host` profile (ADR 0095): live accepted 2026-11-09 at 0.11.7
  `b65b4df` for a Telegram turn after `/new` that ran Bash and wrote a file
  outside the project through the CPA route with no permission request, and
  for resuming that conversation. A two-minute command first failed because the
  CLI moved it to a background task; with background tasks disabled it
  completed. At 0.11.7 `/stop` cancelled the turn but left its command running;
  with the per-turn scope of 0.11.8 (`01767c0`) `/stop` was live accepted: the
  turn was cancelled and its scope and command were gone.
- Codex `full` profile (ADR 0096): live accepted 2026-11-09 at 0.11.7 `b65b4df`
  for a turn after `/new` that wrote a file outside the workspace with no
  approval request; the turn started only after the thread confirmed full
  access and `never`, and for resuming that thread.
- Reply choice buttons (ADR 0097): an answer ending with `[[choices: …]]` shows
  Hub-bot buttons in a project topic; one press arrives as the owner's reply,
  a second press and old-session buttons are refused. For «Свой вариант» on both
  reply and handoff cards, check in Telegram that the press asks for text without a
  provider turn. Confirm the next text reaches the current session for a reply and
  opens exactly one successor for a handoff (ADR 0114). «Свой вариант» passed a
  technical deployment-local Telegram E2E check (ADR 0121) on 2026-12-13 at
  0.11.51 `349ec24`, through a test account in a test project topic: on both
  cards the press brought the text prompt and no provider job for 20 seconds;
  the reply text became one ordinary job, and the handoff text opened one
  successor whose single first input held the saved answer, the numbered
  options and the text. The owner's own look at the wording and flow remains open.
- Early understanding and Claude progress (ADR 0099): on a genuine owner request
  after installation, Claude's first interim message arrives in the topic within
  a minute or two and states its understanding; later progress arrives during the
  turn and the final answer is not duplicated. Checked from saved evidence.
- Claude host return ([ADR 0101](../decisions/0101-claude-local-cli-handoff.md)),
  pending installed acceptance. In a project topic and an enabled personal chat,
  check that the managed CLI blocks return, a fresh return after exit creates no
  job, stale context stays hidden and the next task resumes the same native
  conversation with fresh usage. Check both the menu and the command.
- Claude context cost visibility (ADR 0098): on a genuine owner turn after
  installation, the transcript shows one-hour cache writes, the reply footer
  shows the last request context, and `/status` shows the same value. Checked
  passively from saved evidence; no probe turn is sent.
- Private copy of a saved answer with unknown delivery (ADR 0093): the owner
  receives the copy in the private chat; delivery status and queue hold stay
  unchanged. Not yet exercised: it needs a genuine active delivery hold.

Each item needs deployment-local evidence at an exact clean revision, recorded
privately (see [live canary](LIVE_CANARY.md)). Repository tests are not
acceptance.

### Prerequisites

- **Acceptance actor (AC-F-011): available, currently an owner.** The dedicated
  acceptance user already exists and has run the bounded baseline before; its
  configuration, session and pinned identity are private deployment state
  ([testing guide](../testing/README.md#dedicated-acceptance-user)). The account
  is now also a configured owner, which configuration validation forbids for a
  scoped actor, so it runs with owner authority instead of one canary topic.
  Owner decision 2026-09-27: keep it for now and later restore a scoped,
  non-owner actor on a separate account.
- **First baseline at `ea5af70` (2026-09-27): 14 of 15 checks passed.** Routing,
  Reply, forwarded quote, burst, artifact delivery, context isolation and the
  Codex interaction contract passed. `stop_route` failed because the actor
  depends on check order: `context_contract` changes the active agent, and the
  emergency stop correctly targets the active agent, not the mentioned provider
  running the test turn. The actor must select its stop target explicitly.
- **Outsider account: available on request.** As of 2026-09-27 the owner also
  has a second Telegram account that belongs to no project group and is in no
  allowlist. It enables live negative checks that the scoped actor cannot
  perform: direct messages and commands to the Hub and provider bots, stale or
  foreign callbacks and one-time `/connect` codes, and attempts to reach
  project data without authorization. Each must fail closed with no provider
  invocation, no state change and no disclosure (REQ-SEC-006, AC-F-007,
  AC-NF-001). The agent runs this checklist through an existing signed-in
  outsider session (ADR 0121), one bounded send per step with its expected
  refusal written first; a reusable runner needs a separate, reviewed actor
  mode. Without such a session the checks stay pending. No identifier of either account
  belongs in the repository.
- **Deployment of the exact merged revision** through the immutable release
  procedure with a schema-compatible rollback artifact, under the
  [live canary](LIVE_CANARY.md) stop conditions. A day deploy needs the
  owner's request ([ADR 0115](../decisions/0115-owner-requested-day-deploys.md)).
  2026-09-28, on the owner's authorization: `adb8b37` (#90–#94, schema 35)
  replaced `ea5af70` with an empty queue. Evidence level: release identity. The
  manifest binds both wheels, the configuration and a consistent backup, and
  the synthetic rollout and rollback passed. Every long-running component
  (controller, sender, provisioner, monitor and the three provider workers)
  reports the clean revision, and one monitor cycle through its unit reported
  no alerts.
  2026-09-29, on the owner's authorization: `46d6e7a` (#96–#104, schema 35)
  replaced `adb8b37`, with the same manifest, backup and rehearsal evidence.
  The live units received the daemon-socket binding of #104. On 2026-09-30 the
  Hermes Hub plugin moved to the same release; `doctor` passed every check,
  including plugin compatibility, and all seven required components report
  the clean revision. Evidence level: release identity; live E2E pending.
- **Live E2E at `adb8b37` (2026-09-28, owner-authorized).** The actor
  baseline passed 15 of 15 checks, including the topic-wide `stop_route` that
  failed at `ea5af70`. `p0_p1_live` passed 5 of 6: caption-only document,
  album, FIFO admission during an active turn, exactly-once recovery across a
  Controller and Codex-worker restart, and the explicit 20 MB notice. The
  context and quota label check failed: the live Codex response carried a
  numeric context remainder but no quota window. The deployed Codex route uses
  a custom model provider, whose app-server supplies no rate-limit windows, and
  the Hub omits unknown windows (REQ-CMD-001). `/status` has no Codex quota
  either: multi-auth is not configured on the deployment, so no cached pool
  quota exists to show. The runner stops at the first failure, so the
  read-only status and account check did not run. The queue, the outbox and
  pending stops were empty before and after both runs.
- **Live E2E at `f764ab8` (2026-10-01, owner-authorized): `p0_p1_live` 7 of
  7.** The quota label now passes (#102), and so does the read-only `/status`
  and `/accounts` check (#109 replaced its stale expectation of a Codex
  account section, impossible since ADR 0047). An earlier run at `a0b27ff`
  passed 6 of 7 on that expectation; a rerun the same day timed out on a
  queue wait behind unrelated work (see silent queue waits below). The queue,
  outbox and pending stops were empty before and after.
- **Actor coverage.** The actor automates status, accounts, model menu,
  provider ping, Reply/forward/burst/stop routing, artifact delivery, the
  context contract and the restart-authorized `p0_p1_live` scenario. `/local`
  and `/return`, `/connect`, provisioning, project editing and the recovery
  drill remain owner-driven scenarios.

| Capability | Requirement | Scenario |
| --- | --- | --- |
| Routing baseline: topic switch, ordinary, Reply, forward, burst, stop | AC-F-002, AC-F-011 | Acceptance actor bounded baseline |
| Inbound materials and context/quota labels | REQ-UX-009, REQ-QUEUE-010, REQ-CMD-001 | Acceptance actor `p0_p1_live` in a maintenance window |
| Restart continuity and exactly-once processing | AC-F-005, AC-F-010 | Controlled restart during queued and active work |
| Summary-free Codex `/local` → `/return` | REQ-WRITER-006, REQ-WRITER-007 | Telegram → native CLI → Telegram on the same thread |
| Managed Codex profile continuity (schema 39) | REQ-SEC-001, ADR 0055/0072 | Exact start/resume/restart selection, approvals and scoped negative checks; local routes remain unsupported; global helper/admin isolation is not claimed |
| Saved-session `/connect` | REQ-CMD-008, REQ-WRITER-012, AC-F-013 | Topic, Hub-private and local-code entry paths |
| Accepted-turn activity and queue snapshots (schema 37) | REQ-QUEUE-012, REQ-QUEUE-013 | Queue blocker, long tool, approval resolution, restart and ambiguous delivery at the exact deployed revision |
| Hub-owner unknown-delivery recovery (schema 56) | REQ-QUEUE-005, ADR 0093 | Exact delivered-Hub-warning Reply, configured owner and numeric Hub callback origin, expiry/stale refusal, one FIFO release with unknown delivery retained, and no resend/provider replay |
| Preacceptance Codex approval observations (schema 40) | REQ-QUEUE-012, REQ-QUEUE-013 | Human wait before native acknowledgement, exact promotion, worker-epoch restart and preserved unknown sends |
| Durable root blockers (schema 35) | REQ-WRITER-008 | Blocked input, held job, owner decision |
| Exact Codex turn recovery (schema 34) | REQ-QUEUE-004 | Uncertain turn, read-only proof, continuation |
| Root concurrency, worktree lanes, Codex slots | REQ-QUEUE-002, REQ-QUEUE-003 | Three projects on independent roots |
| Codex preparation notification conservation | REQ-QUEUE-004, REQ-QUEUE-012 | Keep one exact turn active on root A while root B starts or resumes; preserve both finals, early/late human approvals, context and account quota observations, with no additional invocation or unrelated-worker restart |
| Project-group provisioning | REQ-ONBOARD-003, REQ-ONBOARD-006 | New project canary |
| Registered-project editing | REQ-PROJECT-EDIT-001..004 | Rename and relocation canary |
| Hub application recovery/handoff | REQ-OPS-012 | Bounded Hub-consistent restore; full-host/WSL drill externally owned, not claimed by handoff |
| Boot reconciliation of interrupted Codex work | REQ-OPS-005, ADR 0104 | Reboot during a fictional Codex turn: server starts at the first attempt, the job is settled once without replay |
| Boot start with queued Codex work | REQ-OPS-005, ADR 0105 | Same reboot with a fictional message queued behind the turn: server starts at the first attempt, the queued message then runs once |
| Unauthorized access and disclosure | REQ-SEC-006, AC-F-007, AC-NF-001 | Outsider-account negative checklist |

## Follow-ups found during execution

- Codex preparation notification overflow: the source filter is present at
  `5a1b12d608873b4660b758f43d0e9a5dac37d404`. The combined offline regression
  injects 3,600 foreign events across preparation/submission on two independent
  workers/roots, preserving both completions/outboxes, approvals and telemetry
  for start and exact resume. The old retention rule reproduces overflow.
  Publication/review and separately authorized deployed conservation/attribution
  remain required; the installed event source is unverified.
- Native notification attribution has an optional offline direct-socket fixture
  in `tests/test_codex_native_notification_origin.py`: two connections, local
  deterministic Responses, more than 1,024 events, exact completion and a
  subscribed positive control, without real auth/endpoints. Subscriptions survive
  starting another thread on the same connection; reuse without strict completed
  retirement permits this mechanism. Keep foreign filtering independently of
  cleanup; native mechanism evidence is not installed-source attribution.
  Transport/retirement gates and coordinated live acceptance remain separate.
- **Accepted-turn control loss:** Stages1–2 and schema49–51 prerequisites passed
  source publication; exact evidence is in the [runbook](CODEX_CONTROL_LOSS.md)
  and [next session](NEXT_DEVELOPMENT_SESSION.md). Offline native 129-pair/final
  and control-loss witnesses passed. Schema52 dormant authority is published at
  `f135872ca1dca205aaeabd5efa094774f7567710`; post-commit proof fix at
  `b8ebb7f3fb2f6b94230eff57e8d7de25af75522b`. Both passed canonical, independent
  reviews and seven hosted checks. Local-write prerequisite `cbe9564` passed
  canonical 2,753 tests, independent Astra/actual Opus reviews and seven checks.
  Lead owns `feat/codex-ingress-runtime` on that base: live/maintenance wiring
  and a native offline ingress witness are under final validation. Next: exact
  reviews/publication, then separately authorized live acceptance. Inspect all
  lane changes before cleanup. Incident closure stays open under [ADR 0064](../decisions/0064-codex-control-loss.md).
  No replay; [drain](WORKER_DRAIN_PREPARATION.md): source; native/live open.
- **Lane cleanup admission race:** a preflight root guard and post-Git recheck
  do not reserve maintenance during physical cleanup. Lead owns the existing
  follow-up: add a scoped maintenance reservation before extending cleanup,
  without holding SQLite locks across Git subprocesses. This is separate from
  the accepted-turn sender fence; no live cleanup is authorized here.
- The Codex daemon moved its shared socket into `/tmp/codex-daemon-UID`, which
  the Hub units' `PrivateTmp` hid (found 2026-09-29). Since about 2026-09-27
  the Codex worker ran on the stdio fallback, without companion approvals, and
  the monitor could not refresh the Codex model catalog. Fixed in the unit
  templates by binding that directory (#104) and applied to the live units
  with the `46d6e7a` deployment; the catalog refreshed the same day.
- Reliability plan packages B–E: owner decision 2026-09-27 — B, retiring
  multi-auth, moves into this plan as stage 3b; C, D and E are deferred and
  stay recorded in the reliability plan.
- Claude failure classification and native invocation evidence (PR #112):
  repository implementation is present under
  [ADR 0050](../decisions/0050-claude-native-invocation-evidence.md), with candidate
  `c5e130c` passing canonical publication checks (1,375 tests, 128 modules).
  Hosted checks and independent review passed at that exact candidate; it is
  merged in the integrated revision above, whose canonical checks cover
  1,488 tests in 135 modules. This is source evidence, not live acceptance.
  Human approvals, file tools, custody and CPA route acceptance remain open;
  native transfer is deferred under ADR 0067.
- `codex-worker@1` / `claude-worker@1` duplicate slot 1 of `worker@codex` /
  `worker@claude` (PR #80 review, item 5).
- Slot identity/bound duplication (PR #80, items 7–8): consolidated in `worker_identity.py`.
- Real-clock lease tests fail when the host suspends (R-018).
- Emergency stop: R-021 closed on 2026-09-28. The result and failure commits
  are the last stop check, so a stop recorded after the worker's final check
  cancels the job instead of colliding with its outbox row, and a stop
  completes however its covered work ends (ADR 0046).
- Parallel test runner (Codex review of #93, P3, fails closed): a module or
  class fixture that runs twice in one module run can make a set-up skip also
  count tests that already ran, so the gate fails although discovery passes.
- Product principle 10 and the capability matrix contradicted the Claude
  scaffold; resolved by withdrawing the gate (ADR 0045).
- Claude delivery now follows the finite editor matrix under ADR 0067.
- Response quota labels on a custom Codex model provider (found by
  `p0_p1_live` at `adb8b37`). Stage 3b did not close it: the deployment does
  not use multi-auth. `account/rateLimits/read` has no windows on this route,
  but the provider reports them in response headers, which the app-server
  forwards during the turn as `account/rateLimits/updated`. #102 uses those
  windows for the turn's response. Live-confirmed by `p0_p1_live` at
  `a0b27ff` and `f764ab8`. Closed.
- Out-of-band update and incident plane, owner decision 2026-09-30. **Planned,
  not implemented;** [ADR 0048](../decisions/0048-out-of-band-update-and-incident-plane.md) records it. Hub stays a passive observer: it
  keeps a bounded incident journal of alert episodes and reports version drift
  of the provider stack. Hermes reads that journal read-only and, without
  model inference, sends the owner a card per new episode: the quoted trigger,
  runbook options and their consequences from a per-alert catalogue. Model
  analysis starts only when the owner presses the card's button, which keeps
  maintenance rule 8. Stack updates go through a deterministic tool (stage,
  check, switch, rollback) that Hermes runs only on the owner's explicit
  command, as a separate unit, with a watchdog for Hermes' own updates. Stages:
  the tool and a private stack manifest; the drift check; Hermes integration;
  the watchdog.
- `configure-github.sh` required nonexistent check names (fixed in #82).
- Silent queue and execution waits: schema-37 repository implementation is
  under validation; [ADR 0051](../decisions/0051-accepted-turn-activity-and-queue-notices.md)
  records its scope and limits. Admission/handoff snapshots, accepted Codex
  activity, exact approval resolution and passive deadlines are implemented.
  Canonical validation and required independent review must bind the final
  candidate; source inspection and focused tests do not close live acceptance.
  Remaining work: active-work retry controls, approval before turn acceptance,
  broader provider/compatibility coverage, and separately authorized capacity
  and canary-root checks. No background inference or automatic replay is added.

- **Repeated notification/preparation failure and saved-payload retry:** source
  candidates and isolated native corpus are under review. The next trigger is
  exact-revision canonical/independent review of bounded transport consumption
  and schema-41 text-only notice-bound retry, then owner integration and a
  separately approved two-worker canary. Last verified published transport
  revision: `1a54af15d375992001579e328e8b31b5e1b9267d`; this is repository
  evidence only. Verify more than 1,024 foreign notifications and both results;
  two consecutive preparation failures must retain the original task/context
  through explicit retries, or visibly refuse when preparation replaced an
  existing thread without saving its effective context. Frozen fallback-context
  preservation and ordinary Reply historical context remain separate follow-ups.
  Restart alone does not close the item. Materials,
  safe unsubscribe, stdio buffering and exact deployed-source attribution remain
  open; no deployment or active-worker restart follows from this entry. See the
  [recovery procedure](QUEUE_RECOVERY.md#durable-dispositions) and
  [acceptance strategy](../testing/README.md).
  Independent Opus source review of retry head
  `fc1265286ab8b56b730cb371008ab9cc29d7a93b` completed. Its follow-up now
  protects failure publication when root resolution fails, derives Codex runtime
  from trusted configuration while retaining aliases, rechecks child selections
  and materials, and makes tickets update-immutable in migration 41.
  Astra reviewed the domain/transaction ownership and direct failure paths.
  Lease-crash and execution-crash regressions retain their distinct certainty;
  a real 65-source chain refuses at the ancestry bound without invocation.
  Final exact-head publication/review is pending. Explicit retries follow FIFO
  arrival order; they do not rewind the session. This source lane stacks on
  transport head `1a54af15`, separately from later transport/retirement/deadline
  siblings. Integration and live evidence remain open.

## Closure

Repeated Codex preparation overflow has source-level transport and saved-task
retry candidates, not deployment acceptance. The schema-41 text-only retry
candidate is published at `fc1265286ab8b56b730cb371008ab9cc29d7a93b`;
canonical publication validation passed, while required opposite-runtime review
and live gates remain open. It refuses thread-replacement retry ancestry that
lacks a frozen effective context. The stdio follow-up bounds both directions and
preserves accepted inbound frames at
`9a70840f362bd28f860c9bede44ecacefebd3307` (1,887 automated tests, canonical typing/privacy
and all seven hosted checks). Its actual Opus review found no blocker/high/medium,
but confirmed that immediate inbound sealing on writer failure could lose an
unread stdout tail. The response-channel follow-up below closes that source gap;
the older candidate alone is not full tail-conservation evidence.
The completed-socket retirement slice is in progress on that base: strict
single-use proof, publish-before-close, exact-client cache removal, optional
telemetry deadlines and cache-only queued catalogs passed focused checks and
architectural review. Eight offline native/observer cases passed with Codex
0.159.2, including surviving-peer operation, fresh metadata preparation under
over 1,024 foreign stream events and exact stored resume. Final publication and
required Claude review remain separate gates. The first Opus review requested
full idle-restoration/catalog context and explicit reconnect tradeoffs; follow-up
also guards queued clients against unrelated foreground poller cleanup.
Closeout requires a separately
authorized two-worker canary with more than 1,024 foreign notifications, both
results saved and two successive preparation failures retaining the original
task through explicit notice-bound retries. Restart alone does not close this
item. Absolute preparation/metadata deadlines, client-event
byte bounds, material retry and exact deployed-source attribution remain open.
See [queue recovery](QUEUE_RECOVERY.md) and the
[acceptance strategy](../testing/README.md).

### Completed-socket slice ownership and extraction

Owner: lead agent / Hub maintainer. Source lane
`fix/codex-successful-unsubscribe` owns this bounded slice, despite its historical
branch name; it performs connection retirement without an unsubscribe RPC.
Base/last canonical verified revision is
`9a70840f362bd28f860c9bede44ecacefebd3307` on `fix/codex-stdio-backpressure`.
The native notification test dependency comes from the independently reviewed
source corpus at `dc289f816cb6f83ae36641f89af857aa75cefd1e`, with a shorter
disposable socket path and explicit final phase for exact stored-output assertions.
After integration, recheck tracked/staged/untracked lane state before any removal.
Next trigger: exact clean publication, required Claude review, then an explicitly
authorized integration and live canary. No deployment acceptance is claimed.

HubState owns transactions, workers/Controller invocation and caches, transports cleanup.
`codex_connection_completion` owns exact completion proof;
`codex_result_lifecycle` owns optional context/quota and survived cleanup/report
failures; `inline_codex_execution` owns legacy inline invocation and its completion
journal. External execution retains checkpoint/publication/retirement order and
the reviewed 207-line exception in `hotspots.json`. Extraction review reopens at
stage 3 or a new lifecycle/transaction/invocation branch.
Failure before publication retains existing certainty/recovery rules; cleanup
after publication cannot cause productive replay. Stdio retirement awaits a
durable owned-process exclusion barrier and is outside this slice.

### RPC deadline follow-up ownership

Owner: lead agent / Hub maintainer. Source lane `fix/codex-rpc-deadlines`
owns fixed per-RPC response deadlines, with base/last verified source revision
`3b40ae80d8bc34f2ae4105d10b6c75085d6e43c6` (1,915 commit-gate tests; canonical
publication and opposite-runtime review are separate gates). Ownership remains
unchanged. The protocol client adds no retry authority, schema, shared preparation
budget or inference. Reviewed bounds are 120 seconds for responses, 20 for quiet
and 300 for turn submission, preserving caller deadlines.

Next trigger: exact clean publication and independent review, then integrated
regression and the separately authorized canary. After integration, inspect
tracked/staged/untracked lane state before changing or removing the worktree.
See [RPC recovery procedures](QUEUE_RECOVERY.md#codex-rpc-response-deadlines) and
the [testing guide](../testing/README.md). Native/live acceptance remains open;
legacy inline uncertainty, event-byte budgets and a durable owned-process
barrier including idle stdio restoration remain separate work.

### Stdio response-channel follow-up ownership

Owner: lead agent / Hub maintainer. Lane `fix/codex-stdio-tail-conservation` is
based on clean `ebd92469f0701c70539ce95a70bcbbd445868d62`, the independently
reviewed RPC-deadline candidate (1,926 canonical tests, typing/privacy and seven
hosted checks). This lane does not include the sibling schema-41 saved-task retry
candidate; integration must verify both together. Work is in progress: focused
synthetic regressions pass, while exact clean publication and opposite-runtime
review remain separate gates. No deployment or live acceptance is claimed.

Transport owns first cause, bounded FIFO and pipe cleanup; client owns submission,
accepted identity and visible completion. `codex_response_drain` owns deadlines,
notices and fault-time proof. State/worker ownership is unchanged. Astra closed
quiet fault detection, accepted-turn matching and partial retention, with no
blocker/high/medium or new hotspot exception.

Next trigger: exact clean publication/review, integrated regressions, then the
separately authorized two-worker canary above. Include approval before final
under a broken stdio response channel and verify the saved result carries the
fixed Hub notice without a grant or another invocation. Inspect tracked, staged
and untracked lane state after integration before any worktree change/removal.
See [queue recovery](QUEUE_RECOVERY.md) for the 20-second observed-fault drain
and its late-tail limits. Traceback retention and descendant-held pipe cleanup
remain open; restart is still temporary recovery, not incident closure.

The plan closes when stages 0–3 are merged into `main`, the hotspot ratchet
runs in the canonical gate, and the owner has either completed or explicitly
re-scoped every backlog item. Record the closing revision here.

Claude live tools retain the scoped installation/human gates under
[ADR 0072](../decisions/0072-trusted-personal-installation.md), amending ADR 0052.
