# ADR 0149. Serial Claude corrections in one invocation

Accepted 2026-12-24. Amends the single-correction limit in
[ADR 0083](0083-durable-claude-corrections.md). The contract remains
[REQ-ROUTE-010](../product/IDENTITY_AND_INTERACTION.md).

## Decision

Waiting for a second launch can make a clarification arrive after the work it
was meant to change. Sending several outstanding corrections at once can
produce a combined replay that no longer matches either submitted text.
Keep the first correction window open as before. Claude may buffer the
initial replay until its first response. From the second correction onward,
require exact, persisted replays for all prior inputs before reserving another.
This proves input identity and order only. It cannot establish model intent.

Allow eight corrections per launch. This bounds extra payload to 160,000
characters under the existing per-job limit and bounds settlement work in
the result transaction. A batch counts as one correction. Do not skip an
incompatible FIFO head. The first result closes admission, so only the last
correction can cross that boundary. At most two native results are needed.
The parent keeps its original tool policy, session, writer, deadline, process
and cleanup. No new flag, background writer or provider call is introduced.

## Persistence and failure

Schema 68 rebuilds only the child ledger in the migration runner's existing
backup and transaction boundary. It copies the original rowids and all fields,
including unresolved submissions. The child key and input UUID remain unique
and immutable. A partial unique index admits only one unacknowledged child per
parent. Replacement guards cover that index too. Topic sequence gives input
order, so no second counter or historical receipt inference is needed.

HubState owns the transaction. ClaudeCorrectionState skips only the parent's
own reserved children, checks the bound and receipts again, and settles every
lease with the result and outbox. Heartbeats and parent-only recovery retain
their existing owners. The worker revalidates the root for each reservation.
If an optional claim fails, earlier confirmed children do not prove the latest
commit succeeded. Only a successful read proving no pending reservation allows
FIFO fallback. An ambiguous commit or missing receipt preserves uncertainty
without replay. A failure on the last lease rolls back the whole settlement.
Each unresolved job still needs its own resolution.

## Acceptance and rollback

[Offline checks](../testing/CLAUDE_STREAM_INPUT.md) exercise serial writes,
late input, missing proof, stop and recovery. The migration is a table rebuild.
The additive rollback generator cannot qualify it. Before installation, review
a distinct schema-68 rollback that reads and settles every existing child but
limits new admission to one. Rehearse both directions on populated copies,
including a pending last receipt, saved completion, a later queued job and
unchanged recovery decisions. Require matching archive coverage and installed
Telegram checks. A schema-67 reader cannot serve as runtime rollback.
