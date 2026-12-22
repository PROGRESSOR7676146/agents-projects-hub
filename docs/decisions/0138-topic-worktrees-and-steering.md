# ADR 0138 — Topic worktrees and input during a Codex turn

Accepted 2026-12-19. Amends [ADR 0134](0134-topic-recipients.md) and
[ADR 0096](0096-codex-full-access-profile.md). REQ-ID-004, REQ-ROUTE-010,
REQ-WRITER-001, REQ-QUEUE-003, REQ-SEC-001.

A topic already owns its conversation. A project-wide lock still left nearby
topics waiting while their agents could have worked on separate files. Raising
the worker count alone leaves that lock in place.

## Work ownership

Use the existing durable topic and lane records. An explicitly selected project
can give each fresh secondary topic a linked checkout at its first productive
admission. General keeps the project checkout. A topic's database key belongs
to the unique numeric chat and thread pair. It determines the private branch
and directory. Titles, creation anchors, forwarded messages and command
arguments cannot choose them. Branches start from the committed project HEAD,
never from an in-progress file. The operations agent integrates changes through
ordinary Git review. There is no automatic merge or reset.

Creation runs under the registry lock outside SQLite writes. Check idle
ownership both before Git and in the final write transaction. Refuse existing
paths, branches, tracked directories, unavailable roots and conflicting
connections. Never adopt or erase an orphan left by interrupted provisioning.
Validate the canonical root, linked checkout, administrative directory, reverse
pointer and exact branch before execution. Linked checkouts separate working
files. They share Git objects, refs, host privileges and external services.
The project checkout contains the ignored topic directories. General can
therefore write inside them even under a project-only write policy. Tools
must respect checkout boundaries. This is not a security sandbox.

General and independently bound numeric topic lanes in the same group
qualify for parallel queue leases. Same-root aliases, explicit legacy lanes
and unconverted secondary topics retain conservative exclusion. Local writers,
inline dispatches, held predecessors and unresolved executions keep their
existing protections. Concurrency limits still apply across projects.

### Project direct chat (amended 2026-12-23)

Requiring matching group IDs for every pair can keep a direct request waiting
indefinitely while independent topics overlap. An admitted owner direct chat
on the primary checkout may run alongside a verified group topic worktree
of that project. Match the exact nested path and numeric topic binding in
either direction. The chat and General still share one writer slot. Personal
bot workspaces, other groups paired with each other and uncertain execution
gain no exception.

Admission and execution still verify the owner, project binding and Git roots.
The lease transaction and queue explanations use the same conflict predicate.
No new persisted state, route, retry or permission is required. As with General,
the primary checkout can reach nested worktrees, so recursive edits must
exclude them.

### Existing sessions

Existing native sessions keep their original working directory. An explicit
local transition can retire the exact idle active generation and saved peers,
retain their history and start a fresh generation on the new checkout. A
changed selection or pending work prevents the transition. Removing the
project from the opt-in list stops new creation and preserves existing lanes.

### Optional context on local rotation

An explicit local summary can carry decisions across a directory change
without moving a native thread. Store it privately beside the database under
the random successor ID before committing the binding. A failed commit leaves
an inert file. Keep the note outside the project, queue input and visible
journal. The external worker checks its binding and the first durable job
sequence when building the prompt. A restart or another queued message
cannot claim it for another job. The note grants no execution authority.

This optional context is disposable. A missing note or a compatible older
reader loses only this hint. A malformed or unsafe note refuses use. This
keeps rollback on schema 64 and avoids a second delivery or consumption
transaction. The storage epoch advances for the new private file.

## Follow-up input

Socket-backed Codex with the explicit local full profile can accept the next
compatible text through the running turn's control observer. Require an exact
fresh active observation, worker and child leases, unchanged authority and
current root. Check for a stop during validation and immediately before sending. A stop
that arrives after this final check can race the RPC. It still covers the
running turn and cannot retract an accepted correction. An explicit rejection or missing proof
before transmission leaves the input queued. After a possible send, an
ambiguous receipt prevents replay. A matching turn receipt confirms acceptance
only. No approval response, provider switch, prompt simulation or new
permission is involved.

## Rollout

The SQLite schema stays unchanged. The storage epoch advances because
nested lane paths require a compatible
reader for rollback after the first binding. An older reader refuses the
nested path. Qualify the reader and rollback before enabling creation. See
[queue operations](../operations/QUEUE_RECOVERY.md#automatic-topic-worktrees).
