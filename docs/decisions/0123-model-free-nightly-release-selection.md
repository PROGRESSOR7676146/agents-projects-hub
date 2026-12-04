# ADR 0123 — Model-free selection for the next backup window

Accepted design on 2026-12-04. Activation requires a qualified toolchain and archive consumer.

## Decision

The evening preparation and the overnight switch are separate operations. The
selector considers the highest stable numeric version tag reachable from main.
A missing publication, an unverifiable build or a transition outside the
admitted profile produces an explicit skip for that night. Looking further
back for an easier target would silently change what release the owner gets.
A release already running needs no preparation.

The publisher binds the asset catalog to the exact successful release workflow
run in the source repository. The planner verifies the downloaded catalog
against that independent evidence before using any candidate code. It requires
a positive compatibility declaration shared by installed and target releases,
unchanged storage, configuration and service contracts, same-schema runtime
rollback, a verified recovery guide, and a rehearsal with the exact wheels.
The publisher binds that declaration to reviewed source inputs, so a changed
default cannot inherit it. Ordinary version stamping needs no new declaration.
The sealed kit must itself have been qualified for the same contract, dependency
lock, schema and unit inventory. Unknown evidence requires an attended install. A bootstrap release predating
the declaration or provenance evidence uses the attended installation path.

A qualified sealed set supplies the planner, ticket reader, executor, observer
and Python runtime. The archive runner independently pins this set. A fresh
selection expires within one local backup window. Under a short common lock
the selector atomically publishes and the archive owner snapshots once before
starting backup. The runner retains that snapshot through completion and recovery.
A stale, missing or unrecognized selection permits the ordinary backup alone.

The archive owner keeps the morning report outside the Hub restart set.
Installed means an independently observed accepted switch and a final
successful check of the new archive inputs. Rollback, interruption or
uncertain downstream adoption retains evidence and pauses future switches.
Only an attended resolution can clear the pause. Evening preparation never
changes it. Existing daytime install authority and recovery remain as defined
in [ADR 0115](0115-owner-requested-day-deploys.md).

## Qualification

Before activation, exercise the same sealed set with the archive producer on
an isolated stand, including a busy monitor, interruption, successful rollback,
lost executor output, independent observation and downstream adoption. Keep
private receipts for the first real preparation, backup, switch, observation
and re-pin. The generic executor contract remains in [ADR 0117](0117-nightly-hub-admission-evidence.md).
