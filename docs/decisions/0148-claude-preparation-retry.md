# ADR 0148. One owner retry before Claude starts

Accepted for source, 2026-12-24. Implements the Claude part of
[REQ-QUEUE-004](../product/DURABLE_QUEUE_AND_CONTROL.md).

## Why

A Claude UUID can be reserved before the CLI starts. A failed preparation label
can coexist with visible output. Neither observation proves that it is safe to
run the text again. A network error, rate limit, missing result or uncertain
delivery might follow project changes.

## Decision

Only the owned runner can report a temporary launch refusal. The isolated
`--help` deadline qualifies after successful cleanup. At productive spawn only
the OS resource refusals `EAGAIN`, `EMFILE` and `ENFILE` qualify. A returned
process is outside this boundary, even before the first input write.

HubState commits a failed group request, the shared immutable preparation
ticket and a single execution notice together. No migration or retrospective
authorization is needed. The ticket's route field holds a versioned Claude
digest of the public configuration and session-store binding, plus a worker
digest of the selected endpoint and configured executable. The Controller
does not load worker credentials or assume that its executable path applies to
the worker. Credentials are never part of this evidence.

The sender renders the button through the Hub bot only for a ticketed notice.
The configured owner can press the exact delivered message in its original
topic. Its message ID identifies the control input. The existing immediate
admission transaction rechecks the source, admits one FIFO child and records
the control, parent link, ingress and queue notices. Losing the callback answer
or the keyboard edit cannot grant a second child.

The worker checks again before staging and at adapter dispatch. A later start
in the same session invalidates the old offer. The original native session
reservation survives a failed first launch. An established conversation still
requires exact resume. A closed permission host or a prepared input frame can
precede spawn. A native receipt, process observation, permission request,
linked correction or output contradicts a pre-start assertion. Contradiction
at failure commit retains uncertainty and the root hold.

A refusal of the retry itself can precede its checkpoint. Only an exact
retry-binding refusal with the child link, original ticket, matching native
reservation and no contrary evidence can count as unstarted in that case.
Any established turn still requires resume.

The retry uses no attachments, pending forwards, streamed corrections or
inherited developer Bash consent. A new grant applies from its own launch.
A job with a private rotation summary gets no offer because the summary is
specific to the first job. A retry cannot produce a further offer. Stops, failed
cleanup and delivery recovery keep their existing owners. Older runtimes
cannot authorize Claude tickets through the Codex-only path.

## Evidence

`tests.test_claude_preexecution_retry` uses local SQLite, fake Telegram and
an offline CLI fixture, including a real timed-out help process and one
productive process. `tests.test_claude_bash_grants` checks fresh consent.
Installed [acceptance](../operations/STABILIZATION_PLAN.md#live-acceptance-backlog)
remains separate.

## Installed check

In an isolated group use a disposable CLI fixture and a clean help timeout.
Check one **Повторить задание** button on the Hub notice, a duplicate press
after restart, one child and one native start. Check the child's final outcome
separately. Verify no offer after a partial response and no launch on changed
session, permission profile or route. For a missing delivery inspect the outbox.
