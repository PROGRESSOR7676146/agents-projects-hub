# ADR 0153 — Isolated recovery and durable decision feedback

Accepted 2026-12-28. Amends [ADR 0138](0138-topic-worktrees-and-steering.md)
and [ADR 0107](0107-telegram-decision-for-uncertain-claude-work.md). REQ-QUEUE-003 and REQ-QUEUE-004.

A worker losing proof of completion used to freeze even worktrees allowed
to run while that worker was writing. A held predecessor could keep the
freeze after resolution. The queue now uses the same recorded isolation proof
during admission, scheduling, hold creation, diagnostics and recovery.
A missing or inconsistent binding grants no extra concurrency. A common
root still serializes across projects. Local transfers, inline dispatch,
control fences, stop coverage and global capacity keep their own checks.

Recover saved results or verify exact terminal evidence first. A missing
final never authorizes replay. Keep accepted requests in order and preserve
prior holds until an explicit decision. Never recreate refused requests.
For a reaped process the owner may request a single inspection-first
continuation in the validated original checkout.

The decision transaction remains the only authority for new work. The
sender derives the current view from the original delivery receipt, session,
resolution, decision and linked job. It edits that message only, outside
the transaction. A restart can reconstruct the view, including for earlier
deliveries. An unavailable or deleted message cannot reverse a decision
or authorize a second send. No stored request or receipt is rewritten.

Schema 69 adds a bounded edit record per receipted card. Migration and
receipt triggers discover the same targets. Each editor reserves one
target inside a short HubState write transaction, then commits the result
by lease. A late or lost edit can repeat only that edit. Terminal views
leave the due index. Pending actions and linked jobs are rechecked.
Activation requires a backup, an independently qualified schema-69
rollback reader and live acceptance. Earlier readers cannot roll back
a migrated database.
