# ADR 0119: Stale worktrees are archived and removed by every sweep

Status: accepted
Date: 2026-12-02
Owner: repository owner
Amends: [ADR 0087](0087-autonomous-project-upkeep.md) rule 4 (only clean and
merged worktrees) and [ADR 0092](0092-session-hygiene-and-agent-run-procedures.md)
rule 4 (unrecorded leftovers)

## Context

ADR 0092 made each session remove what it created. Within a month the primary
checkout had 53 linked worktrees again. Almost none met the removal condition
of ADR 0087 rule 4: most held uncommitted edits, or their branch had reached
`main` in another form, such as a squash. Removing such a worktree meant
judging it by hand, and no session did. On 2026-12-02 the owner had them
archived and removed, and decided that copies must not pile up again.

Three facts limit what a sweep may touch. The Hub creates a parallel lane as a
worktree next to the project root (`<root>-<lane id>`) and refuses that lane's
turns when it disappears. `git worktree remove` that hits a read-only
directory drops the registration but leaves a half-deleted directory. And a
worktree holds state outside its files: an index that can differ from both
the head and the files, and a reflog of commits no branch may hold.

## Decision

1. `scripts/prune-worktrees.py status` lists every linked worktree with what a
   sweep would do and why; it changes nothing. `apply` does it. Each session's
   upkeep sweep runs it at the start, without asking, and reports the result.
2. **Clean and merged:** no staged, unstaged or untracked change, head
   reachable from `origin/main`, idle for at least a day. The worktree is
   removed; its branch stays.
3. **Idle for seven days,** whatever its state: the staged and the unstaged
   changes go to two patches, untracked files and ignored files that cannot be
   rebuilt (anything outside virtual environments, `node_modules` and tool
   caches) go to an archive in the private operations cache. The head plus the
   patches must rebuild the exact index and worktree trees, and the archive
   must hold every listed file, or nothing is removed. The head and every
   reflog commit that no branch, tag or `origin/main` holds get a ref under
   `refs/archive/worktrees/`. Right before removal the sweep takes the
   worktree's state again; any difference keeps the worktree.
4. Idle time is the newest change among the worktree's Git metadata (head,
   index, reflog), its changed tracked files and the files it would archive.
   Reading never refreshes an index, so a sweep does not make a worktree look
   used.
5. **Never removed, only reported:** the primary checkout; a worktree locked
   with `git worktree lock` or named with `--protect`; a possible Hub lane,
   that is `<worktree>-<lane id>` next to any listed or protected worktree; a
   missing directory, whose registration may still hold staged work; a
   worktree any visible process uses as its directory or has a file open in;
   one with a Git operation in progress, unmerged index entries, submodules,
   a nested repository, index flags or configured clean filters that can hide
   changes, a read-only directory or one owned by another user, or more than
   200 MB of patches and files to archive.
6. The lock is how a worktree that must stay idle longer is kept; its reason
   names the owner, the purpose and the event that ends it. A note in the
   private handoff alone does not protect a worktree from the sweep. A Hub
   project root that is a linked worktree must be locked.
7. The archive and the refs are not deleted automatically. Deleting them is a
   permanent deletion of unmerged work and stays the owner's decision under
   ADR 0087.
8. The commit gate prints one line when more than ten worktrees are linked,
   so a session that skipped the sweep still sees the pile.

**Owner reservations.** Removal under rule 3 is not a permanent deletion:
every removed change, file and commit stays restorable. Restoring it is a
routine Git operation in a new worktree (`git worktree add` at the recorded
head, `git apply` of the patches, unpacking the archive, as the archive's
`meta.json` lists). It is not a restore of installation state from a backup,
which ADR 0087 reserves for the owner, and it touches nothing the
installation runs on. The owner made this exception on 2026-12-02.

## Consequences

- Accumulation is bounded by the activity of the last week instead of by each
  session's discipline. Sessions still remove their own worktrees under
  ADR 0092; the sweep is the backstop.
- A session that returns after more than seven idle days finds its worktree
  gone and restores it as above. A branch whose tip moved since is switched
  to only after comparing it with the recorded head.
- The process check sees only processes whose links this user can read, and
  an agent session between turns has no process at all. The idle thresholds,
  the fresh state check and the lock are the protection; the process check is
  an extra one.
- Old Hub lanes, missing registrations and the other kept kinds can still
  pile up. The commit-gate count makes them visible; they are removed by hand
  or through the Hub.
- Archives accumulate in the private cache. The 200 MB limit bounds each one;
  their retention is the owner's decision.
