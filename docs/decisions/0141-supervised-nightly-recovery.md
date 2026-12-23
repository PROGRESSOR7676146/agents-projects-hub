# ADR 0141 — Recover a supervised nightly release before reopening Telegram

Source profile for a qualified installation. No activation by upgrade.
Extends [ADR 0117](0117-nightly-hub-admission-evidence.md) and
[ADR 0123](0123-model-free-nightly-release-selection.md) for same-schema windows.

An installer can disappear after stopping a poller. It can also leave healthy
processes behind a polling barrier. A heartbeat cannot distinguish that state
from a working control channel. Retrying the installation could repeat an
external action or stop a restored service.

The archive runner may arm one independent observer before handing the exact
backup run to a non-restarting service. Both releases must have qualified
startup barriers. The observer may recover the newest bound window once after
proving executor and service-manager quiescence. It never launches a forward
operation. It preserves live SQLite and the existing restoration attempt guards.
Boot or native server replacement requires a separate custody check outside
this profile. A second loss during an ambiguous restoration requires inspection.

After a second loss, keep automatic recovery fenced. Once the old files and
manager reload are confirmed, an explicit local inspection can finish the
remaining service starts. Each recorded start must already have a ready
process on the original release. Preserve its invocation across the inspection.
A journal intent without a running process cannot distinguish a lost command
from a process that started and exited. Neither outcome permits a replay.
The archive decision and the polling gates still belong to the observer.

Use a distinct journal phase, `AWAITING_ARCHIVE`, after convergence with polling
held. Older readers see an unfinished window. Only the qualified tools may
operate on the installation during supervision. Keep the deploy lock out of
archive calls. The archive owner runs the finalizer with its existing consumer
interface, which can verify a same-schema manifest from the running services.
The [manual gate](0127-archive-consumer-gate-for-manual-deploys.md) still requires
an accepted window. Share its dispatch fence and strict check, keep the manual
and supervised call paths mutually exclusive and never adopt a rollback.
The baseline must still match on return.

After independent readback, record the exact process cohort and marker inodes
before removal. A restarted observer may complete the remaining removals after
the same checks. The final receipt requires released descriptors and a fresh
successful group poll. A notified failure and a later recovery have separate
one-shot delivery records. An ambiguous notification cannot repeat.

The [procedure](../operations/NIGHTLY_HUB_ADMISSION.md#supervised-recovery)
describes host duties and qualification. Existing runners keep the explicit
recovery procedure. Attended changes and migration policy are unchanged.
