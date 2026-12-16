# ADR 0135 — One owner message requests one prepared Hub installation

Accepted 2026-12-16. Amends the trigger in the [restart procedure](../operations/HUB_RESTART.ru.md),
not the gates of [ADR 0115](0115-owner-requested-day-deploys.md). REQ-OPS-010.

A shared provider server is not a child of the worker that owns a turn. A
staging path in a prompt proves neither the sender nor the destination. Moving
conversations to a different provider to obtain a particular process tree is
not an installation protocol. Requiring a second button would add another
stateful decision without addressing this provenance problem.

Use the original, fresh Telegram command at the central Controller. No model
interprets it. A local opt-in pins one owner and one registered project topic.
A separate, supervised installer must already have one independently qualified,
expiring plan for the latest stable release. Only that exact release can match.
A short patch number never changes the running major or minor version. Do not
resolve “latest” from user input or queue a request for a future plan.

The Controller claims the Telegram message through `HubState` before local I/O.
The installer checks the kernel peer against an independently pinned running
Controller incarnation and offers its plan over one private Linux sequenced
packet connection. A fresh challenge binds both responses to this connection.
The installer durably fences the bot/update and plan separately with exclusive
private files before the Controller sends its notice. The second response
requires a positive receipt for the exact bot, text and numeric destination.
The installer records that evidence, rechecks identity, expiry and plan, and
hands the request to its fixed reviewed launch routine, once, in memory.
The files are evidence, never a mailbox. Losing a request is preferable to
restarting services twice. A partial fence can require a newly qualified plan.
No SQLite migration, provider job, release selection change or extra poller.

This is a trusted personal installation (ADR 0072), not proof against a
hostile process with the same UID. The listener, pinned Controller identity,
validated plan, independent observer and maintenance executor belong to the
installation, not to Telegram or a provider. The feature is off by default.
An existing approved path must install the first supporting release. Source
publication neither installs a listener nor activates the route. The old
worker-owned path retains its original proof requirements.
