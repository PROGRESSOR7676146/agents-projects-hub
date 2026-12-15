# ADR 0132 — One project recipient, independent topic histories

Accepted 2026-12-15. Amends [ADR 0114](0114-one-tap-new-session-with-handoff.md)
and [ADR 0131](0131-paired-handoff-rollback.md). REQ-ROUTE-001/002, REQ-CTX-009,
REQ-QUEUE-003, REQ-WRITER-001.

A Reply often refers to work done by a previous provider. It is evidence for the
current task, not a request to reopen another conversation. Maintaining two
addressable sessions also made an ordinary continuation depend on a second
model, a delivered closeout and a compatible rollback reader.

## Decision

- Select an executor for the project, not a second voice within a topic. A
  Reply supplies bounded quoted context; a bot name in prose never routes.
  Refuse a leading obsolete address to another registered provider rather
  than silently send the request elsewhere. Forwarding remains passive.
- `/agent` or explicit provider selection applies to the group's project.
  A topic-scoped test actor has no project-switch authority.
  Resume each topic's own saved session or create its own empty one. Never
  inject another topic's dialogue, change the delivery destination of accepted
  work or ask the previous model to summarize. `/new` changes only this topic.
  A provider can obtain independent review under its own project rules.
- An independent Gateway never acts on chat membership alone. If it sees first
  text before Hub binds an exact topic of a known Gateway project, it waits
  once and checks again. A still-unbound topic gets a visible refusal, not
  a model call. Both pollers refuse a foreign leading address on this path
  (the Gateway has no directory of other bots).
- Reuse existing topic selections in one SQLite write transaction. Do not
  introduce a second project pointer, schema migration or background repair.
  New topics inherit the selection. Mixed legacy selections require explicit
  resolution, not a last-write-wins migration. A busy sibling, pending typed
  choice in another topic or local writer blocks switching. In the current
  topic a new command or button withdraws the wait as in ADR 0114. Dormant sessions remain readable
  and resumable; the old storage label is not a routing mode.
- Hub productive work excludes both the same project (even separate worktrees)
  and the same canonical root (even different projects). Independent projects
  on different roots can still use existing workers concurrently. This does
  not turn an independent Gateway into a Hub worker, nor merge private chats.
- On eligible delivered handoff cards, the owner may choose another configured
  external worker. Opening the picker or going back is a keyboard edit only.
  The destination is reconstructed from the exact card, owner, topic and local
  defaults. A final choice switches the project and opens a fresh destination
  session in this topic with just the visible summary as its sole first task.
  An existing destination history is retained, not resumed into this handoff.
  Other topics keep separate histories. No model runs for switching itself.
  Ordinary options and custom text remain on the same-provider path.

## Compatibility and evidence

No new paired cards or choices. Keep the bounded compatibility reader for
already accepted waits and closeouts, including interrupted transitions;
never reinterpret their text as a new ordinary request. Old buttons confer no
new authority. Finishing an already accepted pair may leave different old
selections: notify the owner to reconcile them via `/agent` after the first
task. Do not remove retained evidence, move queued work, or roll back
live data. An older binary can still implement older routing semantics; this
source change does not qualify a release pair for unattended installation.

Exercise `test_project_agent`, `test_bounded_concurrency`, `test_session_handoff`
and the retained-pair fixtures. Before rollout, repeat with an isolated project,
two topics, a Reply to the old author, a stale press, a repeated press, a busy
sibling, a restart, and independent readback of jobs and deliveries. A passing
SQLite/transport fixture is not a Telegram or deployment result.
