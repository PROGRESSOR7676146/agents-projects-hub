# ADR 0134 — Independent topic recipients, shared writer exclusion

Accepted 2026-12-16. Supersedes the project selection and inheritance in
[ADR 0132](0132-one-project-recipient.md); amends [ADR 0133](0133-project-routing-entry.md).
REQ-ID-005, REQ-ROUTE-001/002, REQ-CTX-009, REQ-WRITER-001, REQ-OPS-010.

Changing the executor to continue one conversation must not move unrelated
conversations, interrupt an unanswered choice or make another topic unavailable.
The boundary for a conversation is its numeric topic. The boundary for writing
code is still the project and the canonical root. These are different decisions.

## Selection and admission

Reuse the topic's existing active pointer and saved provider sessions. No new
project setting, bulk command, migration or backfill. Existing selections stand;
there is no reliable way to infer a preference before an earlier bulk switch.
A first ordinary message uses Codex, not the last choice in any other topic.
An independent Gateway checks only the exact selected topic in an unambiguous
group. There is no inherited Gateway recipient to wait for on first contact.

Session controls compare the local snapshot inside the session transaction.
A switch resumes this topic's saved provider or creates a session with its defaults.
A cross-provider handoff instead archives the source and any saved destination
here, then admits the visible summary once in a fresh session under the same
transaction. A failed admission rolls the rotation back. Already delivered
choices, model-successor chains and accepted paired closeouts in other topics
are untouched. No new pairs. Scope-sensitive final buttons use a distinct stamp. Both picker navigation
buttons have new prefixes: after a rollback, the old reader cannot rebuild a
project-wide picker beneath a card that promises a topic-only switch.

Group admission rechecks the active topic, provider and session under the write
lock. Queued snapshots remain immutable. FIFO, uncertain execution, native
control, local ownership, project/root exclusion and authorization are unchanged.
This does not put an independent native Gateway under a Hub worker lease.

## Compatibility

Advertise `topic-reader` so older deployers refuse an unfamiliar transition.
A schema migration that keeps topic routing is admitted only under
[ADR 0137](0137-topic-routing-across-migration.md).
Feature-defaults epoch 5 requires an attended baseline on schema 63. No data
rewrite or restore. On return to a `project-reader`, divergent selections can
prevent a pending typed reply from reaching its session. Reuse the read-only
project-entry guard in that case, before stopping, after quiescence and before
restart. A compatible return preserves the rows; the old reader can require an
explicit project choice. Use the original window for rollback. No unattended
qualification or installed acceptance follows from passing offline fixtures.
