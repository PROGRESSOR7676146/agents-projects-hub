# ADR 0118 — A private pinned current-turn widget

Accepted 2026-11-29. The product contract is [REQ-UX-011](../product/IDENTITY_AND_INTERACTION.md).

Telegram's production HTML widgets run inside messages in a private bot chat. A pin gives the
owner a way back to the current card while each turn keeps its own reply and files in the project
topic. Telegram controls the appearance and refresh of its pinned banner.
[Telegram Widgets](https://core.telegram.org/bots/widgets#availability) ·
[Bot API](https://core.telegram.org/bots/api#pinchatmessage)

The Controller records an explicit owner selection. The external sender derives a read-only view
from the registered group's topic snapshots and delivery receipts. A single tap opens a Telegram
link. Requests from the widget, a web service and provider inference are unnecessary.
The installation owner must configure the Hub bot's numeric identity. Enabling a card requires a
direct selection by its recipient.

Schema 62 records each operation before HTTP and binds its receipt to the exact instance and
message. A switch can reuse the confirmed private message for the same bot. A new selection after
an ambiguous send may leave a historical card visible. Disabling the selection stops updates and
leaves the message in the owner's chat. Captions provide a compact text fallback. Their updates
and body edits have independent receipts because Telegram exposes separate API methods.

Migration and runtime rollback require an approved schema-compatible artifact under the existing
[release procedure](../operations/IMMUTABLE_RELEASES.md). The private client acceptance scenario
is tracked in the [stabilization plan](../operations/STABILIZATION_PLAN.md#live-acceptance-backlog).
