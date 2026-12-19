# Routine upkeep sweep

Status: active
Last updated: 2026-12-02

[ADR 0087](../decisions/0087-autonomous-project-upkeep.md) owns what agents
do on their own and what stays with the owner;
[ADR 0115](../decisions/0115-owner-requested-day-deploys.md) owns when a
release is deployed. This page is the procedure.
Run the sweep at the start of every assigned session, after the read order in
[AGENTS.md](../../AGENTS.md), and again before ending a session that changed
state. Keep it bounded: a sweep that finds nothing to do should take minutes.

## 1. Repository

1. List **all** open pull requests. Page through the whole list; the first page
   of a listing is not the whole set.
2. For each pull request, decide one of:
   - all commits reachable from `main`, or superseded by a merged pull
     request: close it without a comment;
   - Dependabot, only dependency declarations, lock files or pinned actions
     changed, exact-head checks green: recheck head and base, then merge with
     the expected head pinned. Do not enable auto-merge. For a major runtime
     dependency bump, read the upstream release notes first;
   - owned by this session, or in scope and ready: finish it under the
     [merge rules](../../AGENTS.md#review-merge-and-scope);
   - unique unmerged work outside the scope: leave it open and list it in the
     report.
3. Delete remote branches whose head is reachable from `main`. Keep the
   default, protected, release and recorded long-lived branches, branches with
   an open pull request or an active session, and every unmerged branch.
4. Sweep the worktrees ([ADR 0119](../decisions/0119-stale-worktree-sweep.md)):
   run `python3 scripts/prune-worktrees.py status`, then `apply`. It removes
   clean worktrees merged into `origin/main` after a day of idleness, and any
   other worktree after seven idle days, once its changes and files are
   archived and verified and its commits are kept by a branch or an archive
   ref. It leaves locked worktrees, possible Hub lanes, missing directories and
   worktrees in use, and says why. Report what it removed, archived and kept.
   To keep a worktree idle for longer, lock it:
   `git worktree lock --reason "<owner, purpose, ending event>" <path>`.

## 2. Installation

Work on the installation only when the session is assigned to it, and
coordinate with any other session that is changing it. Use only passive
checks: `status`, `doctor` and the audits. Never run a live model probe.

1. Read the private handoff and recheck its claims against the live system.
2. Resolve stale uncertain jobs and settle stale deliveries as
   [ADR 0087](../decisions/0087-autonomous-project-upkeep.md) rule 5 allows,
   through the supported commands in [queue recovery](QUEUE_RECOVERY.md).
3. Take the newest release tag on `main` as the target. Deploy it by day only
   when the owner explicitly asked to install it or to make a named change
   live on this installation ([ADR 0115](../decisions/0115-owner-requested-day-deploys.md)).
   A request to implement, test, merge, release or tag is not such a request.
   Otherwise list the waiting release in the report with a recommendation: it
   waits for the installation's scheduled deploy window, or for the owner's
   request until that unattended entry exists. Deploy only when the target
   is newer than the installed release, is not recorded as a failed target in
   the private handoff, and every condition of rule 3 holds. Follow
   [release preparation](IMMUTABLE_RELEASES.md) and the
   [Hub restart procedure](HUB_RESTART.ru.md). When a condition is missing,
   prepare it first. For example, publish the compatible rollback release and
   rehearse the rollback on a copy of the populated state. For `hub_deploy`, a
   forward schema migration requires `--rollback-release` with the target schema;
   recovery selects the runtime from the quiesced live schema and never restores
   a database backup automatically (see [deploy runbook](HUB_DEPLOY.md)). Ask the owner only
   when the missing condition is one of the reserved steps. A release that
   needs a root-owned runtime installed with `sudo` is such a step: prepare
   the rest and ask for that one command.
4. On a failed check, roll back at once and record the target as failed. If
   the rollback cannot be verified, stop all changes, keep the evidence and
   tell the owner at once.

### External backup consumers

An installation may have an external archive owner whose scheduled backup pins
Hub inputs by SHA-256 and refuses on any difference, even an approved one:

- the installed configuration and the release manifest that binds it;
- the current and rollback wheels;
- the state backup that a pinned manifest references;
- the set of Hub services and their argv;
- the schema, the database inventory and the registry path.

For a manual deploy with a described consumer, the
[archive consumer gate](HUB_DEPLOY.md#archive-consumer-gate) replaces the hand-run
hand-off steps; a hold it leaves is reported.

The private handoff names the owner's read-only check command. That command
takes no backup lock, copies nothing and contacts no remote storage, so a
session may run it.

1. After changing any pinned input, run that check in the same session and
   put its result in the report. A consumer that re-pins itself before its
   next run needs no message. When the check is not ready, the report names
   its reason and what makes it ready; tell the consumer only what it cannot
   learn itself, such as a changed service set before the change.
2. For a change to the worker inventory, use only the separately qualified
   [attended worker procedure](HUB_DEPLOY.md#attended-worker-windows).
   For ordinary configuration changes use `hub_deploy reconfigure`
   ([Hub config amendments](HUB_DEPLOY.md#hub-config-amendments)); record an
   edit already made by hand with `reconfigure --adopt`. A hand edit
   invalidates the manifest that binds the old bytes, and `hub_deploy
   rollback` then refuses the edited file. The amendment creates and verifies
   a new manifest with the same wheels and state backup; report both new
   digests from its result, configuration and manifest, for the consumer to
   re-pin. A release rollback restores the configuration from before its
   window, so the consumer re-pins after it as well.
3. Do not delete or move a state backup, wheel or manifest that a pinned
   manifest or the consumer's configuration references. Wait until the
   consumer has re-pinned and its check is ready without the file.

A refusal by the permission layer, a sandbox or a gate stops the step. Report
it and ask; never work around it.

## 3. Own leftovers

[ADR 0092](../decisions/0092-session-hygiene-and-agent-run-procedures.md):
before ending, and as soon as a task's work is merged or abandoned, remove
what this session created.

1. Worktrees under `.hub/worktrees/`, local branches and remote branches whose
   head is in `main`. Inspect tracked, staged, untracked and ignored files
   first; move evidence and work products to the private operations cache.
2. Background processes the session started.
3. In deployment kits older than the running release and its rollback
   release, only rebuildable artifacts: staged and rehearsal virtual
   environments, runtime trees and sealed bundles. Backups, journals, receipts
   and other evidence stay.
4. Record in the private handoff what is kept, its purpose and the event that
   ends it. Unrecorded leftovers older than seven days are removed by the
   sweep in section 1 (worktrees) or 2 under the same checks.

## 4. Report

Send one short report to the channel where the owner gave the task:

- what was closed, merged, deleted, resolved or deployed, as counts with
  exceptions named, including this session's own leftovers removed or kept;
- the exact revision every component runs, and the highest evidence level;
- the backup and rollback pointer, described without private paths;
- the external backup consumer's check result, when the installation has one;
- what is left for the owner, each item with a recommendation.

Then rewrite the private handoff to the current state.
