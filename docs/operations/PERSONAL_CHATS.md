# Private provider workspaces

[ADR 0143](../decisions/0143-personal-chats.md) covers identity and queue ownership.
The optional `personal_chats` array defaults to empty. Each entry selects one
owner and one locally managed bot with an external worker. The central Hub bot,
Hermes, project groups and unselected provider bots retain their existing roles.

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
