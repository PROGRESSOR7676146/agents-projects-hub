# ADR 0131 — Ship a paired handoff reader before enabling its writer

Current routing: [ADR 0132](0132-one-project-recipient.md) retires new pairs; retained decisions still require a reader.

2026-12-15. Amends [ADR 0114](0114-one-tap-new-session-with-handoff.md) and
[ADR 0123](0123-model-free-nightly-release-selection.md). REQ-CTX-009, REQ-OPS-010.

## Failure

An older controller can read schema 63 and the ordinary custom-choice wait,
but not the paired selection bound to it. It can withdraw that wait and admit
the reply to the current primary instead of the chosen successor. A delivered
closeout can also wait forever for its second leg. Neither case requires a
busy worker. A start can admit a press before the monitor or the final decision;
an interrupted start can leave that state for a later recovery.

## Decision

Release 0.11.56 is a **reader bridge**. It processes earlier custom waits and
closeouts under the original owner, session, delivery and idempotency rules.
It never solicits or accepts a new paired decision, even from an old card or
a previously queued control. Satellite answers get a notice instead. Ordinary
single-session handoff stays available under the same local opt-in. This is
an artifact restriction, not a setting, clock, database lease or operator
exception. It also applies on installations that already have a capable
fallback. That temporary restriction avoids a stale permission after restart,
rollback, reinstallation or loss of the deployer.

The verified runtime's `release-info` identifies `reader` or `writer`. Before
this field existed, 0.11.54 and 0.11.55 were writers; earlier known schema-63
releases are legacy. Unknown capability refuses. A writer requires a paired
reader as the actual rollback target. Admission, application and recovery must
not substitute successful schema checks for that rule. A later writer cut
requires separate review and a compatible predecessor; do not skip the bridge
with a legacy executor. The default of `session_handoff`, stored formats,
service commands and configuration are unchanged. The release profile binds
the new source; its class alone does not attest the executor or this protocol.

When a legacy runtime is involved, inspect retained state read-only before
stopping and after quiescence. Recheck before starting old code, including
pre-cutover restoration after interruption. An unmatched selection, open
paired wait, outstanding closeout, nonterminal paired job or uncertain evidence
prevents an incompatible restart. A closed or superseded custom wait is history;
a side choice on an archived source is also history. An ordinary wait needs
its own persisted job binding. Never delete a wait,
restore SQLite, synthesize an owner reply or replay work to pass this check.
If recovery cannot establish safety, preserve the compatible reader if running,
report inspection required and use the independent recovery path.

## Verification

Cross controller start with new and late callbacks, a monitor interruption,
process loss and recovery. Exercise inherited waits on both sides, the gap
after report delivery, repeated input, normal and superseded waits, and manual
return. Verify the recipient, session and number of jobs on retained data,
not just the installed revision. An offline pass is not deployment authority.
