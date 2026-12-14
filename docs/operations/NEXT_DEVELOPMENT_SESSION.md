# Next session: integrate stop fixes, then Claude developer workflow

## Model-free nightly release selection

The approved [nightly selection design](../decisions/0123-model-free-nightly-release-selection.md)
extends the prepared-plan executor present at `d7c17f5`. The Hub publisher and planner,
an expiring handoff, and the archive runner's sealed toolchain and morning readback require
joint qualification. Exercise interruption, monitor overlap, rollback and successful re-pin on
the isolated stand before enabling the schedule. Close after one real backup-bound install
with independent observation and a confirmed archive check.

## Next: checks of models in use (ADR 0120 layer C, 2026-12-02)

Layer B (route-checked Codex and Antigravity menus, launch check, hourly
discovery, "new" highlight when the route starts serving a model) is in source.
Next slice, as the owner decided: `models check` reports the menu difference
from the last accepted state and exits nonzero on breakage; `--live` runs one
minimal turn only per distinct model and level of an open session, on explicit
invocation only. Every other model is checked by the first real turn of a
session that opens with it: a definite refusal marks it not working on the
current stack fingerprint (hidden until the fingerprint changes), a success
marks it working, and timeouts, limits or outages mark nothing. For Claude,
prefer the newest model per family not rejected on the current fingerprint.

## Next: Telegram decision for uncertain Claude work (2026-11-17)

Stabilization order agreed with the owner: (1) host-turn subagent fix —
released; (2) quiet, short Russian notices — merged under
[ADR 0106](../decisions/0106-quiet-short-russian-notices.md); (3) one-tap
owner decision for an uncertain job — **next**; then a passive quota gate, an
offline corpus of sanitized Claude streams, and an investigation of
`claude_correction_unconfirmed`.

Step 3 scope, after a GPT Astra consult (approve with amendments):

- Buttons **«Проверить и продолжить»** and **«Закрыть без повтора»** on a Hub-bot
  reply to the uncertainty notice, for non-Codex jobs that are `indeterminate`
  without terminal evidence or resolution. Codex stays on its existing
  terminal-evidence `retry` and read-only reconciliation; exhausted
  reconciliation is not proof that the turn stopped.
- One tap is acceptable with exact binding: the configured owner, a Hub-authored
  message equal to the recorded prompt message, the job, and a server-side
  snapshot of session and generation taken when the prompt was prepared.
  Recheck everything in one immediate transaction. Removing the keyboard is
  best effort only.
- Record the exact choice immutably (actor, source, job, prompt message,
  chat/thread, checked snapshot, continuation job) in the same transaction as
  the `acknowledged` resolution. `runtime_events` is not such a ledger, so this
  probably needs an additive schema migration with a compatible rollback.
- Both buttons can lead to new work in the root, so the prompt is offered only
  with proof that the previous executor ended: a confirmed process exit, or an
  equivalent check of the owned process group, native writer and session lock.
  A recovery after restart is not safe by default.
- «Проверить и продолжить» atomically adds the resolution, one inspection-first
  job in the same session, its continuation record and the held queue tail.
  It must serialize with `/new`, local CLI return, stop and dispatch. A
  repeated press returns the decision already taken, without new effects.
- An artifact switch that is off by default is recommended for rollout and a
  fast way to disable the buttons; enabling it is the owner's decision.
- When the buttons ship, the uncertainty notice's action changes from the local
  `indeterminate-resolve` command to the buttons.

Step 3 state: implemented offline under
[ADR 0107](../decisions/0107-telegram-decision-for-uncertain-claude-work.md)
(schema 57). The owner enabled it on 2026-11-17: 0.11.22 ships the switch off
and is the rollback target of 0.11.23, which turns it on. Next trigger:
deployment of 0.11.23 with that rollback, then Telegram acceptance of both
buttons.
Recovered and non-Claude uncertainty keep the local command.

## Current goal and order

Active functional increment: bounded durable Claude corrections under
[ADR 0083](../decisions/0083-durable-claude-corrections.md), based on reviewed
characterization `237386f`. Owner/sole writer: primary development agent;
lane `feat/claude-corrections-010-f702`, based on the retained 0.9.1 consumer.
State: bounded implementation, failure-focused tests and independent native
source review complete at `99f0416`; final integration/publication gates belong
to the owning pull request. Installed acceptance remains pending. Next trigger:
separately scoped deployment with compatible rollback, then real Telegram
correction/stop/recovery acceptance. Extensions follow this increment. Inspect tracked/staged/untracked
state after integration before cleanup. Functional closure remains open.

Previous prerequisite: Claude streamed input. Its first step was
the bounded [native protocol characterization](../testing/CLAUDE_STREAM_INPUT.md)
on integrated source `f50073e`; owner/writer: primary development agent, source
lane `feat/claude-steer`. This does not enable steering or extensions. Next
trigger: verify native receipt/result ordering and source gates, then implement
durable correction ownership and the late-input FIFO boundary before live
acceptance. Inspect tracked/staged/untracked state before any lane cleanup.
Closure is limited to characterization; the functional increment remains open.
Historical developer-toolchain checkpoints below retain their original source
context; current deployment acceptance evidence is private operational state.

The bounded minimal Claude developer goal is **complete (100/100)**. Verified
source closure: `2f6fa35309dd76c840d3135c9eb7a84e6baed97b` (reviewed documentation
publication), on the integrated developer/recovery source. The source follow-up
`bfa08b66014e66683be115e8037c55f930f54e86` adds confined linked-worktree Git support.
This is not completion of full Claude/Codex parity or every stabilization item.
Owner and sole source writer: primary development agent / Hub maintainer.

Bounded ordinary-root acceptance established a useful edit/test/local-Git cycle,
human Bash Allow and Deny, exact native resume/history, pending-permission stop,
same-root queue release and delivered results. Saved-result recovery was an
isolated installed-runtime drill, not an injected production crash. Exact
runtime identities and live receipts remain private. The later linked-worktree
patch passed source and isolated launch checks; a productive task on that layout
remains separate acceptance. These limits survive the historical goal closure.

Previous source increment: explicit temporary Bash consent and immediate
permission-card settlement, under [ADR 0077](../decisions/0077-temporary-claude-bash-consent.md).
Published as `16694c3` after exact-source canonical/CI and native Opus 5.5/high
review of `78ec260`. Deployment and real callback acceptance remain separately scoped.
After merge inspect tracked, staged and untracked lane state before any cleanup.

Current active owner-requested goal: useful developer tools/Git, then bounded
text-only model consultations, under [ADR 0078](../decisions/0078-claude-developer-tools-and-consultations.md)
and the [toolchain runbook](CLAUDE_DEVELOPER_TOOLS.md). Published source `8e43d16`,
merged as `801385a`; canonical checks, hosted CI and Opus 5.5/high review passed.
Sole writer/owner: primary development agent / Hub maintainer. Source lane
`feat/claude-developer-toolchain`; source publication is complete, installed
functional acceptance is open (**80/100**). Published foreground follow-up
`3fb8439` keeps commands in the foreground and adds environment orientation;
published long-wait follow-up `c7fdc92` caps total human-wait credit under
[ADR 0079](../decisions/0079-long-human-permission-waits.md).
The next bounded fix recognizes native foreground Bash heartbeats without
treating their own tool reference as an agent child. Owner: primary development
agent. Base: integrated `c7fdc92`; lane `fix/claude-foreground-heartbeat`.
Next trigger: exact-head Opus/canonical/hosted gates, then scoped installation
and the remaining actual hooked-commit/consultation/permission acceptance.
Inspect tracked/staged/untracked state after merge and installed acceptance.
Source, installation and live evidence remain distinct. Do not close the goal
until the actual edit-test-build-commit-consult cycle is observed. Review the
lane's tracked/staged/untracked state after merge and installed acceptance.

Then follow the accepted order:

1. Same-turn steer and extensions.
2. Local CLI transfer and images.
3. Claude personal project chat.
4. Five simultaneous independent execution scopes, using the existing capacity
   and worker foundation; never five writers on one root.

Owner requests of 2026-11-18, taken up after the 0.11.24 deployment, in order:

1. Topic status panel, which the owner calls "informers": the interim
   substitute for Telegram widgets in groups, per the
   [plan](TOPIC_PANEL_IMPLEMENTATION_PLAN.ru.md) and its
   [checks](TOPIC_PANEL_ACCEPTANCE.ru.md). The owner declined forwarding
   reasoning summaries and a separate silence ping; the panel is where the owner
   sees at a glance whether work is fine, whether there is recent activity and
   when to intervene. It ships default-off; enabling it and live acceptance
   stay with the owner. First delivery, by owner choice on 2026-11-20: read-only
   with one owner «Обновить» button ([ADR 0110](../decisions/0110-read-only-topic-status-panel.md),
   [REQ-UX-010](../product/IDENTITY_AND_INTERACTION.md)); later deliveries add
   pages, Stop, pin and the model selector.
2. Reliability at scale (owner, 2026-11-20), right after the first panel
   delivery: repeat for Codex the reliability work recently done for Claude
   (diagnose every recent indeterminate, interrupted or unconfirmed Codex turn
   from durable evidence, fix the causes, keep diagnostic shapes), then run
   large-scale automated testing of both providers (long turns, mid-turn input,
   stop and restart races, delivery faults, concurrent topics) and fix what the
   tests find. Findings and fixes follow the usual test-first and review rules;
   live probes stay interactive and bounded (ADR 0121).
3. Unconfirmed-delivery notice: offer the owner a Telegram decision in plain
   Russian instead of a local command, tracked in
   [owner-step defects](OWNER_STEP_DEFECTS.md).
4. Fresh-session handoff: implemented in source as REQ-CTX-009 and
   [ADR 0114](../decisions/0114-one-tap-new-session-with-handoff.md) after an
   Astra consult. Release, enabling `session_handoff` and owner live acceptance
   remain; see the [stabilization plan](STABILIZATION_PLAN.md). Defect found on
   0.11.46: the card of an answer whose turn had taken in a confirmed follow-up
   was refused as stale. Source fix in
   [ADR 0114, 2026-12-08 amendment](../decisions/0114-one-tap-new-session-with-handoff.md#amendment-2026-12-08-input-absorbed-into-the-source-turn-is-not-later-input):
   only follow-ups proven absorbed into that turn, without comparing clocks,
   are exempt; a separate later turn, a foreign parent or session, an unconfirmed
   or ambiguous follow-up and any other turn's steer still close the card.
   Released as 0.11.47; installation waits for the owner's request.
5. One verified update path for provider CLIs (owner, 2026-11-20), after the
   reliability work: store each native CLI build once per digest outside the
   sealed Hub release, keep a small atomic "active selection" record with the
   previous choice, promote a candidate only after digest and model-free
   protocol checks (plan/promote/rollback/status with receipts and exit codes),
   declare CLI compatibility per Hub release, keep deployment independent of
   caches, and let the owner's host update tool call this command as one step.
   Supersedes the update part of ADR 0048 through a new ADR; the backup and
   monitor read the selection record. Code may be written early; installation
   waits for a verified host backup. Claude part implemented in source
   ([ADR 0113](../decisions/0113-claude-cli-store-and-nightly-promotion.md),
   owner's standing authorization for nightly promotion). All four CLIs
   proposed in [ADR 0129](../decisions/0129-provider-cli-stores-and-nightly-promotion.md)
   (owner's authorizations of 2026-12-13). Order: Claude's open store items
   (the gate baseline, reverse resume, capture and bounded restore are in
   source; the [joint cold restore](STABILIZATION_PLAN.md) remains), the core, OpenCode, Codex, then Antigravity once
   characterized; each store
   is activated separately on the owner's request, after nightly store support
   with a new kit and the release → Codex switch → rollback chain. Hub
   monitor drift reporting is a later step.

### Fixed progress checkpoints for this goal

Historical minimal-goal weights are closed: source/review 25, developer/offline
15, recovery safeguards 15, installation/convergence 20, bounded acceptance 20,
closure 5: **100/100**. This denominator measures that finite goal only.
The temporary-Bash source increment is published. The active expansion uses fixed
weights: diagnosis 15, usable toolchain/Git plus source publication 45, consultation
plus source publication 20, installed acceptance 20. No source-only result earns
the installed 20 points. Preparation and repeated checks add no credit.
Report earned points, next checkpoint and actual blocker. Preparation, elapsed
time and repeated checks add no credit. Source publication is not live acceptance.

### Closure

The minimal developer goal is closed with the limitations above. Broader
stabilization and later parity increments remain open. Historical next triggers
below do not reopen the completed minimal goal or authorize live changes.


## Current execution: trusted installation

Follow [P1–P7 and fixed checkpoint reporting](STABILIZATION_PLAN.md#trusted-installation-execution)
under [ADR 0072](../decisions/0072-trusted-personal-installation.md).
This section supersedes older next triggers. Historical "no live authorization"
statements describe their own increments; they neither grant nor revoke current
scope. Check actual valid owner grants before effects.
P1 is the precise normative amendment; P2 is a finite existing-check/gap pass,
not another global custody inventory. Preserve source evidence and useful controls.
The first editor closes on one ordinary root; three roots are separate core work.
Hermes retains native independence, project participation and reciprocal repair.
Live candidate/schema/rollback/consumer identities belong in private handoff;
verify them rather than inferring installation from these historical source notes.

The following chronology is retained evidence, not a queue of instructions.

Source-release checkpoint: [0.8.0](RELEASE_0_8_0.md), following published 0.7.1.
It supersedes historical pending source-integration checkpoints for the included
stack; activation, live acceptance and the independent updater remain open.

Maintenance-release checkpoint: [0.7.1](STABILIZATION_RELEASE_0_7_1.md).
Its packaging gates are separate from provider activation and the later stack.

Status: native Claude and schema-37 visibility merged; human approval boundary in progress.
Date: 2026-10-11 (editor-first scope under ADR 0067).
Current priority: [Claude project reading/editing](../decisions/0067-claude-editor-first.md).
This supersedes every older parity/native-transfer/image next trigger below.
Finish the bounded [editor matrix](CLAUDE_LEAD_REVIEW_PLAN.ru.md#конечная-матрица-первого-этапа).
Native local/return, saved-session connect, images and full Claude parity are
deferred until a new owner-triggered extension. Existing safety gates and other
goal milestones remain. Hub roles stay retired; source work remains sole-writer.
Decision owner: repository owner. Integration owner: primary development agent.
Current source increment: the pinned offline native editor fixture passes
Write Allow, exact resume with previous visible history, a fresh Deny for Write
to the same file, Read, Edit Allow and another fresh Edit Deny. Four distinct
fictional receipts precede changes; both native turns complete successfully.
See the exact source/environment in
[recorded native editor evidence](../testing/CLAUDE_NATIVE_EDITOR.md#recorded-offline-evidence).
This is not installed custody, human Telegram provenance or CPA billing proof.
Finish review/source gates for this bounded increment, then assess existing-host
applicability and prepare separately authorized live acceptance. Do not restore
deferred parity or treat direct hook tests as native evidence.

Independent operations follow-up: the passive incident journal/catalogue slice
is source-published at `c41f52c`; [journal checkpoint](INCIDENT_JOURNAL.md#source-checkpoint).
The default-off [Hermes notices/dismiss candidate](HERMES_INCIDENT_NOTICES.md)
uses lane `feat/hermes-incident-cards` on that base. Finish exact-source review
and publication; live activation, Analyze, stack drift and updates stay open.
This does not replace the bounded Claude editor priority or reactivate roles.

Last verified integrated revision: `3750ccfb0f8eb98333f9219f3a697d6328890d04`.
The stop/native/visibility stack passed exact-candidate independent reviews;
the merged revision passed canonical validation (1,488 tests in 135 modules,
no typing errors), hosted Python 3.11/3.12/3.13 validation and CodeQL.
This is repository evidence; deployment and live acceptance remain separate.
The protected file-tool candidate now has a pinned tlive extension, native hook,
schema-38 receipt journal and worker-owned socket/namespace wiring; see
[ADR 0052](../decisions/0052-protected-claude-file-permissions.md) and the
[candidate runbook](CLAUDE_FILE_PERMISSIONS.md). Text-only remains the default.
The authority-isolation source candidate at
`6a848c7a326b35e4c3ea552339e8c5c3d7beba53` passed canonical validation
(1,613 tests in 149 modules), independent review and hosted checks, including
both required real namespace scenarios. It is included in the 0.8 source stack;
that historical evidence does not establish current deployment.
Current trigger: [ADR 0072](../decisions/0072-trusted-personal-installation.md) and
the [finite installation checklist](CLAUDE_CUSTODY.md). The global UID/VM study is
stopped; scoped installed/native/human checks remain. Preserve the
adversarial corpus and mandatory CI checks, and reuse completed mount, peer,
runtime and receipt controls. Then separately authorize and verify the
native/Telegram human approval boundary described in the
[Claude plan](CLAUDE_LEAD_REVIEW_PLAN.ru.md#следующая-граница-разрешений), then
continue the bounded Claude editor and remaining visibility work. Do not enable tools
from a CLI flag or an unqualified tlive `allow` alone.
The current owner instruction caps helpers at GPT-6 Sol with reasoning `high`, using standard service without priority.

Current control-loss continuation: Stage 1 is published at
`fe7bb51ffa8dc491a33c624614dcff57ab40208d`; schema48 Stage 2 is published at
`b9822a797572ee6edab0d3b3c515516e38a68148`, unmerged, with canonical 2,581 tests
in 233 modules, Pyright zero errors, independent Astra/actual Opus sign-off and
seven exact-revision hosted checks. Its actual native offline control-loss
witness passed; none of this is deployment evidence. Do not repeat completed
publication gates after an interrupted agent turn.
Stage3's schema49 fenced group-poll ledger and pure freshness/grace policy are
published at `7af0204a117e2b1a23c0a364f44249c12de14fa4`, with canonical
2,628 tests in 237 modules, Pyright zero errors and seven hosted checks.
Schema50 immutable admission/accepted-target ingress provenance is published at
`4727241b3906c27ab4556cd4abd8eb6157e0c4f6`; its exact-revision gates are recorded
below. Schema51 durable continuity/episodes are published at
`506f3bf765ae477bc1945c6317214a3d86fcec6c`.
Automatic precautions are not activated. The accepted one-progress policy is
recorded in [ADR 0064's amendment](../decisions/0064-codex-control-loss.md#2026-10-09-amendment-one-unknown-progress-delivery).
The transaction-local prerequisite is published at
`cf7f967ef134a983c6cd39b37612dc3d1536f21e`, with canonical 2,695 tests in
243 modules, independent Astra/actual Opus review and seven hosted checks.
Do not repeat those gates on the unchanged revision. Schema52 authority is
published at `f135872ca1dca205aaeabd5efa094774f7567710`, post-commit proof fix at
`b8ebb7f3fb2f6b94230eff57e8d7de25af75522b`, and local-write prerequisite at
`cbe9564af90365cc87e23834a45968826eac8946`. Their canonical/independent/hosted
gates passed. The runtime observer, independent maintenance and historical
cause notices are published at `c52ab719c1a5c4a671b18dc50e69b3af764d7477`,
with canonical 2,787 tests in 250 modules, Pyright zero, independent Astra/actual
Opus review and seven exact-head hosted checks. The actual offline native
ingress witness passed. Do not repeat completed publication gates. Next: separately
authorized channel-loss acceptance; no service change follows from source gates.
Use immutable job-ingress sidecars and fresh-acceptance target rows; do not infer
authority from legacy jobs or observer labels. Retry children bind their current
Reply ingress; mixed/unknown provenance must not batch or steer into a proven
target. Late precautions share the existing three-read budget and permanent
fence without synthetic stop receipts. Stop binding must never move the next
late-read deadline backward. Queue/control clauses now have one owning module,
[section 22](../product/DURABLE_QUEUE_AND_CONTROL.md); their IDs are retained.
The remaining Claude/operations goal stays open. See
[control-loss acceptance](CODEX_CONTROL_LOSS.md) and the
[stabilization plan](STABILIZATION_PLAN.md). No live activation is authorized.

Current Claude source slice: the offline native Messages corpus now validates
the complete request against a fixed fictional capsule, replacement system text
and independently constructed native scaffolds, instead of only model/tools/effort.
Test-first substitutions, strict JSON/headers and global one-POST controls are in
`tests.test_claude_native_request_contract`; the explicit pinned native matrix is
documented in the [testing guide](../testing/README.md#optional-offline-native-claude-transport).
The corpus is published at `f190318af06751683036ff50bf81487b59f207c4`,
with canonical 2,805 tests in 251 modules, zero typing errors, independent
Astra/actual Opus review and seven exact-head hosted checks. Do not repeat its
publication gates on the unchanged revision.
The test-only integration at `cad8e8d8732bfb52aadb45e15d783785af4da84a`
joins the exact pipe witness prerequisite at
`cc976f6828554104b7326770f1e3a67b6e2de6ef`, retaining its shared process owner,
namespace CI coverage and failure tests. Its canonical 2,828 tests in 254 modules,
zero typing errors, independent Astra/actual Opus reviews and seven hosted checks
passed. Do not repeat completed publication gates on the unchanged revision.
The next in-process test-only seam is the raw HTTP request envelope and one-use
semantic fixture owner in `tests.claude_native_pipe_contract`. It binds the host
capsule to an independently prepared expected prompt, preserves duplicate header
and JSON evidence, and returns only prepared fake bytes after validation. The
production digest gate remains unchanged. It is published at
`496a719707a5b02557e659e77facf6a481f2a4da`; canonical 2,848 tests in 255 modules,
types, independent Astra/actual Opus review and seven hosted checks passed.
The test-only raw pipe exchange extraction (PR #176) is published at
`851714b5005553906b29c771fcd095de133f776b`: canonical 2,855 tests/256 modules,
Pyright zero, static/privacy/history, Astra/actual Opus 5.5/high and all seven
exact-head hosted checks passed. Do not repeat them on unchanged source. The owner withdrew
Hub-managed lead/advisor roles under [ADR 0065](../decisions/0065-retire-hub-lead-advisor.md).
Do not start the combined native/pipe witness, productive advisor transport,
material/workflow binding or role transfer. Preserve existing candidates/tests;
shared namespace, native CLI, cleanup and error-classification fixes retain their
independent value. Ordinary provider custody and native/Telegram acceptance
remain open. The reduced goal is recorded in the
[stabilization plan](STABILIZATION_PLAN.md#revised-delivery-scope).

Standalone Claude image preparation has a published test-only pinned
[native image/resume corpus](../testing/CLAUDE_NATIVE_IMAGES.md) at
`6e88caede24351e30991cb4059f47cd42aab03ef`; its canonical and hosted gates passed.
Do not repeat them on unchanged source. The standalone production opt-in now has
a source candidate under [ADR 0066](../decisions/0066-verified-claude-image-input.md),
including processed-image receipts and schema-53 recovery of original material
notices, published at `25866e1d95e47dc7323f17bdafd04e4f7f20f2ad` with canonical,
independent Astra/Gemini fallback review and seven exact-head hosted checks.
Actual Opus review was unavailable on quota; no Opus approval is claimed.
Image enablement/acceptance is deferred by ADR 0067; preserve this source evidence.
Do not enable images from a success marker or grant Read to supply paths. Native
compatibility establishes no subscription, human approval, custody or deployment
acceptance. Text-only remains the default; Hub roles remain retired.

The standalone test-only candidate is the pinned
[model/effort continuation corpus](../testing/CLAUDE_NATIVE_SELECTION.md).
Published at `1613936d03624435a7097571c12f09479e536d38`, it checks named emitted settings and exact synthetic dialogue, including native
scaffold reencoding; it does not expand the configured catalog or establish
entitlement/effective effort. Its PR owns exact publication evidence. Remaining
human approvals and route acceptance stay open; local/return and saved-session connect are deferred.
The [test-only controlling-PTY prerequisite](../testing/CLAUDE_NATIVE_LOCAL.md)
is published at `913caf0dff3eaa6c6566189d631f35e12f6abc96`; its PR owns hosted
evidence. It changes no runtime or lease; production Claude transfer remains
refused. The first disposable interactive-resume investigation did not reach a
Messages POST or save the expected new pair. The standalone test-only strict
saved-dialogue oracle now has a source candidate in `tests.claude_saved_dialogue`;
its synthetic tests do not prove native chain compatibility, startup or transfer.
Interactive startup and the three-phase witness are deferred by ADR 0067.
Do not resume them automatically. Preserve their evidence; the next Claude
trigger is the bounded project-file permission and custody acceptance.

The Codex compatibility candidate now refuses unsupported active permission
profiles reported by `thread/start` or `thread/resume` before productive
`turn/start`, with a bounded durable queue notice. Absent/null profiles remain
compatible; this guard cannot detect a profile already lost during resume or
later control-plane changes.
Next implement narrowly explicit managed-profile support; profile ID and
`extends` alone cannot establish equivalent or stricter permissions. Keep
custody and native/Telegram acceptance open; this refusal is not profile support.
The optional [offline native profile corpus](../testing/README.md#optional-offline-native-codex-profile-rehearsal)
now makes the access-denial and legacy-override experiments reproducible with
fictional fixtures. Current native metadata exposes profile selection and
allowlisting, but not the managed profile definition. Resolve trustworthy effective
policy evidence before enabling profile support; meanwhile continue the remaining
repository lifecycle work below. This corpus is not a Hub implementation or live
acceptance result.

## Objective and authority

Deliver the bounded [Claude editor matrix](CLAUDE_LEAD_REVIEW_PLAN.ru.md#конечная-матрица-первого-этапа)
and eliminate silent queue, approval and execution waits. Text-only is not the
accepted editor result. Full Claude parity is no longer its completion gate. Track remaining maintenance and live debt
in the [stabilization plan](STABILIZATION_PLAN.md); do not repeat completed stages.

The owner authorized repository implementation, offline tests and delegated
work. The primary development agent may merge ready PRs under the standing
[review and merge policy](../../AGENTS.md#review-merge-and-scope), without asking
for each PR. Routine upkeep, including deployment of a released revision with a
rehearsed rollback, service restarts and merged-branch deletion, follows
[ADR 0087](../decisions/0087-autonomous-project-upkeep.md) without a request.
Credentials, backup restores and the other steps it reserves still require the
owner. Prepare concrete checks/artifacts before requesting those. Private handoff claims
are pointers to recheck, never facts to copy into Git.

The owner accepted initial no-progress thresholds of **300 seconds** for an
ordinary active turn and **1,200 seconds** for an active tool/build. Both must be
configurable. They trigger notices only; they never approve, stop, unlock or replay.

## Start safely

1. Follow the complete read order in [AGENTS.md](../../AGENTS.md), including
   the private profile and handoff. Read all normative modules before contract or
   trust-boundary changes, then the [Claude plan](CLAUDE_LEAD_REVIEW_PLAN.ru.md),
   [status](../status/PROJECT_STATUS.md), relevant ADRs and owning code/tests.
2. Inspect HEAD, dirty files, worktrees, hooks, dependencies, hotspots and open
   work. Preserve other agents' checkouts and the pending update-tool branch.
   Locate the continuation worktree through the private handoff; verify its
   existence, branch and diff. Never switch a shared checkout. Long-lived
   worktrees belong outside temporary directories and record their owner,
   purpose, base revision and post-merge review point privately.
3. Resume the owner's goal explicitly in the new session. Do not mark it complete
   after a plan, a prototype or offline tests alone. Report unsupported capabilities
   honestly; ask only decisions that change the result. Hub roles are retired;
   subscription mode and deferred scoring scope are already recorded.
4. Complete package A against current official Claude documentation and passive
   installed-CLI version/capabilities. Verify human approval hosting, exact resume,
   stop and existing authority custody for the first file-editor delivery.
   Native transfer, saved-session discovery and images are not next tasks.
   Separate documented capability, adapter tests and authorized live evidence.
5. Reconcile deferred capacity and canary-root questions with bounded read-only
   inspection if needed. Use a schema-compatible read-only path; never initialize
   or migrate production state from a newer development checkout. Report necessary
   values privately; do not change capacity, bindings or another project's work.

## Development team

Primary: the newest GPT Astra (`gpt-6.2-astra` on 2026-11-21), effort `high`. It owns architecture, normative contracts,
security decisions, integration, exact-revision evidence and owner communication.
Helpers: at most the newest GPT Sol (`gpt-6.2-sol` on 2026-11-21), effort `high`, with standard service and no priority, under the current owner instruction.
Supply self-contained bounded tasks and required sources. Use an interface that
can enforce the service tier; the CLI supports explicit `service_tier=default`
and disabled fast mode. Verify model availability; never silently substitute. Official reference:
[Codex subagents](https://developers.openai.com/codex/subagents).

Use at most three concurrent helpers with four total session slots. The owner's
Sol/service-tier restriction takes precedence over the ordinary Gemini-helper preference here.
Each helper gets an owner, allowed files, base revision, tests and exit criteria.
Never delegate private profiles, credentials or deployment inventories.

| Helper lane | Initial read-only task | Implementation after lead design |
| --- | --- | --- |
| Claude runtime | Official capability matrix; adapter/session/model seams; failure taxonomy | Native stream adapter, models/effort, exact identities, partial/result checkpoints, provider fixtures |
| Task visibility | Admission, FIFO/root capacity, approvals, progress, retry, stop, sender ownership | Durable transitions/notices and passive no-progress detection behind the agreed state API |
| Acceptance | Existing fault tests, migrations, replay/stop certainty, regressions | Adversarial fixtures, restart/ambiguity tests and integration checks |

Use helpers for bounded read-only investigation/review when needed; do not
automatically start all lanes. Root remains the sole writer. The integration
owner defines state API, transaction ownership and invocation boundaries;
parallel writing and recursive delegation are outside this goal. Sol checks
supplement, but do not replace, independent review of Codex-authored
lifecycle/security changes. The
owner selects the reviewer by the author's active model: the newest **Opus/high**
for Codex or other non-Claude authors, the newest **GPT Sol/high** for Claude
authors and the newest **GPT Astra/high** for exceptionally important
Claude-authored changes. The owning
[source-review runbook](CLAUDE_SOURCE_REVIEW.md) defines exact routing, the
standing Gemini fallback when Opus is unavailable, and author verification.
This supersedes all older paired-review and fallback next triggers
in this chronology: do not invoke Argon for review. Never substitute another
model version or use synthetic availability probes. Record the actual reviewer,
candidate and verified findings/fixes in the PR. An unavailable or incomplete
answer does not waive review; preserve the candidate and report the failure.
Review is read-only in a separate clean candidate checkout,
and does not grant permission to run unrelated live tests or deployment.

## Ordered packages

### 1. Contracts and failing behavioral tests

Define visibility in the owning [persistence module](../product/PERSISTENCE_AND_RECOVERY.md),
approval boundaries in [control/security](../product/ACCOUNTS_CONTROL_AND_SECURITY.md),
and any changed [interaction](../product/IDENTITY_AND_INTERACTION.md). Update only
reviewed affected section digests and record consequential durable choices in an
ADR. This plan is not another normative contract.

Write failure tests before router changes. Document hotspot architecture review
and extraction decisions. Preserve one owner per SQLite transaction and import
direction. Reuse Controller, workers, SQLite queue/outbox and admission seams;
no separate broker, database or general orchestrator.

### 2. Visible and safe task lifecycle

Implement all six owner requirements through durable state:

- Approval immediately prepares a source-topic notice naming what stopped, the
  required permission and how the human allows, denies or stops. Hub/Hermes
  cannot approve; retain Codex/tlive or an accepted native human host. Unsupported
  approval modes explicitly deny instead of waiting forever.
- Meaningful provider events are separate from worker heartbeat and Telegram
  typing. Active tools/builds use the longer configured threshold. Notify once
  on transition; recovery re-arms the detector. No monitor inference.
- Distinguish accepted, queued, executing, approval-waiting and unknown outcome.
  Explain slot/global capacity/FIFO/root blockers, identify the owner topic by
  numeric identity and provide next actions. Acceptance is not invocation.
- A retry attached to an active turn says it joins existing work and neither
  restarts it nor removes the root lock. Distinguish the existing reply-bound
  inspection-first continuation after proven terminal failure. Unsupported
  retries fail visibly.
- `/stop` states numeric-topic scope, queued cancellations, pending/confirmed
  interruption, held work and remaining tasks in other topics. A stop request
  or successful interrupt RPC is not terminality proof.
- Persist transitions, episode identity, notices, retry deadlines and receipts.
  Never duplicate execution. Bot API has no general exactly-once send key:
  ambiguous acceptance must be handled explicitly, without blind resend or a
  false guarantee that database deduplication prevents duplicate messages.

A timeout never releases the root. Confirm the exact turn terminal before
release; unknown stop/outcome retains exclusion and explains reconciliation.
Never automatically repeat old user work. Cover applicable compatibility paths
or reject unsupported configurations visibly.

The schema-37 slice now has queue admission/handoff snapshots and accepted Codex
activity wired to the existing sender; see
[ADR 0051](../decisions/0051-accepted-turn-activity-and-queue-notices.md). Do not
restart that implementation as a new task. Its exact-revision publication
validation and independent reviews are complete. The
[notice-bound active-work retry candidate](../decisions/0054-notice-bound-work-retry-reports.md)
has offline implementation; complete its publication/review gates separately.
Address remaining retry surfaces,
approval before native turn acceptance and explicitly scoped visibility for
other execution paths next.

### 3. Claude runtime and human authority

Finish the finite editor matrix in the [Claude plan](CLAUDE_LEAD_REVIEW_PLAN.ru.md):
Read/Glob/Grep/Write/Edit through the existing isolated worker/permission host,
exact Hub-owned identity/root, visible results/waits/errors, stop and recovery.
Retain configured model/effort without claiming entitlement/effective effort.
First prove actual native Write/Edit requires fresh exact human permission;
manual settings and mocked receipts are insufficient. Assess applicability of
the existing custody before proposing installation. If that requires a general
launcher, platform migration or broader infrastructure, report a concrete blocker
for an owner decision instead of adding another automatic prerequisite.
Do not start shell/tests/build/Git, native transfer, saved-session connect,
image enablement or full parity. Those require a later owner-triggered extension.

CLI documents `--permission-prompt-tool` and `--permission-prompts host|none`;
these are candidates, not a validated Hub approval host. Investigate tlive's
Claude `PermissionRequest` support and writer isolation before enabling tools.
Codex's approval-only marker does not establish the Claude equivalent. Restrict
tools/MCP/hooks/plugins/skills/children technically; missing host, restart,
timeout and ambiguity deny safely.

Keep CPA route preflight; separately prove the subscription/no-paid-fallback
route. Never extract OAuth credentials or infer SDK subscription authorization
from CLI login. Quota/provider terminal rejection and unknown outcome receive
different classifications; neither permits automatic replay. Persist native
identity before invocation wherever supported.

### 4. Independent outcome journal and maintenance

Keep the minimal outcome/usage journal under REQ-EVAL-010 independent of roles:
exact result, human decision/correction, observed time/usage and explicit unknowns.
Use existing diagnostic and assessment foundations; do not add a review scheduler,
advisor transport or role lifecycle. Scoring, judges, learned allocation and
parallel writers remain outside this goal.

Address directly supporting debt: Claude failure classification, duplicated slot
identity and lifecycle/dispatcher seams. Continue Hermes incident/update-plane,
off-machine restore and release 0.8 work in their existing plans after checking
ownership/priority. Review candidate dependencies before integrating shared
foundations; advisor-only stacks are not automatic release prerequisites. Do not
delete or close branches/PRs as a side effect of the scope decision.
Use the [checked dependency inventory](RETAINED_PROVIDER_DEPENDENCIES.md):
in-scope observation/control candidates inherit advisor ancestors. Retaining
dormant code/CI or splitting those changes requires an explicit integration
choice and exact-candidate checks. Do not mix the pending update-tool PR or host
migration into this feature branch.

### 5. Verification, independent review and separate live acceptance

Offline scenarios: unhandled/unreachable approval, hung tool, long productive
build, retry active work, another-topic queue/root owner, `/stop`, restart while
blocked, unknown interruption, permission/session/root mismatch, partial/completed
Claude output, quota rejection, delivery ambiguity, stale callbacks, duplicate
inputs and zero inference from passive monitoring. Use injected clocks and fake
structured providers. Test Codex/other-provider regressions, standalone Claude
editor boundaries and additive migration backup/rollback. Retired role scenarios are no
longer release acceptance requirements.

Follow the [testing guide](../testing/README.md): focused iteration, history/privacy
before every commit, pre-commit hook, canonical gate on the publication revision,
required hosted checks and independent exact-revision review. Never bypass hooks
or publish a red suite. Open focused PRs and merge under the standing
[review and merge policy](../../AGENTS.md#review-merge-and-scope).
Offline tests do not establish deployed Telegram behavior or a subscription route.

Prepare bounded live scenarios with exact candidate/rollback revisions, commands,
temporary root/topic, provider calls, expected effects and cleanup before asking
permission. Request provider acceptance, any restart and deployment separately.
Update private handoff whenever plan, pending decisions or deployment state changes.

## Exact Telegram control provenance and continuity

Source owner: Hub maintainer; sole writer. Schema50 source at clean
`4727241b3906c27ab4556cd4abd8eb6157e0c4f6`, lane
`feat/codex-telegram-provenance`, passed canonical 2,654 tests in 239 modules,
Pyright zero, privacy/history, independent Astra and actual Claude Opus 5.5/high
reviews and all seven exact-head hosted checks. It retains fresh immutable
admission/acceptance provenance and first-input/control fences; no automatic
precaution is enabled. Source integration and live acceptance remain separate.

Schema51 in lane `feat/codex-ingress-episodes` is published at
`506f3bf765ae477bc1945c6317214a3d86fcec6c`, with canonical 2,683 tests in 242
modules, Pyright zero, independent Astra/actual Opus reviews and seven hosted
checks. No deployment or channel-loss acceptance follows from those gates.
Root owns the next neutral transaction prerequisite in lane
`feat/codex-ingress-control-gates`, based on that revision; Astra reviewed its
bounded extraction and stop-schedule design. Next trigger: complete its exact
source gates, then design explicit ingress-cause authority inside the shared
send fence. Ignored single-progress uncertainty needs no new stop episode or
consent writer. The three-cycle budget, root uncertainty and no-replay policy
remain unchanged. Closure is open
until live/maintenance integration and separately authorized channel-loss
acceptance pass; neither restart nor this storage prerequisite is acceptance.
Inspect tracked, staged and untracked lane state before any post-merge cleanup.

## Current evidence and source pointers

The schema-36 stop/control-delivery slice passed canonical checks and independent
review at the revision above; see
[ADR 0049](../decisions/0049-task-visibility-and-stop-certainty.md). The native Claude slice adds identity preparation, bounded streaming and
saved-result recovery; canonical and hosted gates passed at `c5e130c`, while
exact-candidate independent review and merged-revision validation are complete.
See [ADR 0050](../decisions/0050-claude-native-invocation-evidence.md). Queue snapshots and accepted Codex activity are present in the schema-37
baseline. Its publication gates and independent review are complete; active retry,
approval before acceptance and editor deployment acceptance remain open; full Claude parity is deferred.
No deployment or live acceptance follows from these repository checks.

First-pass pointers to recheck, not final design:

- `external_runtime.py` / `claude_stream.py`: bounded native stream, image opt-in;
  `claude_catalog.py`: configured model/effort catalog and exact-session selection;
  `local_transfer.py`: no Claude resume branch.
- `codex_appserver.py`: shared approvals wait for the companion; fallback declines.
  Add source-topic visibility while preserving human approval ownership.
- `external_worker.py`: the reproduced uncertainty-release gap is addressed by
  the stop-certainty slice; exact terminal proof remains mandatory.
- `state_provider_jobs.py`, `root_blockers.py`, `execution_journal.py`,
  `outbox_sender.py`, `controller_admission.py`: root/FIFO/lease/notice seams.

## Closure

Open. Close the Claude milestone against the bounded editor matrix, with
exact-revision evidence, independent review and separately authorized live
acceptance. Other goal milestones retain their own criteria. Deferred Claude
features must not become new editor gates without an owner decision.
Update the matrix and next trigger as evidence changes. Owner-facing reports
use the [fixed current-goal checkpoints](#fixed-progress-checkpoints-for-this-goal)
and concrete completed/open milestones, separate from acceptance evidence and
automatic scoring.

### Owned Claude stop certainty follow-up

Historical source record: incorporated in the published `a982ae9` integration;
its exact-candidate review/publication receipts are referenced by the private
handoff. The old source-validation next triggers below are superseded by that
checkpoint. Installed and human acceptance remain open under the current goal.

Source lane `fix/claude-stop-certainty-20261024`, base `17e4d9b`; owner: Hub
maintainer, sole writer. A local Claude interruption currently loses the owned
process cleanup evidence and can retain an indeterminate job and pending stop,
blocking later work. The candidate carries exact-session termination evidence
only after process and sandbox cleanup, and consumes it only with a covering
owner stop. State retains cancellation/stop transaction ownership; generic or
unmatched interruption and failed cleanup remain uncertain, without replay.
The first native attempt remains uncertain: process exit alone cannot prove
that the CLI saved a resumable conversation. Existing-session stop tests must
also execute the later job with the same resume binding.

Focused regressions cover process cleanup, exact-session/stop matching, root
release and failure preservation. Canonical publication and independent Claude
review are pending. Next: those exact-source gates, separately authorized
deployment, then human Edit/Deny, stop and exact-session restart acceptance.
Existing uncertain jobs are preserved; this candidate is not a retrospective
resolution of their outcome. Inspect tracked, staged and untracked lane state
after owner integration before cleanup. Live acceptance remains open.

### Claude stop/error precedence follow-up

Historical source record: incorporated in the published `a982ae9` integration,
including `74babf0`'s retained unterminated evidence/cleanup fix. Exact-candidate
source receipts are referenced by the private handoff. The former local-validation
state and source next trigger below are historical, not outstanding publication
work. Installed and human acceptance remain open under the current goal.

Owner: Hub maintainer, sole writer; source lane
`fix/claude-stop-timeout-certainty-20261025`, base `17c3040e`. Paired source review
identified early stop and stream-error precedence races. Real owned-CLI/worker
regressions reproduce retained root exclusion before native launch, discarded
completed output, and contradictory stream or persistence failures masked by a
covering stop. The candidate fixes these paths and preserves unconfirmed help
process cleanup as uncertainty, even if temporary-directory cleanup also fails.
A second paired review exposed the remaining drain/stop race: a stop must drain
bounded final bytes after owned cleanup, validate complete terminal records and
retain completion before the worker applies stop precedence. The same terminal
validator serves incremental and final parsing. Contradictions and exit conflicts
retain uncertainty; interrupted partial lines alone do not prove completion.
First native attempts without a validated terminal outcome still retain exclusion
and are never replayed. Drain or reap timeout is also uncertainty: a stop flag
cannot establish EOF or validate unobserved buffered output. Regressions retain
root exclusion for an escaped pipe holder and an interrupted reap before drain.
Complete JSON tails without a final newline still undergo session/policy/terminal
validation. Discarding an incomplete fragment requires this adapter's actual
SIGKILL and that exact signal exit; a late stop cannot hide an earlier crash.
Help-directory cleanup failure also remains uncertain independently of reap.

State: local implementation under validation, not deployed or accepted. Next
trigger: focused regressions, Opus review and exact publication
gates, then a separately authorized installed acceptance scope. Existing live
acceptance remains open; do not replay earlier calls to test the new source.
Inspect the lane after owner integration before cleanup.
