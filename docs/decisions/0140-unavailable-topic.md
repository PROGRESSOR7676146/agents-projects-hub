# 0140. Recover a saved answer when its forum topic becomes unavailable

Accepted for implementation on 2026-12-21. Installation acceptance is separate.

## Decision

Keep topic management in Telegram. The Bot API exposes no general topic
deletion update. Periodic probes, an additional Telegram user session and
delete rights would add cost and privilege. React to an explicit rejection
of a real final send. A missing thread is evidence about that destination
at that time. It cannot establish deletion or authorize erasure.

[REQ-QUEUE-005](../product/DELIVERY_AND_RECEIPTS.md#unavailable-forum-topic)
owns the behavior. The Controller records the author and configured Hub bot
with fresh group admission. Ordinary batched requests cannot span recipients. Passive forwarded context never assigns a recipient. No migration,
duplicate input, quote, title or acceptance actor may assign an old job to
an owner. The existing HubState transaction owns the new rows. The external
sender parks the original under its live send lease and records a private
offer atomically. The existing result-ready job continues to block just its
topic. The rejection stays distinct from an ambiguous send under ADR 0136.

A committed claim precedes the one private notice attempt. A crash after
that fence may lose the notification. An unconfirmed attempt grants no
button authority and cannot cause a duplicate. Each explicit new press can
request another visible-text copy. Exact duplicate updates are consumed
before the copy send. The original receipt ledger and spool stay intact.
The title is escaped display data and can change without changing identity.
Opening a different topic with the same name has no effect.

A missing topic may never reopen. The positively rejected outbox is failed
with its true attempt count. The job retains its result-ready barrier until
an observed owner reopen or a local delivery-control decision. An unfinished
tail prevents that decision. Resolving those jobs separately and previewing
again avoids triggering or discarding them merely to unblock a provider drain.

## Rollout and recovery

Schema 65 adds recipient and offer tables. The ordinary migration backup,
populated-upgrade check and a separate schema-65-compatible rollback artifact
are required before installation. A rollback reader must honor parked sends,
preserve private notice fences and never infer a recipient. A schema-64
reader cannot open upgraded state. No runtime cutover is part of this change.
See [queue recovery](../operations/QUEUE_RECOVERY.md#unavailable-forum-topic).

The public recovery capsule continues to describe the released 0.11.71 on
schema 64. Update the capsule only in the separately qualified release pair.
The private test fixture models an already sealed future base for rollback
generator tests. It cannot change release artifacts.
