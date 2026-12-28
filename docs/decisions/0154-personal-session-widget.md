# ADR 0154 — Personal session cards

Accepted for offline implementation. Extends [ADR 0118](0118-personal-turn-widget.md)
and [REQ-UX-011](../product/IDENTITY_AND_INTERACTION.md). Client acceptance is
[separate](../operations/STABILIZATION_PLAN.md#live-acceptance-backlog).

The owner can keep the current session's state in the same private topic as
the conversation. Project selection in the central Hub chat addresses a
different conversation and remains available for compatibility. Existing
selections do not create personal cards or grant any new control.

The controller uses [the registered personal route](0143-personal-chats.md).
It deduplicates commands and opens or closes the topic's panel instance.
The sender selects scoped keys separately from groups before applying the
batch limit. It reads a consistent session snapshot and verifies the binding
before sending through the owning bot. Titles are display metadata. Neither
a transcript nor the text of a job is a source for a missing title.

Reuse the panel transaction and evidence for creates and edits. An explicit
`INPUT_MEDIA_WIDGET_NOT_ALLOWED` records the instance eligible for HTML in
the rejection transaction. An earlier rejection cannot change another card.
Unknown effects stop that instance. Native state uses message-local
[widget data](https://core.telegram.org/bots/widgets), bounded by encoded bytes.
The initial caption identifies the card. Only the body tracks live status.

Pinning is optional. Store the requested instance when opening the card.
Consume it only for the current confirmed create, before calling Telegram.
A crash after consumption may lose the pin. A missing acknowledgement is
logged and never retried. Once a call has started, closing a card cannot
recall it. Refresh and subsequent edits never request a pin.

The worker retains numeric Antigravity usage with the existing result.
A measured stream step takes priority. The fallback reads at most 64 KiB of
the session's appended log, excluding prior bytes on resume. Unsupported,
stale or incomplete observations produce no estimate. No telemetry probe
runs. Local transfer invalidates saved usage at the writer boundary.

No schema change is needed. Older senders do not separate personal and group
panel rows. Follow the [downgrade procedure](../operations/PERSONAL_CHATS.md#session-card)
before selecting one.
