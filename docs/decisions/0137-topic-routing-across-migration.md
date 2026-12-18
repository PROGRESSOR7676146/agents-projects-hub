# ADR 0137 — Keep independent topic routing across a schema migration

Accepted 2026-12-18. Amends the compatibility section of
[ADR 0134](0134-topic-recipients.md) and narrows the migration rule of
[ADR 0133](0133-project-routing-entry.md). REQ-OPS-010.

## Why

ADR 0133 and ADR 0134 refuse every schema migration that involves a project
or topic reader. In a migration the deployer compares the prepared rollback
build with the candidate, and that build does not prove which routing is
installed. The rule therefore also refused a change that keeps topic routing:
a schema-63 topic reader upgrading to a schema-64 topic reader with a
schema-64 topic-reader rollback. No schema-64 release could be installed.

## Decision

In a migration from schema 63, the deployer also reads the capability of the
installed runtime. It uses the same exact clean `release-info` identity check
as the other two. Admission continues only if the installed runtime, the
rollback runtime and the candidate all report `topic-reader`. Routing then
stays the same on the way forward and on rollback. No selection changes, so
no data check is needed beyond the one that already applies to same-schema
topic windows.

The deployer checks again at the same points as before: before stopping and
after quiescence. Every other migration involving a project or topic reader is
still refused, including a missing or unknown installed capability. Entering
or leaving project or topic routing still needs its own attended same-schema
window, and a return still uses the original rollback window. Installed
evidence is not accepted for a same-schema window, where the previous runtime
is already the installed one. Nightly and owner-command admission are
same-schema only and do not change.

## Consequences

A schema-64 topic-reader release can install over a schema-63 topic reader
with an attended forward migration and a bound schema-64 topic-reader
rollback release. The deployer must come from a release that contains this
rule; earlier deployers still refuse. Offline fixtures do not prove installed
acceptance.
