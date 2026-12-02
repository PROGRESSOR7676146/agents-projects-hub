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
judging it by hand, and no session did. The owner had them archived and
removed on 2026-12-02 and decided that copies must not pile up again.

Two facts limit what a sweep may touch. The Hub creates a parallel lane as a
worktree next to the project root (`<root>-<lane id>`) and refuses that lane's
turns when it disappears. And `git worktree remove` that hits a read-only
directory drops the registration but leaves a half-deleted directory behind.

## Decision

1. `scripts/prune-worktrees.py status` lists every linked worktree with what a
   sweep would do and why; it changes nothing. `apply` does it. Each session's
   upkeep sweep runs it at the start, without asking, and reports the result.
2. **Clean and merged:** no uncommitted, staged or untracked file, head
   reachable from `origin/main`, idle for at least a day. The worktree is
   removed; its branch stays.
3. **Idle for seven days,** whatever its state: uncommitted changes go to a
   patch, untracked files and ignored files that cannot be rebuilt (anything
   outside virtual environments, `node_modules`, caches, `build` and `dist`)
   go to an archive in the private operations cache. The patch must apply to
   the head commit and the archive must list every file, or nothing is
   removed. A head that no branch or tag holds gets a ref under
   `refs/archive/worktrees/`. Then the worktree is removed. A missing
   directory is pruned the same way.
4. Idle time is the newest change among the worktree's Git metadata (head,
   index, reflog) and its changed and untracked files. Reading never refreshes
   an index, so a sweep does not make a worktree look used.
5. **Never touched, only reported:** the primary checkout; a worktree locked
   with `git worktree lock`; a Hub lane path, which only the Hub lane cleanup
   removes; a worktree any process uses as its directory or has a file open
   in; one with a Git operation in progress, a nested repository, a read-only
   directory or more than 200 MB to archive. The lock is how a worktree that
   must stay idle longer is kept; its reason names the owner, the purpose and
   the event that ends it.
6. The archive and the ref are not deleted automatically. Deleting them is a
   permanent deletion of unmerged work and stays the owner's decision under
   ADR 0087.
7. The commit gate prints one line when more than ten worktrees are linked,
   so a session that skipped the sweep still sees the pile.

This is not a permanent deletion under ADR 0087: every removed edit, file and
commit stays restorable from the archive and the ref.

## Consequences

- Accumulation is bounded by the activity of the last week instead of by
  each session's discipline. Sessions still remove their own worktrees under
  ADR 0092; the sweep is the backstop.
- A session that returns after more than seven idle days finds its worktree
  gone and restores it: `git worktree add` on the branch or archive ref, then
  `git apply` the patch and unpack the archive (the archive's `meta.json`
  names both).
- Old Hub lane worktrees and the other kept kinds can still pile up. The
  commit-gate count makes them visible; they are removed by hand or through
  the Hub.
- Patches and archives accumulate in the private cache. They are small by
  construction (the 200 MB limit); their retention is the owner's decision.
