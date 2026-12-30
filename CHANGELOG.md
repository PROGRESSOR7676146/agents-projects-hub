# Changelog

All notable changes are documented here. The format follows Keep a Changelog,
and releases use semantic versioning while the public API is still evolving.

## [Unreleased]

## [0.11.88] - 2026-12-30

- Remove the buttons and reply instructions from a closed Antigravity question.
  Hub keeps the question visible and ignores late answers even if the edit fails.
- Support 14 Gemini model and effort combinations for opt-in interactive ACP
  turns and preserve Antigravity file input across Telegram transports.
- Show one Codex HTTP 429 retry warning per quiet episode.
- Support reversible embedded Claude version changes during attended upgrades
  and supervised four-bot chat switching on schema 69.

## [0.11.87] - 2026-12-30

- Stop ending live Claude turns after automatic compaction. Hub now skips
  messages that the Claude CLI writes to itself, whatever their wording, and
  still verifies the session, input receipts and the final result. Corrections
  wait while the CLI summarizes the conversation, then go out in order.
  Schema 69 is unchanged.

## [0.11.86] - 2026-12-29

- Keep independent topic queues moving after a verified interruption and
  update the original decision card without starting a second job.
- Offer delivery choices on queue reminders and accept ordered Claude
  corrections with individual receipts. Migrate schemas 67, 68 and 69 in
  one transaction when upgrading from 66. Use 0.11.85 for runtime rollback.
- Show session cards in configured personal chats. Limit typing requests
  to a single attempt and back off on failure so answers can leave sooner.
- Verify the recovery guide before publication and retain evidence for
  the exact release. Keep provider registrations and personal chat settings.

## [0.11.85] - 2026-12-29

- Provide the restricted schema-69 rollback for the attended upgrade from
  schema 66. Preserve confirmed delivery choices, serial Claude inputs,
  personal panels and interruption decisions. Keep uncertain projects on
  hold and leave decision-card edits to the install release.
- Accept at most one new Claude correction per launch. Retain the original
  single-copy recovery action for new warnings. Disable new artifact loss
  declarations and receipt-based file deletion.

## [0.11.84] - 2026-12-28

- Keep a long Claude turn running when the CLI verifies automatic context
  compaction on resume or after a tool result. A private summary cannot
  confirm input or replace the final response.
- Explain blocked Codex connections in the chat. Check the confirmation
  deadline and the selected session again before activation. An old button
  cannot replace a changed session. Schema 66 is unchanged.

## [0.11.83] - 2026-12-26

- Keep the opening of an interrupted Claude answer when the CLI proves it
  continued the same turn. Show distinct fragments together and a complete
  restart only once. Accept strictly validated native lifecycle timestamps.
- Explain failed Antigravity print turns in direct chats using fixed reasons
  without private details or automatic retries.
- Recheck the Telegram delivery queue between typing requests so a ready
  answer waits for at most one activity refresh. Schema 66 is unchanged.

## [0.11.82] - 2026-12-25

- Stop silently losing a first topic message that arrives while `/connect`
  finishes. When Hub detects the conflict, it does not pass the message to
  the connected session. A failed write keeps the refusal in the running
  Controller, including for forwarded messages. Inline delivery can retry
  a saved warning without rerunning the request. Schema 66 is unchanged.

## [0.11.81] - 2026-12-25

- Save fixed context labels when Claude emits an unverified synthetic user
  event. The private job detail keeps the preceding event kind, the
  image-note match and counts, never text, identifiers or tool names.
  Such events are still refused. Schema 66 is unchanged.

## [0.11.80] - 2026-12-25

- Keep accepted Codex turns attached during short SQLite write contention
  at visible item and completion checkpoints. Never replay the model call.
- Report an ambiguous remaining archive hold as unknown and alert the
  observer. Preserve the recorded decision and the block on new installs.

## [0.11.79] - 2026-12-25

- Keep installers blocked after an attended personal chat switch until an
  independent observer and the archive verify the same held decision.
  Recheck snapshots and polling before release. Schema 66 is unchanged.
  Activation still requires a qualified supervisor and archive adapter.

## [0.11.78] - 2026-12-24

- Include the 0.11.77 candidate changes below. Record the exact historical
  size review after two plan edits merged. Preserve all content checks and
  the current document limit. The runtime lock includes Pillow.

## [0.11.77] - 2026-12-24

This candidate stopped before publication. Use 0.11.78 for schema 66.

- On schema 66, optionally answer native Gemini questions in Telegram and
  send corrections within a running turn. Both features require local opt-in.
- Fit large Claude images within the request budget and return from a local
  Claude host session without a summary request.

- Let the owner's project direct chat run alongside independent topic worktrees.
  General and the direct chat still take turns in the main checkout.
- Recover saved Claude answers after a worker lease expires. Show remaining
  context in `/status` when Claude reports it for the latest turn.
- Preserve an absent extra Antigravity worker template through upgrade and
  rollback on single-worker installations.
- Add checks for isolated Codex CLI switches and a local inspection step for
  interrupted service recovery. Both procedures require separate activation.

## [0.11.76] - 2026-12-22

- Diagnose queue write failures and qualify inactive Codex CLI versions locally.
- Keep private provider workspaces across sessions when explicitly configured.
  Personal chats remain off by default.
- Antigravity project turns can report progress, read verified PNG, JPEG, PDF
  and XLSX files, run with separate slots and return from a local CLI without
  a summary call. Installation requires a schema-66 rollback reader.

## [0.11.75] - 2026-12-22

- Schema-66 rollback for Antigravity. Retain document records and files,
  report unsupported input, and disable artifact cleanup and loss declarations.

## [0.11.74] - 2026-12-22

- Guide Codex to ask for clarification in Telegram on new and resumed
  turns. Owners can choose a suggested answer or write their own. Tool
  approvals stay separate.
- Show both pending questions and approvals in the private status widget
  when Codex is waiting for both.

## [0.11.73] - 2026-12-21

- Keep a Codex worker available after a verified owner stop. Allow a fresh
  installation offer after a reconciled refusal before any changes, preserving
  the original fences. Reject bot-authored requests before preparation.
- Add optional independent recovery for interrupted same-schema upgrades.
  Enabling it requires a separately qualified installer and archive runner.
- Keep a saved reply when Telegram rejects its forum topic and offer the
  requesting owner a private text copy. Reopening the topic resumes delivery.

## [0.11.72] - 2026-12-21

- Separate schema-65 rollback for unavailable topics. Preserves parked
  deliveries and private claims without sending copies or deleting artifacts.

## [0.11.71] - 2026-12-21

- Keep compatible follow-ups together during a busy turn. Distinguish queued
  messages, confirmed steering and a blocking Codex question.
- Suggest the destination agent's previous model and effort on handoff and
  offer alternatives from its fresh local catalog.
- Require a new attended baseline and qualified nightly kit. Verify returns
  in both worker directions and preserve custom Claude retention privately.

## [0.11.70] - 2026-12-21

- Verify a returned worker configuration before preparing the next attended
  release. Keep the previous reservation spent and record both failure stages
  when automatic recovery cannot finish.

## [0.11.69] - 2026-12-20

- Reserve a worker change only after admission checks pass. Busy work
  during preflight leaves the source available. An interrupted reservation
  blocks reuse. Supervisors must adopt the new archive evidence arguments.

## [0.11.68] - 2026-12-20

- Keep Claude transcripts in Hub host session directories instead of
  deleting them after 30 days, unless the directory sets its own period.
- Change worker capacity only through a fresh attended deployment window
  that can be returned without restoring a backup.

## [0.11.67] - 2026-12-19

- Hold Telegram polling at process startup during attended maintenance
  while the archive owner verifies running service identities.
- Allow an explicit local, private summary for the first job after moving
  an idle topic to a separate worktree. The previous release can still
  read the worktrees. It ignores the optional summary.

## [0.11.66] - 2026-12-19

- Send compatible text to a running full-profile Codex socket turn with
  exact turn checks and conservative handling of uncertain replies.
- Opt selected projects into separate Git worktrees for numeric topics.
  Topic renames keep the same branch. Existing native sessions stay in
  place unless explicitly rotated. Qualify a compatible rollback reader
  before enabling creation. The first upgrade requires attendance.

## [0.11.65] - 2026-12-19

- Restore the nightly compatibility profile omitted from 0.11.64. The first
  switch to configuration epoch 3 still requires an attended installation
  with the listener stopped. Qualify a matching kit before nightly updates.

## [0.11.64] - 2026-12-19

- Nightly selection can verify the historical backup of an accepted migration
  when the next update keeps the current schema (ADR 0117).
- A one-use Hub button in the requesting topic replaces typed installation
  commands. Owners can press it when convenient. Hub rechecks the release
  and plan at that point. Existing topic pins stay narrow. The new supervisor integration
  requires an attended bootstrap and separate local qualification (ADR 0135).

## [0.11.63] - 2026-12-18

- Claude receives the Telegram interaction contract through
  `--append-system-prompt` on every start and resume instead of inside the user
  turn, so a resumed session keeps the full rules. A Claude CLI without that
  option refuses the turn (ADR 0013). Older sessions may also retain the
  rules in their history. New Claude turns preserve the prior contract
  checkpoint so a rollback can supply the full rules on resume.

## [0.11.62] - 2026-12-18

- The deployer admits a schema migration that keeps independent topic routing.
  The installed, rollback and candidate runtimes must all report `topic-reader`.
  Every other routing change in a migration is still refused (ADR 0137).
- Install over 0.11.59 with attendance and the 0.11.60 rollback. Same
  application code and epochs as 0.11.61.

## [0.11.61] - 2026-12-18

- Recover missing parts of a saved answer in its original Telegram topic.
  Safe failures retry within limits. An uncertain send requires the owner's
  single explicit request for a marked copy. Keep original receipts and
  resume the queue only for the matching recovery (ADR 0136).
- The first upgrade from schema 63 requires attendance, the schema-64 archive
  reader and the 0.11.60 rollback artifact. Never reopen schema 64 with 0.11.59.

## [0.11.60] - 2026-12-18

- Rollback for 0.11.61 on schema 64. Keeps existing recovery evidence and
  completed queue releases. Late receipts cannot replay a fenced suffix.
  No new topic recovery sends, loss declarations or receipt-bound file cleanup.

## [0.11.59] - 2026-12-17

- An opt-in Hub control lets the owner request one prepared update without a
  second confirmation or a provider turn. Requires an independently supervised
  installation adapter. The command stays off by default.
- First install with attendance on schema 63, then configure the owner topic
  through `hub_deploy reconfigure`. The deployer checks runtime support before
  changing the route or carrying it forward. Use matching deployment tools.

## [0.11.58] - 2026-12-16

- `/agent`, `/model` and «Передать» now affect only the current topic. Other
  topics keep their sessions and settings. New topics start on Codex. Hub still
  allows only one Hub writer per project and root. Use a `topic-reader` deployer
  for the first attended update on schema 63.

## [0.11.57] - 2026-12-15

- One executor now serves the whole project. Each topic keeps its own history.
  Replies quote the original author without switching agents. If old topics
  disagree, choose the project executor explicitly with `/agent`.
- On an eligible handoff card, choosing another agent switches the project and
  starts one fresh session with just this topic’s summary. No second agent runs.
- First entry requires an attended update on schema 63 with a `project-reader`
  deployer. Finish open handoff replies and paired closeouts before switching.
  This release starts a new compatibility baseline, not a scheduled upgrade.

## [0.11.56] - 2026-12-15

- This bridge finishes previously accepted two-agent handoffs but refuses new
  paired choices, including old buttons. Single-session handoff is unchanged.
- Deployment and recovery check the actual rollback reader and retained work
  before a legacy controller can misroute a custom reply or strand a closeout.
  Use the matching deploy scripts, including `hub_handoff_compat.py`.

## [0.11.55] - 2026-12-15

- The nightly executor now waits up to 120 seconds for a slow monitor start without
  spending the rollback reserve during the forward switch. The separate wait for an
  already running monitor is unchanged.
- Repeating recovery after an uncertain restoration no longer stops services that
  may already be back up. The window stays open for inspection instead of replaying
  the attempt. Both fixes require a newly qualified execution kit.

## [0.11.54] - 2026-12-14

- After a satellite agent answers, the owner can choose which agent continues in a new
  session. Hub waits for the other agent’s confirmed, delivered closeout before starting
  the chosen agent. This uses the existing opt-in handoff setting (ADR 0114).
- During a cold restore, `claude-restore --as-baseline` can start a new rollback history
  at the verified Claude CLI build. Older builds are not rollback targets in this mode.
  Ordinary restore is unchanged (ADR 0130).

## [0.11.53] - 2026-12-14

- Establish a new schema-63 compatibility baseline for nightly Hub updates after the Claude
  store and deployment changes in 0.11.52. Entry requires an attended install; later unattended
  updates require a newly qualified kit and a matching release. No migration or activation.
- Include the required Claude restore module in the nightly kit assembly instructions.

## [0.11.52] - 2026-12-14

- Claude CLI store (not yet active on any installation): `hub_deploy claude-capture` takes a
  consistent archive slice under the deploy lock, and the owner-reserved `claude-restore` puts
  a capture back before Hub starts, without running services, with a rollback boundary that never
  reaches past what the capture proves (ADR 0130).
- Store gating follows ADR 0129: a failed CLI is quarantined only against the predecessor it was
  measured with, and inconclusive gates record nothing. Damaged quarantine records keep refusing
  but no longer let pruning delete a build; `claude-status` lists them.
- Claude deploy checks gate the worker configuration that actually runs, and a rollback after a
  schema change checks the release it returns to.
- An agent's answer may carry choice buttons directly above its letter line (ADR 0112).
- The passive Codex restart check reports a listener moved aside and back during its read.

## [0.11.51] - 2026-12-12

- Pressing «Свой вариант» on a reply or handoff card asks for text without starting a model.
  For a handoff, the next plain-text reply opens the new session with the saved answer,
  numbered options and the owner's text (ADRs 0097 and 0114).
- Manual deployments can check an external archive consumer and hold further changes until
  the consumer confirms the observed release (ADR 0127).
- A new offline tool generates and verifies the rollback source for an attended schema migration
  and checks the separately published pair (ADR 0128). This release stays on schema 63.
- Start a new nightly compatibility class. An attended baseline and a newly qualified toolchain
  are required; this release does not enable unattended migrations.

## [0.11.50] - 2026-12-11

- A per-topic standing policy (schema 63, ADR 0126), off by default and set only with the local
  `delivery-policy` command, lets an unknown saved final answer stop blocking later work and
  session controls in that topic. The answer stays unknown and is never resent; a separate notice
  says work continues and offers the private copy.
- `agents-projects-hub-wsl-pause drain` now refuses with a structured result (exit 2, Hub untouched)
  when the resume timer cannot be armed, instead of ending in a traceback (ADR 0125).

## [0.11.49] - 2026-12-10

- Schema-63 rollback artifact for 0.11.50. Same code as 0.11.48 plus the additive schema-63
  migration (per-topic delivery policy tables, no policy code). New document-loss declarations
  and receipt-bound spool cleanup are off in this artifact; agent mail stays on. A 62 -> 63
  deploy of 0.11.50 names this release as its rollback. State schema 63.

## [0.11.48] - 2026-12-09

- Reply choice buttons are numbered and always end with «Свой вариант» (ADR 0097, 2026-12-09
  amendment). Agents offer 2–5 options; Hub numbers them and adds the custom choice.
- Handoff continuation options follow the same rule: one to five options, numbered, ending with
  «Свой вариант». Its press stays in the current session, which asks for the details and offers a
  fresh handoff, instead of opening a new session (ADR 0114, same amendment date).

## [0.11.47] - 2026-12-09

- The one-tap fresh-session handoff card no longer goes stale when the answer's own
  turn had already taken in a confirmed follow-up (ADR 0114, 2026-12-08 amendment).
  Only follow-ups proven absorbed into that turn, decided from durable evidence and
  not from clocks, are exempt; a separate later turn, a foreign parent or session, an
  unconfirmed or ambiguous follow-up and any other turn's steer still close the card.

## [0.11.46] - 2026-12-08

- The installed `agents-projects-hub-wsl-pause` command drains Hub for a host
  restart, resumes it after cancellation and verifies it after boot (ADR 0125).
  A scheduler can invoke it with the user runtime directory unset.

## [0.11.45] - 2026-12-05

- Model menus learn from real turns (ADR 0124). The current and default model come first, then
  models that recently completed a turn, then unverified ones; a model the provider refused in
  the last seven days goes last with a ⚠️ mark and the provider's own sentence under the menu.
  Nothing is hidden or blocked, and no extra request is made. A Claude model refusal now quotes
  the provider's reason, for example "Usage credits are required for this model."

## [0.11.44] - 2026-12-05

- Model menus show one model per full-width button, so long names that differ only at the end
  (Lite, Preview, Tiered) are no longer cut off; back, refresh and forward share one row.
  Labels write versions with a dot ("Claude Opus 5.5", not "Claude Opus 5 5") and Claude names
  always put the family first ("Claude Opus 4.6", not "Claude 4.6 Opus"); two models whose
  labels would read the same show their exact IDs.

## [0.11.43] - 2026-12-04

- An opt-in evening timer prepares an expiring plan for the newest stable Hub release
  on main. It requires exact publishing evidence and rehearses a compatible rollback
  before the external backup runner can admit the switch.

## [0.11.42] - 2026-12-04

- Model menus list every model the provider serves (ADR 0122). With a route, Antigravity offers
  every exact model ID the account's route serves, grouped by level, and launches it through AGY's
  exact selector, so families such as Gemini 4 Neon, Carbon and Hydrogen work without proxy
  aliases; existing sessions keep their model and level. Claude lists every Anthropic model on the
  route, newest per family first, and Codex reads every page of its model list.

- Telegram document uploads get a time budget that grows with the file size (60 s minimum,
  150 s at most) instead of a fixed minute, and the final-delivery lease is extended for the
  upload, so a large image on a slow uplink no longer ends as an unknown delivery.

## [0.11.41] - 2026-12-03

- `hub_deploy reconfigure` can set, change or remove `catalog_route_environment` of a Codex or
  Antigravity agent on an accepted window; every other agent field and the agent list stay
  outside reconfigure.
- Codex and Antigravity model menus can follow what the loopback route actually serves
  (`catalog_route_environment`, ADR 0120): models the route does not serve leave the menu, return
  when it serves them again, and new served models appear on their own. An Antigravity turn with
  a model the route does not serve is refused before start with a pointer to `/model`, and an
  unserved default model raises a warning. Antigravity `xhigh` is now a level, not a separate
  model, and the stale built-in Antigravity model list is gone. Model lists and the route are
  reread hourly while the Hub is in use and every 12 hours when idle (a failed read waits the same
  interval), and a model the route starts serving is marked new in the selector.
- When Claude's provider refuses the first request of a turn with any HTTP error, before any model
  output, the turn now fails with a short notice instead of an unknown outcome that paused the
  project. A model that needs usage credits or does not exist points to `/model`. A refusal
  after any model output stays uncertain, and so does an Antigravity model refusal, which does
  not show which request failed.
- Progress notes keep up to one Telegram message instead of 600 characters; a longer note is
  cut at a word boundary with a visible mark.
- When Telegram refuses the current `/widget` card, Hub tries once to tell the owner in plain
  words instead of stopping silently. Telegram's exact "widgets not allowed" refusal is named in
  the notice and the runtime event.

## [0.11.40] - 2026-12-01

- Select a project with `/widget` in the owner's private Hub chat to follow its current turn in
  one pinned Telegram widget and open its result. Requires the external sender and numeric Hub
  bot identity. State schema 62 adds widget bindings and delivery evidence.
- Open the topic provider's models from project controls.
- Keep reply choices when the Hub appends attachment notices.
- Let an in-flight scheduled monitor finish before nightly service stops (also in 0.11.38).
- A 61 -> 62 deploy names 0.11.39 as its rollback release.

## [0.11.39] - 2026-12-01

- Schema-62 rollback artifact for 0.11.40. Same code as 0.11.38 plus the
  additive schema-62 migration (private widget tables, no widget). New
  document-loss declarations and receipt-bound spool cleanup are off in this
  artifact; agent mail stays on. A 61 -> 62 deploy of 0.11.40 names this
  release as its rollback. State schema 62.

## [0.11.38] - 2026-12-01

- Stop the monitor timer and let an active monitor finish before stopping Hub
  services for a nightly update. If work arrives or the wait reaches the
  recovery reserve, leave application services running. State schema stays at 61.

## [0.11.37] - 2026-11-29

- Prepare and verify a same-schema nightly deployment against the exact Hub
  inputs archived by the current backup run (ADR 0117).
- Run the release switch in a maintenance window with time reserved for recovery.
  An independent observer verifies the result and pins the release manifest and
  SQLite snapshot. Rollback keeps live SQLite writes. State schema 61 is unchanged.

## [0.11.36] - 2026-11-27

- Restore Telegram decision buttons for eligible interrupted Claude turns by
  carrying the Hub bot identity into the Claude worker config. Uncertainty
  notices explain the pause and keep recovery commands out of Telegram.

- Report a proven Claude permission refusal directly in the topic and
  recognize resize notes from verified image reads. Unproven cancellations
  still pause the project.
- Preserve Codex permission observations received during turn preparation.
- Explain which Telegram delivery hold blocks `/new` and report SQLite
  contention when saving Telegram receipts. State schema 61 is unchanged.

## [0.11.35] - 2026-11-27

- In a Codex topic, the original handoff card still works after changing
  the model or effort with `/model`. The saved answer and optional choice
  become the first input of the empty session opened by the selection.
  The card is single-use, survives a restart, and expires after other
  input, a manual `/new`, or a provider switch. State schema 61 is unchanged.

## [0.11.34] - 2026-11-26

- Provide a distinct release for the first Claude CLI store deployment
  (ADR 0113). Both releases support state schema 61, and the previous
  release retains its embedded CLI for rollback.
- Record direct Codex continuation through the Telegram handoff button.

## [0.11.33] - 2026-11-26

- Day deploys only on the owner's request (ADR 0115, amends ADR 0087 rule 3):
  other ready releases wait for the installation's scheduled deploy window,
  and for the owner's request until that unattended entry exists.
- Local no-tlive mode (ADR 0116), off until an installation sets
  `"tlive_enabled": false`, which loads only with the Codex `full` profile and
  no confined Claude permission profile. Hermes is then the only recovery
  channel; `hub_deploy reconfigure` may change the key.
- The monitor reads recovery evidence fail-closed: only an explicit healthy
  result counts, and an enabled recovery plane is always evaluated.

## [0.11.32] - 2026-11-25

- One-tap new session with handoff (ADR 0114), off until an installation sets
  `session_handoff`. An agent that recommends a fresh session ends its answer
  with `[[handoff]]` or `[[handoff: A | B]]`; the Hub bot then shows «Новая
  сессия с handoff» and «▶ <option>». One owner press archives that session,
  opens the next one and gives it the answer and the chosen option as its first
  message, in one transaction. Stale, repeated and mid-work presses are refused.
- Claude CLI store and nightly promotion (ADR 0113, owner's standing
  authorization). For the `host` profile, `hub_deploy` can keep each Claude CLI
  build once per digest outside releases behind one `current` pointer.
  `claude-promote` admits a host-installed build only when it matches the
  publisher manifest, promotes the newest build that is one day old and passes
  the release's model-free gate, and restores the previous build when the
  post-switch check fails. `claude-status` and `claude-rollback` complete the
  interface for the host update tool. Off until an installation names
  `claude_store`.

## [0.11.31] - 2026-11-24

- Install target for the agent mail release, with the same code as 0.11.30,
  its schema-61-compatible rollback. Agent mail, owner document-loss
  declarations and the receipt-bound spool cleanup are on in this artifact;
  mail stays off until the owner configures `agent_mail` routes.

## [0.11.30] - 2026-11-24

- Agent mail between topics (ADR 0112, schema 61, off by default). With
  owner-configured `agent_mail` routes, an agent ends its answer with
  `[[letter: <address> | <file>]]` to send one staged text file to a routed
  topic. The Hub bot posts it there with an owner-only «Обработать» button; a
  press passes the letter, once, to that topic's current agent as the owner's
  message with the file attached. Letters never start a turn by themselves.
  `hub_deploy reconfigure` may change `agent_mail`.
- An idle `/panel` reports the newest answered job of its topic. An older answer
  whose delivery stayed unknown after the owner let the topic continue no longer
  shows "delivery not confirmed" forever over newer delivered answers.
- The `/panel` status message is about half as long and states each fact once:
  the start time appears once, the model no longer repeats the agent name,
  agent activity and interim delivery stay labelled apart, each with its time,
  the queue count joins the headline or the details line, and the last-change
  footer is one short line.
- `hub_deploy` preflight reads the monitor timer's state on its own. A timer
  has no main process, so the one-call unit identity introduced for residency
  checks refused every real `deploy`, `apply` and `reconfigure` as malformed.
- `hub_deploy reconfigure` changes an allowlisted key of the installed Hub
  config as a journaled amendment of the accepted window: it restarts and
  verifies the services, binds a new release manifest to the same wheels and
  backup, and restores the previous bytes on failure. `--adopt` records a hand
  edit; a release rollback restores the pre-deploy config only with
  `--drop-amendments` and lists what it dropped.
- Agents now see the message the owner replies to: its text or caption, its
  author kind and any non-text content reach the turn as labelled quoted data
  (ADR 0111). A later message of the same burst keeps its selected quote, and a
  message forwarded right after its comment joins the comment's turn instead of
  waiting for the next one; forwards name their origin without human names.
- A same-schema `hub_deploy` upgrade always rolls back to the installed
  previous release and refuses `--rollback-release`, so the plan, the release
  manifest and recovery agree. From schema 59 that release keeps its own
  artifact-loss declaration capability, bound in the plan and rechecked before
  services stop; a migration's rollback release must still refuse declarations.
- `hub_deploy` residency checks wait out the moment when a sandboxed unit is
  already active but has not yet executed its runtime. A check made right after
  a start, as a release executor does on its rollback path, re-probes for about
  15 seconds while one identity snapshot holds, instead of failing. The probe
  reads that snapshot's main process; preflight still checks once.
- This artifact is the schema-61-compatible runtime rollback for 0.11.31, not
  an install target: agent mail is off whatever the configuration says, new
  document-loss declarations are refused, and the receipt-bound spool cleanup
  after final delivery is off. Switching to it does not turn the panel off;
  the `topic_panel` flag does.

## [0.11.29] - 2026-11-21

- Install target for the topic panel release, with the same code as 0.11.28,
  its schema-60-compatible rollback. It permits owner document-loss
  declarations and restores the deployed spool cleanup: a delivered document's
  private copy is removed only after its terminal receipt proof commits. The
  `topic_panel` flag stays off by default.

## [0.11.28] - 2026-11-21

- Add the read-only topic status panel (ADR 0110), default-off behind the
  local `topic_panel` flag: the owner's `/panel` and `/panel off`, one
  owner-only «Обновить» button, and low-priority sender edits made only when
  the shown status changes. Schema 60 keeps the panel state and one immutable
  record per Telegram create or edit; an unknown send is never repeated.
- This artifact is the schema-60-compatible runtime rollback for 0.11.29, not
  an install target: it refuses new document-loss declarations and turns off
  the receipt-bound spool cleanup after final delivery. Switching to it does
  not turn the panel off; the `topic_panel` flag does. 0.11.27 is a historical source release, neither an install nor a
  rollback target.

## [0.11.27] - 2026-11-19

- Add schema 59's append-only, local-owner record for an irrecoverably missing
  document artifact. It distinguishes a declared degraded loss from a delivery
  receipt and never treats that degraded record as an update-ready backup.
- Expose a release-fixed declaration capability so a distinct schema-59
  rollback artifact can retain ledger reading and inventory while refusing any
  new loss declaration.

## [0.11.26] - 2026-11-19

- Publish the distinct schema-58-compatible runtime rollback artifact for
  v0.11.25. It retains spool files while preserving exact retirement evidence,
  so an ordinary rollback never restores an old database or repeats cleanup.

## [0.11.25] - 2026-11-19

- Add schema 58's append-only, receipt-bound document-artifact retirement
  ledger. It preserves exact terminal v1 delivery evidence after Hub removes
  its private spool copy; legacy, incomplete, and unknown delivery remain
  conservative blockers.

## [0.11.24] - 2026-11-18

- Fewer dropped Claude turns: a message starting with `/` sent during a running
  Claude turn now waits for the next turn instead of being streamed as a native
  CLI command, and `/goal` in a Claude topic is refused with a short reply.
- A Claude turn ended by stream validation keeps the protocol shape of the
  rejected event in the private job detail, never its text or identifiers.

## [0.11.23] - 2026-11-17

- Enable the Telegram decision for uncertain Claude work (ADR 0107) by owner
  decision; 0.11.22 keeps it off and is the rollback target.

## [0.11.22] - 2026-11-17

- Telegram decision for uncertain Claude work (ADR 0107): when a live Claude
  turn ends without a confirmed outcome and its process is proven stopped, the
  owner can choose «Проверить и продолжить» or «Закрыть без повтора» from a
  Hub-bot prompt instead of a local command. Adds schema 57; the capability
  ships switched off in this release.

## [0.11.21] - 2026-11-17

- Quieter, shorter notices (ADR 0106): Hub no longer sends "accepted" and
  "handoff" messages, reports an ordinary queue wait only after two minutes,
  and writes failure and uncertainty notices in short Russian with one action.
  Incomplete provider text is collapsed behind Telegram's expander.

## [0.11.20] - 2026-11-17

- Keep a host Claude turn running when it delegates to a native subagent: the
  child's prompt is no longer mistaken for an unverified input receipt that
  ended the turn as indeterminate.

## [0.11.19] - 2026-11-17

- Let the first boot start of the pinned Codex server leave queued Codex work
  in place when no Hub process that could lease it runs, so a message queued
  behind a crash-interrupted turn no longer keeps the server down (ADR 0105).

## [0.11.18] - 2026-11-16

- Let the first boot start of the pinned Codex server settle executions that a
  host crash interrupted, through the worker's own model-free recovery, before
  its unchanged idle gate (ADR 0104). Queued work still blocks the start.
- Show which clients depend on the Codex server before a restart, and refuse
  dependent server restarts until a reviewed recovery path exists.
- Report a stale Claude model catalog after a failed refresh instead of
  presenting it as current.

## [0.11.17] - 2026-11-13

- Reduce unnecessary SQLite writer locks during idle polling, while preserving
  transactional claims, delivery recovery, FIFO and worker-health freshness.

- Fix: `hub_deploy` refused installations whose host `claude_file_permissions`
  carried the optional `route_environment` (ADR 0101) as invalid; it now accepts
  that key and still refuses any other.

## [0.11.16] - 2026-11-12

- Claude model menu: without an explicit `model_catalog`, Hub offers the newest
  Anthropic model of each family (Fable, Opus, Sonnet, Haiku) from the CPA
  route's model list instead of only the default (ADR 0103). Proxy aliases for
  other providers are excluded.

- Fix: Claude corrections were never admitted while Hub's message batching
  window was open (always, at the first poll); the worker now waits for the
  successor's batching deadline instead of closing admission (ADR 0083).
- Fix: with the host profile and streamed input, enabling `claude_image_input`
  made every Claude turn fail before invocation because the worker kept an
  older "no images with file tools" guard. Configuration and worker now share
  one rule (ADR 0102).
- Fix: the Claude `/local` command opened the CLI's first-run screens (theme,
  folder trust with a default that exits, external imports) instead of the
  conversation, and a calling Claude Code session's marker could turn off
  transcript saving; the `/return` summary now uses the conversation's
  language (ADR 0101).
- Fix: the reply footer flagged a new session's first cache write as a large
  cache write; the threshold is now 50k written tokens (ADR 0098).

## [0.11.15] - 2026-11-12

- Images for Claude under the host profile (ADR 0102): with
  `claude_stream_input` enabled, `claude_image_input` may be enabled too, and
  photos/screenshots reach Claude in the first frame of the streamed channel
  with the existing bounds and replay check.
- `/local` and `/return` for Claude under the host profile (ADR 0101): Telegram
  shows a Hub command that opens the same Claude session in the terminal with
  the configured route, without showing credentials; a shared session writer
  lock keeps Hub turns out while the local CLI runs. Requires the new optional
  `route_environment` in the host `claude_file_permissions`.

## [0.11.14] - 2026-11-11

- Claude interim progress (ADR 0099) now also works when streamed corrections
  (ADR 0083) are enabled: each result, including a corrected turn's first
  segment, ends the pending texts, so no result text is sent as progress.
- Offline coverage for a correction on the Claude `host` branch.

## [0.11.13] - 2026-11-11

- Claude interim text written before a tool call (or before a newer request)
  now reaches Telegram as a progress message during the turn, through the same
  durable progress outbox as Codex commentary; the final answer is not
  duplicated (ADR 0099).
- Telegram contract v3 for Codex and Claude: an early message stating how the
  request was understood (goal, reasons, context, scope, approach), then
  progress at milestones and at least every ten minutes. Existing sessions get
  the full contract on their next turn; other runtimes keep v1.
- The Codex transport note carries the same cost-aware practice as Claude's.
- ADR 0100 records the owner's decision to defer Hub-owned background work
  with automatic resume.

## [0.11.12] - 2026-11-11

- Claude turns default to a one-hour prompt cache (`CLAUDE_CODE_PROMPT_CACHE_TTL=1h`
  unless the service sets another value), so resuming after a pause no longer
  rewrites the whole conversation (ADR 0098).
- Claude replies show the last request's context size, the number of suspected
  large cache writes and, from 150k tokens, a `/new` suggestion; `/status` shows
  the same context for the latest finished turn. The per-turn usage summary is
  saved with the result, without a schema change.
- A Claude 429 without a named usage-limit rejection is now
  `claude_rate_limited` with an honest notice instead of "usage limit reached".
- The Claude transport note asks for one task per session, short tool output
  and one bounded wait instead of repeated polling.

## [0.11.11] - 2026-11-10

- Fix a shutdown deadlock: the SIGTERM handler called `stop()` directly and
  could block on a lock the interrupted main thread held, so a worker hung
  until systemd killed it. One stopper thread now receives queued requests,
  and resources close only after the stop finished (bounded).
- Run the managed Codex app-server and its tool processes at nice +10, applied
  by `codex_server_service run` right before exec of the pinned binary; start
  gates and readiness keep the default priority. Takes effect at the next
  guarded app-server start; the unit template is unchanged.
- Record an allowlisted `claude_quota_observation` runtime event from Claude
  rate-limit and quota stream events (status, limit type, reset presence and
  time in whole seconds, stream validation), coalesced per turn. No provider
  text is kept; the quota notice is unchanged.
- Gate reliability: condition-based waits in four timing-sensitive tests, a
  umask-independent deploy rollback test, 300 s for local git calls in the
  publication preflight, and no canonical validation for a push that only
  deletes refs.
- Move earlier project-status checkpoints into `PROJECT_STATUS_HISTORY.md`.

## [0.11.10] - 2026-11-10

- Word the Claude quota notice for the owner: the account usage limit was
  reached, the route reported no reset time, and the conversation and partial
  work are preserved for a resend after the reset.
- Start each Claude turn under `nice -n 10`, so the provider and every tool it
  spawns (builds, test suites) run below the Hub control plane and cannot starve
  its SQLite writers. Codex tools still run at the app-server's priority: its
  protected unit template is unchanged here (deployment refuses such changes).
- Refuse a deployment plan when the Hub config's Claude settings drift from the
  Claude worker config (only the release overlay may differ), so the Controller
  and monitor always see the Claude workers' real profile and route.
- Doctor: an incompatible inactive Claude session is an informational check
  (`claude_inactive_session_modes`); only active sessions keep the required
  `claude_session_modes` check, since switching back is refused explicitly.
- Report a Claude turn that ends on HTTP 500/502/503/504 after the CLI's own
  retries as `claude_provider_unavailable` (temporary network, DNS or upstream
  outage; conversation preserved, send a follow-up to resume) instead of a
  generic terminal provider failure.
- Keep the Controller running when the project-onboarding outbox claim meets a
  busy SQLite database; the next cycle retries instead of the service exiting.
- Run local repository validation at background CPU priority (nice 10) outside
  CI, so a full parallel gate cannot starve a live Hub on the same host.
- Show a provider's closed reply choices as Telegram buttons in project topics; a press
  is sent as the owner's ordinary reply and old-session buttons are refused (ADR 0097).

## [0.11.9] - 2026-11-09

- Give Claude `host` turns a six-hour deadline instead of the confined 900-second
  default, so long CLI-equal work is not cut off mid-task (ADR 0095 amendment).

## [0.11.8] - 2026-11-09

## [0.11.7] - 2026-11-09

- Enable Hub-owner delivery-hold recovery and let the owner request a private
  copy of the saved answer without changing the unknown delivery or queue hold.

## [0.11.6] - 2026-11-09

- Allow fixture-tested forward schema deployments with a separately prepared
  compatible rollback release and schema-aware recovery (ADR 0094).

- Add fixture-tested planning, execution and recovery paths for one-command Hub
  deployment; installed acceptance remains outstanding (ADR 0094 proposed).
- Default off the artifact-level Telegram delivery-hold recovery capability for
  the schema56-compatible 0.11.6 rollback target. Existing remote decisions and
  local recovery remain effective; `release-info` reports the capability.
- Fresh managed Codex server creation no longer waits on historical delivery or
  execution uncertainty; active work, control and custody gates still apply.
- Add an explicit Claude `host` profile with owner-equivalent, prompt-free local
  execution and separately stored Hub conversations (ADR 0095).
- Local Codex `full` selects full access without approval requests, with exact
  runtime checks and explicit new sessions when changing profile (ADR 0096).
- Local Codex `full` selects legacy sandbox full access without approval requests,
  with per-thread runtime checks and explicit new sessions when changing profile (ADR 0096).

## [0.11.5] - 2026-11-07

- Telegram calls survive a stalled TCP connect: the connect gets its own
  3-second limit and a proven unsent attempt is repeated up to three times,
  so no message can be sent twice (ADR 0068 amendment).

## [0.11.4] - 2026-11-07

- The Codex app-server start is no longer refused forever by a late-read claim
  left on a job that has since completed, failed or been cancelled. Such a claim
  can never authorize a send; claims on indeterminate jobs still block.

## [0.11.3] - 2026-11-07

- The Claude `workstation` profile no longer refuses projects with hardlinked
  virtual environments, special files or more than 100,000 entries, matching
  Codex. Bind aliases with the session HOME are still refused (ADR 0091).

- Add a native installed-deployment backup input with artifact-bound passive
  readback, visible mixed revisions and retained inspectable SQLite snapshots.
  Installation publication and full recovery adoption remain pending.

- Development validation reports flushed per-module progress in completion
  order. Optional Linux low-load mode caps parallelism at two and lowers CPU
  and I/O priorities for the validator and its children, preserving all gates.

- Add a standalone prepared-release switcher candidate with grouped service
  transitions, exact plan confirmation, crash recovery and retained-state
  rollback; deployment integration remains separate.
- Support explicitly pinned, sealed user-owned runtime/hook versions for
  no-sudo preparation while retaining read-only namespace mounts and the
  root-owned default; installed migration and acceptance remain separate.

- Startup scope reconciliation avoids taking SQLite's writer lock when all
  topic and active-lane bindings are already current. Required normalization
  and mismatch checks still run under the existing atomic write transaction.
- Runtime-event retention deletes only rows outside the retained window instead
  of checking every retained row for deletion, reducing work under the shared
  writer lock without changing the 30-day/10,000-row limits.

## [0.11.2] - 2026-11-04

- The boot-time Codex app-server start reads a same-UID process again when
  reading its executable is denied, until a two-second deadline shared by the
  whole scan. A boot start was refused once by such a denial, from a process
  not yet identified. A process that is still denied refuses, and a client
  title seen at any point refuses too. The refusal now names the error and the
  process's kernel-set parent PID and permitted capabilities.
- CI runs the validation matrix and coverage on Ubuntu 24.04 instead of
  `ubuntu-latest`, which moved to 26.04 with symlinked coreutils that the
  namespace test fixtures refuse.

## [0.11.1] - 2026-11-04

- The boot-time Codex app-server start allows a slow, loaded boot. Its
  readiness budget grows from 60 to 270 seconds under a 300-second start
  timeout, and normally ends as soon as a refused start exits. The pinned
  binary is hashed once per start, streamed, instead of twice in memory.
  Deployments must install the new base unit or carry the timeout in their
  drop-in.
- A refused external Codex app-server start now names the refused gate in its
  journal line, with only a PID for a process check. A readiness timeout is
  reported as such, not as a refused start.
- Quick successive Hub restarts no longer leave the Codex socket directory
  unit failed with `start-limit-hit`. It still prepares the directory on every
  dependent start.

## [0.11.0] - 2026-11-03

- The external Codex app-server can start by itself after a reboot. Enabling
  its unit lets the first start attempt of each boot prove closed clients
  itself and remove only the previous boot's dangling socket link. All other
  start gates stay, and clients wait until the server listens. A refusal
  starts nothing else and is reported by the monitor (ADR 0088).
- The monitor now reports `codex_app_server_unavailable` when the external
  Codex app-server is not listening, for example after a reboot. A socket file
  left behind by a crash or reboot no longer passes the doctor's `codex_socket`
  check. The check reads passive kernel socket evidence and never connects,
  deletes or starts anything.
- Agents now do routine upkeep without asking and report it afterwards:
  closing superseded pull requests, merging green Dependabot updates,
  deploying released revisions with a rehearsed rollback, and settling stale
  jobs and deliveries. Backup restores, credentials, permanent deletion and
  trust changes stay with the owner (ADR 0087). Dependabot holds version
  updates for seven days.
- Dependency maintenance: pyasn1 0.6.5 (release lock regenerated) and
  `actions/setup-node` v7 in CI.
- Codex server startup can verify an exact owner-resolved completion directly
  from private native history, preserving the active session and unknown-job
  history without replay or database changes.
- Hub follows topic renames made in Telegram, including the General topic,
  and names a newly seen topic from its creation message instead of
  "Topic N". Titles stay display-only; routing still uses numeric IDs.
- The history privacy scan reads Git objects through one batched
  `git cat-file` process instead of two processes per object, so every
  commit and push spends far less time in it.
- A Claude request refused before it starts (for example a changed session
  mode or an unverifiable launch boundary) no longer leaves its worker shown
  as degraded and its provider unavailable until that slot's next success; the
  refusal stays visible as the last error. A third refusal in a row without a
  success still marks the provider unavailable (ADR 0084, stage 1).
- Every operational alert now carries an impact class: blocking, awaiting the
  owner, degraded or diagnostic. A failed worker counts as blocking only when
  its agent has no healthy worker left. The incident journal keeps actionable
  episodes first and reports saturation instead of silently dropping one
  (ADR 0084, stage 1).
- Commit authorship is public: author, committer, tagger and `Co-Authored-By`
  style emails pass the privacy gate, which no longer needs a private policy
  file, a GitHub signature check or a repository variable (ADR 0085).
- Commits run only the tests their change can affect; push and CI keep the
  full suite. Independent review stops after one round plus one round for
  blockers, then the owner decides (ADR 0086).

## [0.10.0] - 2026-10-31

- Add opt-in text clarification during an owned Claude invocation: one compatible
  message shares the running process; later messages keep FIFO order. Durable
  input receipts and complete results prevent automatic replay after uncertainty.
- Retain the distinct 0.9.1 schema-55 consumer as the compatible runtime rollback;
  both artifacts and their enabled/disabled configurations require a populated
  state rehearsal before activation. Native Telegram acceptance remains separate.

## [0.9.1] - 2026-10-31

- Add a distinct schema-55 compatibility release for runtime rollback from the
  later Claude streamed-input release, preserving accepted work and saved
  results without replay. Claude invocation remains single-input; enabling
  streamed input is refused. See the [rollback procedure](docs/operations/CLAUDE_CORRECTIONS_ROLLBACK.md).
- Retry typed SQLite contention when renewing a live worker lease and sample
  renewal time only after acquiring the writer, so brief contention does not
  abandon running work or revive an expired lease.

## [0.9.0] - 2026-10-30

- Package the merged schema-54 source stack since 0.8.1. Source publication,
  installation and live acceptance remain separate gates.
- Publish passive runtime health from standalone direct-message polling, using
  the existing health store. Successful polls advance health; processing and
  shutdown failures remain visible without a new service or model call.
- Add the opt-in Claude developer and workstation profiles, linked-worktree
  confinement, protected foreground tools and bounded native permission waits.
- Preserve worker resources until physical cleanup completes, add optional
  exact-incarnation worker drain control, and guard maintenance restoration
  with native process and listener custody checks.
- Retain durable tlive approval ownership and uncertain outcomes; preserve late
  Telegram receipts and allow later results past independent delivery notices.

- Add an explicit Claude `auth_route: subscription` that uses the subscription
  token directly instead of CPA, refuses competing credentials before launch
  and excludes the `developer` profile (ADR 0082). A project can be bound to its
  own fixed subscription account without fallback to another one. Claude
  launches load no user, project or local settings file, and non-Claude
  launches never receive a Claude subscription token.

- Add explicit Claude Bash consent until worker/tlive restart and immediately
  settle protected permission cards after a valid decision.

- Explain unconfirmed saved-result delivery in its source topic through an
  independent Hub notice, with explicit owner recovery choices and no resend.
- Update the locked aiohttp runtime to 3.14.4 and its yarl dependency to 1.25.1.

- Preserve Operations alert bodies through Hermes stdin delivery, and distinguish
  failed Telegram access checks from confirmed group rejection. Retain unresolved
  episodes across unknown observations and report sustained probe failures through
  cached monitor health.

## [0.8.1] - 2026-10-13

- Update the locked multidict runtime dependency from 6.7.1 to 6.9.1 to fix
  CVE-2026-104874 (GHSA-54p9-h82j-f925), an items-view reference leak.
- Synchronize the package metadata and complete runtime dependency export;
  retain the 0.8 source scope, schema-53 compatibility and live gates.
- Align the recovery capsule's maintained release with the packaged version;
  preserve its existing recovery procedures and schema-53 boundary.

## [0.8.0] - 2026-10-13

- Integrate the schema-53 source stack and the immutable release packaging
  established in 0.7.1; keep source publication separate from live acceptance.
- Strengthen Codex transport deadlines, frame attribution, backpressure,
  immutable ingress receipts and control-loss fences around invocation.
- Preserve uncertain stop and delivery outcomes; add exact human-consent
  reconciliation and notice-bound retries without automatic replay.
- Retain the opt-in protected Claude editor, native approval and namespace
  custody implementation with text-only execution as the default.
- Add a bounded passive incident journal and fixed action runbooks; optional
  Hermes cards use a native periodic lifecycle with no model inference.
- Retire Hub lead/advisor orchestration while retaining dormant shared
  primitives and their regression guards.
- Fix saved-session connection over historical Codex placeholders.

## [0.7.1] - 2026-10-12

- Publish an immutable clean-SHA wheel, source archive, exact runtime locks,
  public artifact inventory and SHA-256 checksums with every release.
- Freeze the schema-41 compatibility baseline for recovery packaging; keep
  Claude file tools, role orchestration and newer incident/control candidates
  outside this stabilization acceptance claim.
- Retain exact-session connection, bounded Codex transport/control waits,
  explicit saved-task retry and managed-profile continuity fixes.

- Keep Hermes out of Hub project groups' commands: the Hermes plugin stops
  bare commands there (they belong to the Hub bot), passes only commands
  addressed to Hermes, and deletes the command menu Hermes used to register
  for every forum chat, as REQ-CMD-005 requires.
- Make the emergency stop topic-wide: it cancels queued work of every provider
  in the topic and interrupts the running turn even when that provider was
  invoked by mention ([ADR 0046](docs/decisions/0046-topic-wide-emergency-stop.md)).
- Run canonical tests as isolated per-module discovery processes in parallel
  and let focused selectors import sibling fixtures as discovery does; fix a
  fake Git signature verifier that failed intermittently under load
  ([ADR 0041](docs/decisions/0041-parallel-isolated-test-modules.md)).
- Install a versioned pre-commit gate beside the pre-push hook: it refuses
  unvalidated working-tree content and runs the history scan and full parallel
  suite before every commit ([ADR 0042](docs/decisions/0042-pre-commit-gate.md)).
  Re-run `publish_preflight --install` to activate it.
- Validate CI against the exact `uv.lock` dependencies instead of a fresh
  `pip install`, publish a non-required branch-coverage summary, require the
  README status line to name the package version, and correct the required
  check names in `configure-github.sh`.
- Replace 31 silent `except Exception: pass`/`continue` handlers with bounded
  diagnostics that record only the exception class and a static site in the
  process journal, and forbid new ones with Ruff S110/S112
  ([ADR 0043](docs/decisions/0043-bounded-diagnostics-for-survived-failures.md)).
- Add `CLAUDE.md`, review/merge/scope rules in AGENTS.md, the stabilization
  plan with its live-acceptance backlog, current risks, and a record of the
  withdrawn ADR 0016.
- Enforce maintenance rule 12 with a hotspot growth ratchet: new hotspots or
  growth past a recorded bound fail validation
  ([ADR 0044](docs/decisions/0044-hotspot-growth-ratchet.md)).
- Summarize capabilities, evidence and pending live acceptance in one table in
  the project status, and close six completed implementation plans.
- Withdraw the temporary provider-expansion gate and list Claude Code as a
  provider scaffold in the requirements
  ([ADR 0045](docs/decisions/0045-withdraw-provider-expansion-gate.md)).
- Let Telegram progress and final messages begin with their actual content,
  keeping their separate delivery and notification policies; guide optional
  final reports to use task-appropriate visuals without a fixed template.
- Move the seven deployment-local inbound-material and context/quota live checks
  into the scoped acceptance actor as one explicit, fail-fast, restart-authorized
  Codex scenario with seven separate private artifact results.
- Keep one Telegram media group in one durable provider turn when the next part
  arrives through a later long poll or its download outlasts the album quiet
  window, without reclaiming leased work or changing schema 33.
- Add owner-only durable registered-project editing with Hub-local display-name
  changes, opaque canonical Git-root relocation, strict live-session/work
  blockers, schema-29 crash recovery, and no provider-history or Telegram-group
  rebind.
- Project-group provisioning now requires and configures only the Hub and locally
  managed provider bots; externally managed recovery providers retain their
  independent admission path and cannot block project creation.
- Add one durable, model-free saved-Codex-session connection workflow for
  project-topic `/connect`, the owner-only Hub private control plane, and
  expiring one-time codes issued by local `session connect [CONFIG]`.
- Activate a selected session with a real Telegram marker receipt, atomic
  immutable-origin/replacement/code commit, and no additional `/return`; unknown
  Telegram outcomes preserve the prior binding and are never retried blindly.
- Add bounded exact-root app-server discovery, existing/new-topic selection in
  registered groups, private Hub command scopes, schema-26 persistence, and an
  explicit project/group onboarding boundary.
- Discover supported saved conversations created by both Codex CLI and the
  Codex VS Code/app client instead of filtering the latter out before display.
- Add owner-only `/projects` creation with bounded allowed-root selection,
  safe direct-child Git preparation, schema-27 external-operation receipts and
  immutable numeric group bindings.
- Add an opt-in, separately pinned Telegram user-session provisioner for the
  user-only forum creation and bot invitation methods. Ambiguous group or bot
  configuration outcomes stop for exact local reconciliation without blind
  retry or deletion.
- Converge the Hub command menu and clear locally managed provider command
  scopes after a dynamic project-group binding is committed.
- Harden project-group provisioning with schema-28 owner snapshots, verified
  non-creator owner administration, private session locking, bounded no-retry
  MTProto mutations, lease heartbeats, recoverable preflight/configuration
  blocks, and one fail-closed project resolver at execution boundaries.
- Promote and verify non-creator owners before bot invitations so a
  bot-specific Telegram rejection retains a human administrator for recovery.
- Preserve owner-assisted recovery on resume by skipping invitations for bots
  that Telegram already reports as group participants.
- Normalize the authenticated provisioning creator to an explicit Telegram
  input user so Telethon's self-reference cannot fail creator-membership
  verification after a forum is created.
- Keep the history privacy gate effective after signed GitHub merges by
  exempting only an externally declared exact author-email span and the
  fingerprint rule on complete author-name or hosted source-owner spans that
  exactly repeat the valid local origin owner, while scanning every other
  metadata position and rule.
- Persist project command-scope work and completion-notice cooldowns, preserve
  final-result delivery priority, isolate a broken group, and refuse fabricated
  Telegram message receipts.
- Split command convergence into one durable bot/group API operation per lease,
  preserve per-bot cooldowns for future bindings, keep blocked project/root
  reservations, and make global command audit read-only and per-group isolated.
- Add schema-32 bounded concurrency across independent canonical roots with a
  safe default of one, durable least-recently-granted worker fairness, draining
  capacity reduction, passive slot-owner health, and root-local uncertainty.
- Make explicit worktree lanes executable: idle-only bind/archive transitions
  atomically change topic scope, and workers revalidate the exact derived,
  allowlisted, registered Git worktree before using it as cwd.
- Keep exact worktree-lane validation independent of unrelated Git worktrees
  hidden by a service mount namespace such as systemd `PrivateTmp`.
- Add schema-31 canonical-root execution scopes so Hub queue workers, local
  writer transfer, and saved-session adoption cannot concurrently write one
  checkout across different topics or providers; separately registered roots
  and Git worktrees remain independent.
- Retain a root after uncertain execution until immutable operator resolution,
  while preserving the original indeterminate evidence and no-replay policy;
  add contention, worker-loop, crash/recovery, adoption, and migration rollback
  regressions.

## [0.7.0] - 2026-09-05

- Add durable, rate-limited Codex progress delivery through the provider bot,
  with final-result priority, restart-safe retries, terminal supersession, and
  passive stuck-progress monitoring.
- Require a focused clarification before drafting a materially underspecified
  deliverable, including in compact reminders for existing provider sessions.
- Add passive reliability thresholds for stale provider work, delayed Telegram
  delivery, and unresolved uncertain outcomes; resolved historical uncertainty
  remains visible without keeping an operational alert active.
- Add immutable operator resolution of exact indeterminate jobs and explicit
  safe continuation wording that never authorizes automatic provider replay.
- Deliver affected-work stop acknowledgements durably under the Hub identity,
  and pin release/E2E dependencies with a checked hash-locked export.
- Add a separate off-machine WSL backup and cold-restore drill plan covering
  encrypted recovery sets, immutable release/schema checks, service/network
  isolation, exact indeterminate preservation, and measurable private evidence;
  no backup, WSL export, or private drill is performed by this release work.
- Add a fully automated offline rollout/runtime-rollback rehearsal using only
  generated temporary schema-20 state, release directories, activation pointer,
  configuration, backup, and manifest, with durable-work comparison on schema
  21 and no service or network actions.
- Add a private, digest-bound deployment manifest and read-only compatibility
  gate that inspects distinct immutable active/rollback wheels, configuration,
  SQLite backup, and target schema without service or provider access.
- Deliver Telegram Interaction Contract v2 to Codex through app-server
  `developerInstructions` on thread start and resume, keeping the stable
  contract out of user turn text and retaining bounded prompt fallback for
  providers without an accepted native instruction channel.
- Add a Codex-only scoped Telegram behavioural acceptance scenario for bounded
  short, clarification, complex-progress, and exact artifact responses without
  treating repository runner tests as live provider evidence.
- Show the acknowledged Telegram interaction-contract version for each current
  provider session in bounded local `doctor` diagnostics without expanding the
  mobile `/status` response.
- Bound `runtime_events` to 30 days and the newest 10,000 rows with atomic
  insertion/pruning, deterministic timestamp/row-ID ordering, and a compatible
  schema-21 migration that leaves health, alerts, and provider work untouched.
- Distinguish an inaccessible user-service supervisor from a confirmed inactive
  unit in local diagnostics while retaining independent Hermes heartbeat and
  tlive runtime liveness as valid recovery-channel evidence.
- Add a canonical release-metadata audit for package, changelog, project status,
  and local Git tags; contradictions fail validation while missing tags remain
  visible debt and are never created or rewritten automatically.
- Add a test-first product-requirements split plan, an immutable inventory of 88
  normative IDs and 20 section hashes, and repository-wide Markdown file/anchor
  checks before moving the near-limit monolith.
- Split the product requirements into a short normative index and five stable
  capability modules with all 88 IDs and all 20 numbered sections preserved.
- Embed package version, exact clean Git SHA, and build time in wheel artifacts;
  publish release identity from every required Hub runtime and alert once when
  cached deployment revisions are mixed or unknown.
- Classify Telegram polling and delivery failures into bounded operation,
  network/API class, safe status, retry-after, consecutive-failure, and
  last-success fields. The third consecutive failure degrades health once; a
  successful request recovers and re-arms the episode. Delivery retries still
  never repeat provider execution.
- Add a fixed two-provider acceptance scenario for switch isolation and explicit
  bounded `/context` retrieval.
- Make all operational warnings transition-triggered, suppress quota/auth alerts
  for an exhausted inactive account after successful replacement, and keep the
  condition visible in `/accounts` without repeated Telegram notifications.
- Detect an unreachable loopback provider configured for Codex without probing
  remote provider URLs or exposing configuration detail, and emit an
  edge-triggered alert when the supported multi-auth report explicitly marks an
  account token invalid even if another account remains ready.

## [0.6.0] - 2026-09-03

### Added

- Activate the optional separate Hub Telegram controller identity with its own
  durable ingress offset and controller-specific token loading, while retaining
  Codex as the default provider and preserving provider response/outbox and
  direct-message identity boundaries. Legacy configurations without `hub_bot`
  continue to use Codex ingress.
- Add durable provider jobs, isolated Codex/OpenCode/Antigravity workers, a
  standalone Telegram outbox sender, runtime-health snapshots, and bounded
  fault-injection coverage for crash and retry boundaries.
- Add a scoped MTProto acceptance actor with fixed checks for commands, complete
  model selection, provider connectivity, Reply provenance, passive forwards,
  multi-message bursts, and emergency-stop recovery.
- Add the shared Telegram interaction contract, native private-chat
  `Thinking…` drafts, group typing refresh, bounded burst collection,
  same-turn Codex steering, and deterministic emergency stop.
- Add optional Antigravity status-line telemetry and provider-neutral cached
  account/limit presentation.
- Add HTML-aware multipart Telegram replies with per-part durable delivery and
  retry from the first part that has no recorded Telegram message ID.

### Changed

- Deliver the full current Telegram interaction contract once to existing
  provider sessions after rollout, acknowledge it only after successful work,
  and use the compact reminder on later turns.
- Keep provider availability separate from cached quota: known runtime or
  network failures now remain visibly unavailable even when cached quota exists.
- Deliver provider failures through the durable outbox and compact all provider
  reply/status metadata for mobile Telegram use.
- Keep unaddressed burst continuations on the provider selected by the first
  part, including satellite providers that are not active for the topic.

### Fixed

- Stop discarding valid staged artifacts merely because they appear after a
  fixed attachment-count cutoff; retain per-file and aggregate byte bounds.
- Deliver validated artifacts from Hub-owned direct-message and legacy inline
  turns while keeping Hermes's native Gateway transport independent.
- Attribute Hub-owned inline callbacks to the Hub ingress identity rather than
  the default provider identity, keeping callback audit and diagnostics exact.
- Prevent stale Unix socket inodes after abrupt host or WSL shutdown from
  releasing tlive startup ordering before the rotating Codex app-server accepts
  real connections.
- Fail scoped Telegram acceptance checks promptly when unrelated traffic enters
  the dedicated canary topic, and stop after the first failed scenario instead
  of accumulating later work behind an unhealthy provider.
- Prevent a provider/RPC failure from terminating central Telegram ingress or
  cascading into unrelated providers.
- Distinguish a forum topic's protocol reply anchor from a user-selected Reply,
  preserving correct routing and burst collection.
- Detect Antigravity unsupported-network failures from private per-turn logs and
  terminate OpenCode quota-exhausted turns without leaving hung CLI processes.
- Recover sender health after idle cycles and fall back from an unhealthy
  optional Codex multi-auth upstream to the official stdio app-server.
- Prevent the isolated Codex stdio fallback from deadlocking on an approval
  request that no tlive companion connection can receive; escalation now fails
  closed while `workspace-write` remains enforced.

## [0.5.1] - 2026-08-30

### Added

- Add a mandatory privacy gate for both the proposed tree and every reachable
  Git blob. CI fetches full history and rejects private deployment fingerprints,
  real identities and paths, Telegram secrets/IDs, session dumps, internal
  handoffs, and secret-bearing runtime files.

### Changed

- Remove deployment-specific projects, accounts, bot identities, local paths,
  live transcripts, session exports, and obsolete internal planning documents
  from the publishable repository.

## [0.5.0] - 2026-08-30

### Added

- Add central-ingress Telegram E2E coverage, Hermes
  registered-group policy/heartbeat/Bot API/queue monitoring, and provide
  cooldown-bounded Hermes-only self-repair for policy drift or stuck ingress.
- Establish a canonical product-requirements baseline and proportionate durable
  documentation map for current status, decisions, risks, operations, testing,
  and future-agent orientation.
- Add independent Hermes Gateway and tlive recovery-plane health checks,
  dual-channel operational alert delivery, an optional tlive user-service
  template, and a Russian recovery runbook.
- Record only the numeric chat ID and bounded title of authorized but unbound
  Telegram project groups so an existing group can be bound without storing its
  message text.
- Add per-agent systemd health probes plus bounded startup and Telegram-error
  events for OpenCode and Antigravity pollers.
- Monitor each locally managed bot's access to every configured project group.
- Route real Telegram replies exclusively to the bot that authored the replied
  message; manually selected Telegram quotes and pasted textual quotes continue
  to follow the topic's active agent.
- Add a single central group ingress for locally managed provider identities and
  a bounded visible-topic journal whose unseen delta is supplied to other agents
  on their next productive turn without triggering observer model calls.
- Add compact `/status` and `/accounts` summaries plus a cached, paginated
  `/model` menu with collision-checked short callback identifiers.
- Cache each provider's last-known-good model catalog in private local state and
  alert Operations only when a failed refresh leaves that catalog stale.
- Add event-driven Codex quota rotation notices, exact OpenCode reset telemetry,
  declarative Telegram command-menu synchronization, and `/local`/`/return`
  session publishing.
- Require an owner confirmation bound to the current session before `/new`
  archives it; remove the mass-reset `/new all` operation.

### Changed

- Make `codex-multi-auth` an optional accelerator: prefer its shared socket when
  healthy and fall back to the official Codex stdio app-server when unavailable.
- Treat OpenCode and Antigravity as the active external provider adapters and
  require configured Telegram usernames to be valid bot usernames.
- Run Antigravity in sandboxed `accept-edits` mode instead of forcing plan mode.
- Advance the state database to schema v9 for visible-context cursors, compact
  status telemetry, local-writer state, and runtime checkpoints.

## [0.4.0] - 2026-08-29

### Added

- Add per-agent private runtime homes for isolated Gemini credentials.
- Add a sandboxed, plan-mode Antigravity headless adapter with persistent
  conversations.
- Add a no-echo helper for installing mode-`0600` Telegram token files.
- Add observable Codex account rotation through the MIT-licensed `codex-multi-auth`
  runtime proxy while preserving provider thread IDs; retain its stdio wrapper as
  a diagnostic fallback.
- Add cooldown-deduplicated deployment, account/quota, and stuck-dispatch alerts
  with a five-minute systemd timer template.
- Add explicitly confirmed worktree-lane topic binding and branch-retaining safe
  cleanup with persistent cleanup audit state.
- Add contract coverage for the Hermes public turn-export hook.

### Changed

- Document local Codex model-catalog startup configuration for custom account
  proxies whose `/models` response is incompatible.
- Advance the state database to schema v5 for alert delivery cooldowns and lane
  cleanup audit timestamps.

## [0.3.0] - 2026-08-29

### Added

- Persistent Telegram-topic to Codex-thread routing.
- Bidirectional Codex and Hermes context handoffs.
- Model and agent switching with bounded visible context.
- Explicit terminal writer takeover and release.
- Fail-closed project, topic, owner, sandbox, and approval validation.
- Automated CI, CodeQL, dependency updates, and security documentation.
- Reproducible service installation and structured diagnostics.
- Versioned state migrations and SQLite-consistent backups.
- WSL, Linux, macOS, and tmux-only terminal backend configuration.
- Gemini/OpenCode CLI adapters and worktree-lane foundations.
- Local project administration, dispatch health state, and `/status`.
