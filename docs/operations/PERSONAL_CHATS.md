# Private provider workspaces

[ADR 0143](../decisions/0143-personal-chats.md) covers identity and queue ownership.
The optional `personal_chats` array defaults to empty. Each entry selects one
owner and one locally managed bot with an external worker. The central Hub bot,
Hermes, project groups and unselected provider bots retain their existing roles.

The legacy Antigravity DM listener handles text only. It rejects attachments
with a visible notice, including captions and forwarded files. Queued chats
and project topics can deliver verified copies. If the full Antigravity
print prompt would exceed the host's single-argument limit or contain a NUL,
Hub points to the verified UTF-8 files instead of inlining their text.
If the request still cannot fit, Hub refuses it before starting the CLI.

## Prepare one bot

1. Use a qualified release with the same registrations for ingress, workers,
   local hand-off and sender. Check the provider identity and its existing
   permission profile. Keep the previous configuration and release. Back up
   the state and check that the original poller, queue and delivery are idle.
   Complete any [schema upgrade and rollback qualification](../decisions/0142-antigravity-turns.md)
   separately, with the old routes still configured. Include each legacy
   provider DM database. The new poller cannot migrate an old cursor store.
   It refuses to start if an existing store has an incompatible schema.
2. After local registration is authorized, run the following as the service
   owner with the installed Python. The example uses fictional inputs.

   ```sh
   python -m hermes_codex_router.prepare_personal_chat /home/example/hub.json --agent claude --owner 42
   ```

   The helper initializes one new private Git root under `~/Chats` named
   `Claude`, `Codex`, `Antigravity` or `OpenCode`. It refuses existing folders.
   It creates no remote, commit, group, service or active route. Keep the
   returned registration private. It contains the local agent, owner and bot
   IDs, exact root, device and inode. It contains no token. A partially
   prepared directory must be inspected before reuse.
3. Have the file archive cover this directory, including untracked files
   and Git metadata. Verify a representative draft by restoring it into
   disposable storage. The Hub SQLite backup alone does not cover drafts.
   Keep the home directory and private roots out of group onboarding.
4. Add the returned object to `personal_chats` in the candidate configuration.
   Validate the candidate with `validate-hub`. Follow the installation's
   [configuration and archive procedure](HUB_DEPLOY.md). Recheck the service
   inventory when adding a poller. Keep exactly one poller per bot. Start
   `serve` with the matching `--agent`. The new route supersedes the legacy
   DM project only on this bot. Earlier conversations stay on their old roots.
   Preserve legacy DM databases. OpenCode and Antigravity consult the old
   read-only offset on startup and keep the higher cursor. While these files
   remain in place, include them in later schema checks and backups.

## Opening a private inbox

Drain work and receipts before changing readers. Always use the supervised
startup hold when reactivating a previously used registration. A plain process
restart continues the existing registration, including messages received
during downtime. The first start of a release with the opening check counts
as a first activation if this binding has no saved decision. Drain and hold
that upgrade too. Before release verify that each pinned process has the
exact hold descriptor open. Startup health and process identity alone
can appear before the checkpoint is durable.

At first activation and after a held start, the reader makes a zero-timeout
poll using the same cursor as normal intake. The reader records a block
before the request. A failed write prevents the request. If the process
exits before committing an empty result, treat the inbox as unresolved
even when Telegram later returns no updates. This includes a restart
during a network outage. The same process can retry a connection failure.
An unreadable response keeps the reader blocked without a retry.
Keep the chat quiet until the supervisor confirms polling. A nonempty
response, even an unrelated update,
leaves the reader blocked with `personal_inbox_pending`. No part of that page
is dispatched or acknowledged. A failed request cannot prove an empty inbox.
After an empty response, expect one quiet service message to the owner.
The owner must already have started the bot. An unknown send outcome, wrong
receipt or older saved opening without this boundary keeps the reader closed.
The service message alone does not confirm a successful opening. Verify the
fresh poll as described below. An ordinary restart sends no new marker.

Before dispatch the reader checks the entire page against that message.
A delayed or same-second owner message, an older button or a malformed page
can cause a durable `personal_inbox_paused` state. No offset advances for
that page. The same reader may still observe stops at the retained cursor.
Never add a second poller. A valid stop behind a failed admission also pauses
intake before cancelling work. A retry-safe admission failure without a stop
retries at the unchanged cursor. An unexpected handler failure instead
pauses intake so an uncertain control cannot run again.

When a full page repeatedly fails at the same update, the reader pauses.
For a full paused page it attempts one silent warning. To stop a job beyond
the page, wait until the next second after the warning, send a new plain
`/stop` in the affected topic and pin it for both participants. The reader
checks the current pin. A previous, edited, forwarded or private-only pin
cannot be relied on. Verify the durable stop and the worker outcome separately.
If the warning is missing, pinning is unavailable or the stop transaction
cannot commit, use the independent local recovery channel. Do not infer
cancellation from a pause. Both pause and block require reconciliation.

On a block, keep the window unconfirmed. Stop the affected reader, preserve
the cursor and record any unresolved input privately before Telegram's
24-hour retention limit. For a first switch, reconcile on the original route
only after proving exclusive ownership and that the input belongs there.
If the original route is already personal or ownership is unclear, keep the
reader closed. A blocked reader has no clean stop receipt. Do not claim
a normal return, run an older reader, discard the page, or advance the
cursor by hand. Independent recovery must account for every item, including
any expired or missing input, before a new held attempt. That recovery
is not automated. An ordinary restart or expiry
of Telegram's copy alone cannot release the block. Keep older readers
without this check out of the personal layout.

## Prove the last and first polls

For a supervised switch between the legacy and four-bot layouts, use
`scripts/hub_personal_polling.py` with a qualified release on both sides.
This passive library makes no Telegram calls. The supervisor independently
verifies the commands, unique live processes, queue, archive and startup
holds. It owns all service changes.

1. Before stopping intake, call `pin` with the canonical shared database,
   the current layout, exact clean release SHA and verified process IDs
   keyed by `hub`, `codex`, `opencode`, `antigravity` and, when enabled,
   `claude`. Record UTC time just before requesting stop.
2. After proving every original reader stopped, call `require_stopped`
   with that cohort and time. A clean exit after an empty successful
   `getUpdates` records one bounded digest of the actual offset, poll
   time and process identity. The observer compares it to the durable
   cursor, including the higher retained legacy position where applicable.
   A last nonempty batch, failed poll, missing event or changed database
   blocks the switch. Keep intake closed and reconcile on the source side.
   An empty response says nothing about updates arriving afterwards.
3. Independently pin the newly started readers under their exact holds.
   Record UTC time just before opening. After verifying descriptor closure,
   pass the same cohort, rechecked process IDs and opening time to
   `require_polling`. Each reader must have a successful poll after opening
   and within the last minute. A release without individual poll evidence
   is ineligible. Reconcile missing evidence without repeating the switch.

## Session card

Send `/widget` in a personal topic to open «Пульс сессии». Use `/widget pin` to
request one quiet pin of a new card. The body follows the current session.
An earlier card remains visible and stops updating. `/widget off` stops the current
card without deleting or unpinning messages. A definitive Telegram widget refusal
selects an HTML card with «Обновить». A new command tries native delivery again.
No command changes the bot's topic settings.

Before downgrading to a sender that predates [ADR 0154](../decisions/0154-personal-session-widget.md),
retire every personal card via `/widget off`, drain the sender and verify that no
enabled personal panel or in-flight personal operation remains. Preserve unknown
receipts. If this cannot be established, keep a rollback reader that understands
personal panels. The normal private workspace rollback checks still apply.

## Verify and roll back

Use two bots with one owner. Confirm the start card, save a separate draft
in each, switch models, press /new and reopen each draft. Verify a group and
the Hub management chat are unchanged. Exercise attachments, stops, delivery,
callbacks and restart on an isolated installation first. A missing or replaced
root must block execution. A stop must remain available for a running job.

Before renaming an agent, replacing a bot, changing a registration or rolling back, stop intake and settle outstanding work and receipts first.
Confirm Telegram has acknowledged the final offset before switching pollers.
Reinstate the previous service inventory and configuration through the same
controlled procedure. Keep private directories and state. Never redirect
saved sessions to another folder or resume an older sender with private work
pending. If a restore changes a directory's identity, keep the route closed
for local recovery. There is no automatic rebind or supported in-place retargeting of old sessions.

## Four-bot window

The source libraries `scripts/hub_personal_plan.py` and
`scripts/hub_personal_window.py` support an independently qualified supervisor.
There is no live launcher or archive adapter here. Never run a service change
from a provider turn. A working backup check alone does not qualify an
archive to perform the transaction. See [ADR 0143](../decisions/0143-personal-chats.md)
and the [restart procedure](HUB_RESTART.ru.md).

1. Qualify an unamended accepted installation with eight Codex and Claude
   slots. The supported release baselines are 65 → 66, 66 → 66, 66 → 69
   and 69 → 69. For a migration, qualify the current release and the
   separately bound rescue release for the running schema. The release
   from before migration cannot serve as that rescue. For a same-schema
   window qualify the current and previous releases. Require independent
   archive support for the exact running schema and both service layouts.
   Validate the actual installation, registry, owner, bot credentials, private Git roots,
   approved worker settings and file archive separately. Pin the service
   names and argv from the archive and compare with systemd and processes.
   Pass only the required Hub services to `prepare`, excluding Gateway.
   Preserve the two returned sides externally, including exact paths,
   descriptor bytes, plan digests and command maps. The new listener uses
   the primary config. The existing Claude workers keep their own config.
   Rehearse the next installer and its updated descriptor and config pins
   on both sides. Keep the rescue config and all historical assets intact.
2. Before `change`, the independent supervisor acquires the backup lock,
   arms recovery and an independent notification path, and checks that
   admissions, deliveries, maintenance, other writers and outstanding
   Telegram updates are accounted for. Pin the exact source window.
   The read-only `plan` pins the archive generation, source hash, exact
   tool inventory hash and window deadline. The request includes the boot
   ID and both reader maps. `acquire` must durably reserve that operation at the archive, compare
   the complete source hash and both command maps, and exclude **every**
   other writer even after lock loss. Keep the reservation independently
   recoverable if the Hub hold has not yet been published. If there is
   no Hub hold, prove the untouched source and seal that reservation at
   the archive before releasing it. No timed release or automatic retry.
3. The supervisor supplies service and observation callbacks. Journal each
   operation and inspect partial effects before a return. Stop intake first,
   drain all jobs and receipts, and verify acknowledgement of the final
   offset on each bot. Preserve all three databases. Verify the three new
   snapshots before file changes. Configure only the Claude listener's
   enablement. Start consumers before pollers under the
   [startup hold](HUB_DEPLOY.md#holding-telegram-ingress-at-startup).
   Each check must independently verify the relevant roots, commands,
   monitor, service and process identities, writer exclusion and holds.
   On the new side all five pollers must hold the same inode. On return
   Controller and Codex share one, OpenCode and Antigravity each have one.
   Gateway must retain its original identity.
4. `finalize` is a read-only proposal outside the deploy lock. Bind both
   windows, both plans, the three backup hashes and both full archive hashes.
   Pin the executor identity and one fixed CLOCK_BOOTTIME deadline within
   the window and at most 300 seconds ahead. Submit the handoff once with
   a duplicate of the same open backup lock as FD 9. Close without unlocking.
   Inheritance alone cannot serialize two children. The archive must open
   an independent second lock for every writer, consume authorization
   before replacement, recheck the deadline and retain the generation
   after closure. Never dispatch from
   recovery. `settle` calls `prove` for the exact operation and SHA-256 of
   the canonical hold. Require independent persistent intent and outcome
   evidence. Bytes alone or a process exit are insufficient. Only a sealed
   cancellation excluding late writers permits restoring the original files.
   A third hash, unbound result or ambiguous receipt keeps the installation
   closed. Notify independently and retain delivery status. Reconcile
   outstanding actions and the same hold before resuming a partial return.
5. Recheck the confirmed inventory, guard and receipt under exclusion.
   The supervisor can open admission after both sides agree. Keep the
   archive reservation through reopening. Verify descriptor closure and
   a new successful Telegram poll
   by every exact PID on the clean release. Legacy Codex now publishes
   `external-ingress-codex-dm` separately. A Controller heartbeat or local
   cursor is insufficient. Older readers without that evidence require
   independent proof before qualification. Only the archive owner can close
   the reservation after checking this evidence. Keep delayed writers fenced.
   Follow [independent confirmation](#independent-confirmation) before
   allowing another change. Inspect the first regular state and workspace
   archives and recover a draft in isolation.

An accepted enable or disable is a new installation baseline. Reverse it
using the same pinned pair and a fresh operation on the latest accepted
window. A cancelled attempt with a rolled-back window needs explicit
requalification before another change. Do not bypass this fence, rewrite
journals, restore SQLite or use the generic release rollback.

### Independent confirmation

Use one qualified version throughout, including
`scripts/hub_personal_confirmation.py` and both observers' adapters.
Do not upgrade tooling mid-operation. Keep the independent alert path armed
before reservation until the final read. The archive must prevent ordinary
adoption, competing changes and every delayed writer across both decisions.
Read-only checks and capture of the verified inventory remain available.
The first regular copy must not be a prerequisite for releasing its own
writer fence. Only a read of the exact final Hub decision allows the archive
to retire that fence.

* Before opening, `settle` pins the unit map from `host.cohort(side)`.
  Each exact reader unit has a distinct positive integer `pid` and a
  distinct 32-character lowercase hex process start `marker`. Persist the
  opening independently, along with the operation and reservation generation.
* After release, `finish` reads the sealed archive closure using
  `host.closed(opening)`. This callback must be read-only, returning the
  same document on every read. The result `awaiting_confirmation` means
  closure is staged in the original hold. It never grants admission.
* An independent supervisor calls
  `confirm(path, pair, observer, consumer, operation=..., generation=...)`
  in the confirmation module. Supply independently retained arguments.
  The observer rechecks the closed document, the opening and the exact
  running processes. Its `observe(opening)` returns operation, generation,
  `opening_sha256` over the canonical opening, `released_ns` at final
  barrier release, and `polls` keyed by the same units. Each reader adds
  `success_ns` to its pinned PID and marker. Use actual Unix nanoseconds
  from the verified post-release polling evidence, never callback time.
  Require a poll after release and within 60 seconds for every process.
  Verify the boot, clean runtime and released descriptors independently.
  No observer callback may start a poll or change the archive.
* While the native hold still excludes old installers, confirmation calls
  `observer.verify_held(operation, generation, hold_sha256, receipt_sha256)`.
  The archive adapter must independently read the original reservation,
  generation, sealed binding, observations and both files under continuous
  backup and writer exclusion. Compare both SHA-256 values against the
  complete private file bytes. The canonical hold has one trailing LF and
  the canonical `personal-confirmed-<operation>.json` decision has none.
  The nested `hold_sha256` in the decision hashes the canonical object
  without LF. Never reconstruct or reissue a receipt. Refuse pending work,
  changed pins, unverified observations and temporary files. Only literal
  `True` permits the final local recheck. This callback is read-only,
  receives no writer permit and runs outside the deploy lock. Keep the
  backup exclusion through final readback, including after lock loss and
  recovery. Reacquire the locks and obtain fresh evidence before resuming.
  Measure the entire readback against the poll freshness limit during
  qualification. A timeout retains the hold and requires fresh observations.
  The deployer rechecks all three snapshots for a submitted handoff, both
  files, the current window, processes and recent polls before unlinking.
  A cancellation before handoff has no submitted snapshot set.
* After a loss, call `inspect(installation, operation=..., generation=...)`
  under its own deploy lock. A pending record with no opening requires the
  original recovery procedure. With an opening, inspect actual barrier
  and closure evidence before staging any missing closure. When staged,
  proceed only to confirmation. For `recorded`, the hold still excludes
  writers. Recheck via `confirm` to release that same hold without rewriting
  the decision. For `confirmed`, consume the saved result, never replay.
  A historical result cannot authorize changes to a newer window.
* At the independent deadline or after executor loss, `check_completion`
  uses the same arguments plus the observer. It calls the host's durable
  `alert_once(operation, generation, state)` for pending, recorded or unknown
  outcomes. The host retains delivery evidence and handles observer loss.
  Never repeat a notification with unknown delivery. Keep unknown results
  closed for inspection. Neither generic `verify` nor `supersede` is a
  recovery path. Retain the private operation receipt with its journal.

Lock contention reports `busy`. Keep supervision armed and repeat only the
inspection within its deadline. Escalate unresolved contention through the
same independent notification channel. The inspection takes the normal lock
and can initialize its private state directory. It never advances the window.

A reboot after reservation or a reader change after opening ends automatic recovery, even
when the result is already recorded. Keep the hold, preserve all evidence and
request separate requalification. Do not weaken the identity check or use a
generic override. The hold type is recorded separately before publication
so damaged contents cannot turn a personal hold into an ordinary one.
A tag without a hold blocks writers and requires inspection. Only after
held verification may the supervisor remove the tag, then the native hold.
A crash between those removals leaves the decision recorded and requires
another read of the same evidence. Only the exact saved hold qualifies as
`recorded`. An unrecognized remaining file, even readable JSON, means
`unknown`. Preserve it and the receipt, keep writers blocked and verify
alert delivery. A distinct tagged personal reservation with a later
generation permits reading the earlier result as `confirmed` without
touching the new window. The emergency release rollback
exception in ADR 0127 still applies to a prior ordinary window before a
personal window exists. Such an intervention invalidates the original baseline
and requires separate reconciliation. It does not authorize another install.
