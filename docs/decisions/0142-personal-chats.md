# ADR 0142 — One persistent workspace per provider bot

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
