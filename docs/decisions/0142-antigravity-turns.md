# ADR 0142 — Scoped Antigravity turns and native input

Status — source decision, installation acceptance pending.
Amends [ADR 0032](0032-durable-inbound-telegram-materials.md) and
[ADR 0107](0107-telegram-decision-for-uncertain-claude-work.md).

## Why

An attached shared language server may outlive its CLI. A successful print
response alone cannot establish that a command ran. Multiple workers and a
decision after an interrupted job both need an end to the old writer. A single
blocking JSON result also conceals progress and may combine the final answer
with earlier commentary.

## Execution

Use the official print stream and an embedded language server for each invocation.
The queued worker keeps the selected route, sandbox and accept-edits policy.
The CLI time budget is local, with five extra seconds for draining. A managed
worker puts the invocation in a unique user scope bound to its owning service.
The reader alone kills and reaps the process group. The scope must be cleaned
and observed inactive even when the CLI returns successfully. Without a verified
scope the worker offers no uncertainty decision. Missing or contradictory
terminal evidence never authorizes automatic replay.

Only a completed public agent response followed by a tool is commentary.
When the first tool has no such response, Hub may report that observed activity
once. The current job lease, native conversation and root bind each progress
item. The journal records no proof of completion from a step. The final text
comes from the last completed response checked against the successful result.
The existing progress outbox owns rate limits and final precedence.
Input streaming starts another turn per message. Later input stays FIFO.

## Data and control

Schema 66 widens the incoming file kind check in the existing migration
transaction. The spool remains private. Only Antigravity admission accepts PDF
and XLSX documents. A reader checks the original digest and size through a
pinned descriptor, verifies the format and writes a private, read-only snapshot
in the job directory. XLSX inspection is bounded central-directory metadata
only. A native reader can still encounter malformed content or prompt injection.
This is no guarantee of safe rendering, understanding or isolation from other
processes under the same user. Attachments confer no authority.

Managed local commands revalidate the session under the same lock as return.
The holder launches the pinned conversation from its resolved workspace.
The Controller rechecks the transfer snapshot, restores the writer and records
the message in one transaction. An independently launched native CLI is outside
that lock and must be closed before return. Additional slots reuse scheduler,
health, root exclusion and worker identities. One remains the default.

## Rollout and recovery

Use an Antigravity CLI with stream-json, --no-server and --sandbox support.
A local launcher must provide an operable private devpts without exposing host
devices. A root bind can mark /dev nodev. Verify a PTY round trip under the
actual launcher before changing any service policy. Keep wrapper repairs local.
Use the existing service for slot one and the Antigravity worker template for
extra numbered slots. Configure antigravity_worker_count and max_parallel_roots
together. Set antigravity_turn_seconds locally within the accepted range.

Before installing, qualify a distinct schema-66 rollback artifact, take a backup
and rehearse the migration on populated state. Roll back with that reader while
retaining state. Drain extra slots before removing their units. Revert the local
launcher independently. Keep the previous route, sandbox and credentials.
Legacy direct chats retain their separate delivery path. No automatic network
permission, MCP configuration, SDK transition or additional model route is added.

## Acceptance

Source checks and a local CLI exercise do not close Telegram acceptance.
On a qualified schema-66 installation, use a canary topic with a disposable
project. Confirm the exact model, a failing test followed by an edit and a pass,
one visible progress message, a distinct final, stop of a detached child, and
no replay after stream loss. Verify an unchanged conversation across local
resume and return, refusal while the CLI owns the lock and no summary call.
Check independent slots on separate roots and exclusion on a shared root.
Read unknown markers from PNG/JPEG, PDF, XLSX and verify a formula separately.
Check an explicit unsupported-file notice. Record results per route and format.
Verify an extended budget beyond 15 minutes and the independent outer timeout.
Keep extra slots and longer budgets opt-in. Test rollback with retained materials.
