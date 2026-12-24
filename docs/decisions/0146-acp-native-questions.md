# ADR 0146 — Answer one native Antigravity question in its current turn

Amends [ADR 0145](0145-antigravity-acp-queue.md) for optional elicitation
and [ADR 0097](0097-reply-choice-buttons.md) for active questions only. Source
decision, live acceptance pending.

## Why a distinct card

An ordinary final choice starts another job. A native single-select form
blocks an existing request. Turning its answer into another queued job would
leave the first one waiting. Treating the next message as that answer could
consume an independent task. The user therefore chooses a label or replies
directly to the card. The last button explains how to reply. It does not
answer the question. Plain messages stay in the normal queue.

## Scope and ownership

Set the local Antigravity agent field `acp_questions` to true only on an
already qualified ACP profile. The worker advertises forms only for Hub
group ingress with a numeric Hub bot identity and the external sender.
An eligible question has one field, two to five distinct printable labels
of at most 100 characters and a free-text alternative. Unexpected shapes,
overlap with unconfirmed steering, permission requests and protocol errors
fail closed. The CLI keeps the original deadline and stop handling.
The worker maps an index back to the original option in memory and returns
it only to the requesting native session and JSON-RPC request. Model labels
are data. No button or text answer invokes a Hub command or approves a tool.

The worker creates a random card key and a private short-lived file next to
the state database under its `.questions` directory. Each participant
serializes replacements with the Hub database writer lock, with no network
I/O inside that lock. A card belongs to one topic, job, session generation,
native invocation, bot and lease. The external sender records the attempt
before sending once. A positive message ID creates a numeric receipt in
runtime checkpoints. The Controller checks the actual bot, authorized user,
topic, session, message, current job and keyboard. A free-text Reply must
address the original message. The first accepted answer closes input.
The check mark means Hub received the answer. It does not prove model use.

## Failure and retirement

An uncertain send is never repeated. The file and SQLite receipt are not
one atomic commit. A missing receipt cannot authorize an answer. A stale
button stays inert. Replies to a recorded closed card are consumed locally.
The worker removes the answer before writing to ACP. Loss during that write
leaves the original job subject to ordinary uncertain-job recovery. A new
process never replays a form. The sender retires abandoned cards when the
lease, stop or session check fails. Only the numeric receipt remains after
cleanup, with no question, answer or native request in that receipt.

Drain active turns and disable the switch to roll back. No state migration,
new credential or polling process is required. See the
[offline exercise](../research/ANTIGRAVITY_ACP.md) and the
[live criteria](../operations/STABILIZATION_PLAN.md).
