# ADR 0133 — Finish open handoffs before entering project routing

2026-12-15. Amends [ADR 0131](0131-paired-handoff-rollback.md) and
[ADR 0132](0132-one-project-recipient.md). REQ-OPS-010, REQ-CTX-009.

With different executors in two topics, the new controller refuses ordinary
text until the owner resolves the conflict. If one topic already awaits a
custom reply, switching from its sibling is blocked and switching from that
topic withdraws the wait. A delivered paired closeout can also change one
topic on the next poll, after a check found no conflicting executor.

Use the existing read-only transition guard, not a special input route or a
repair of saved selections. On first entry from topic routing, require no open
handoff text wait anywhere and no outstanding paired closeout, even on idle
queues. This can delay an unrelated project once, but needs neither a second
routing implementation nor predictions about the next poll. The latest opening
in each numeric topic supersedes all previous ones, even if now closed. Age
never closes it. A side selection alone is not a text wait. Retain the stricter
legacy rollback checks. Unknown evidence refuses entry.

The verified runtime advertises `project-reader` in `release-info` instead of
`reader`. Both read old pairs and refuse new ones. A distinct value makes the
reader-bridge deployer refuse an entry it cannot check. Check at ticket issue,
before stopping and after quiescence. A late refusal uses normal recovery to
the previous compatible runtime, not an automatic retry or database restore.
Do not combine this change with a schema migration: its prepared rollback
runtime is not evidence of the installed routing mode. Use the original rollback
window for a return, not a reverse deploy. Neither recovery nor updates between
project readers require ordinary waits to drain. This grants no schedule or
unattended release eligibility.
