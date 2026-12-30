# ADR 0143 — One persistent workspace per provider bot

Accepted. Opt-in, with separate installation acceptance.

A private Telegram chat uses the owner's numeric ID across multiple bots.
The topic key alone cannot separate their messages. Changing only the thread
would still alias message receipts, attachment paths, stop requests and outbox
records. Separate execution databases would lose queue-wide worker capacity,
writer exclusion and recovery.

For [REQ-ID-008](../product/IDENTITY_AND_INTERACTION.md), retain the shared
queue. Reserve positive SQLite chat keys with bit 62 set, outside Telegram's
52-bit ID range. Derive the other 62 bits from SHA-256 of the local agent,
numeric bot and owner. Refuse duplicate keys at configuration load. Preserve
native thread and message numbers. This key indexes state and grants no
authority. Ingress verifies the selected credential, private sender and
callback author before projecting the key. The sender resolves it against the
current local registration and routes even service notices to the registered
provider bot. Unknown keys have no destination. Real group IDs and central
bot controls keep their existing interpretation.

Each registration provides a separate, exact one-root registry. Its immutable
project ID includes the scoped key, canonical directory, device and inode.
No onboarding receipt or group is invented. The controller and workers verify
the registration independently. A new configuration cannot move an existing
topic to another root. Host permissions remain unchanged. File isolation here
means separate starting directories, subject to the existing trust model.

The controller handles routing, controls and admission. Existing state
transactions own deduplication, session replacement, provider jobs, receipts
and stops. Workers keep invocation and cleanup ownership. No schema migration
or history rewrite is required. An older binary cannot interpret a scoped
destination. Drain private jobs, notices and delivery before downgrade. See
[activation and rollback](../operations/PERSONAL_CHATS.md).

## Attended changes to an existing installation

A registered listener changes the startup barrier and the inventory an
external archive must independently verify. Ordinary amendments only change
the primary file. A worker resize requires a homogeneous release pair and
cannot preserve the separate rescue configuration after a migration.

Use a [separate attended window](../operations/PERSONAL_CHATS.md#four-bot-window)
for the narrow four-bot topology. Preserve the accepted migration plan,
including the rescue reader, and select active snapshots by kind **and**
path. A new window takes backups at the running schema. No runtime switch,
migration or database restore takes place. Protect Gateway from service
operations and transitive dependencies. Recovery is specific to this
supervisor because a release rollback cannot undo the archive's decision.

An advisory file lock alone ends with the last descriptor. Require durable
exclusion at the archive before drain. An independent observer must prove
either a committed replacement or sealed cancellation, including exclusion
of delayed writers. Until then the ingress hold survives the executor.
An accepted change requires a new operation to reverse it.

## First inbox observation

A saved cursor prevents duplicate processing. It cannot distinguish unread
legacy input from a new task. Local and Telegram clocks need not agree. Use
one empty poll at the inherited cursor after release as the first condition
for [REQ-ID-008](../product/IDENTITY_AND_INTERACTION.md). This deliberately
trades immediate availability during a busy switch for a chance to reconcile
the entire page before any work. It adds no polling to ordinary restarts.

The sole reader stores its opening phase in the existing
runtime checkpoints under the immutable personal project identity. A validated
startup hold rearms the checkpoint before release. Only an empty result and a
confirmed Telegram boundary permit the ordinary loop. An interrupted rearm, failed
write or unresolved page grants no new admission. The supervisor still owns
exclusive polling and the drained transition. No extra writer, message store
or recovery by offset adjustment is introduced.

## Late input and access to stop

A delayed update can follow an empty response. A local wall clock or an HTTP
date does not establish Telegram message order. Use a silent service message
in the same private conversation after the empty poll. Verify its author,
destination, text, date and positive ID. Both Telegram fields must increase.
A button has no tap date, so its source message must pass the same test.
This deliberately excludes ambiguous same-second messages and earlier cards.
Never resend an uncertain marker. A replacement reader cannot reuse an older
opening without a marker. The marker fits in one runtime checkpoint and is
committed before the new open phase. Older phase-aware readers reject that phase.

A failed admission keeps its cursor. A later stop cannot let earlier work
start after cancellation. Persist a stop-only pause before using the existing
topic stop transaction. A crash before that transaction permits observation at
the same cursor, and its message receipt prevents a second cancellation.
The pause also protects a mixed page from partial dispatch. First-poll blocks
remain stricter because no job should survive a drained switch.

Telegram cannot expose the next page without acknowledging the first. For a
stuck full page the sole reader can inspect the current pin using getChat.
Require a fresh owner command after a separate one-shot warning. An unconfirmed
warning disables this fallback. Do not turn a pin, a timeout or a storage
fault into authority to resume work. A failure of the shared stop store itself
still requires independent local intervention.
