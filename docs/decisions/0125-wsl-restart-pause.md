# ADR 0125: Pause Hub for a host restart

Status: accepted, 2026-12-05 (owner decision 2026-12-05). Source
implementation is separate from installed acceptance.

## Context

The host of a WSL installation has to be restarted from time to time, for
example to compact the virtual disk. `wsl --shutdown` stops every service at
once: a provider turn in progress is interrupted, an answer being sent ends
uncertain, and Gateway work is cut off. Until now the only safe stop was a
release window, which is bound to a release plan and cannot leave Hub stopped
across a host restart. The owner asked for a reusable stop mechanism that the
archive owner's Windows client can run on its own schedule (2026-12-05).

## Decision

`agents-projects-hub-wsl-pause` (module `hermes_codex_router.wsl_pause`) is a
model-free local command with four verbs, all reading the installation file
the release tool uses (`restart_order`, monitor units, state database):

- `check` only reads: activity, Gateway idleness, unit states and counters.
- `drain` waits up to `--wait-seconds` until Hub is quiet with the same
  predicate as the pre-window quiescence gate (provider work, non-Telegram
  writers, sends in progress, approval waits) plus Gateway idleness; an answer
  due within two minutes defers it for at most two minutes. It then arms a
  transient resume timer, stops the monitor timer and the `restart_order`
  units in reverse order (controller first), and before each stop waits for
  work admitted earlier to finish. Every unit must report stopped. If anything
  fails, it starts every unit it stopped and refuses (exit 2); if that restart
  also fails it exits 3. A successful drain writes a private receipt with the
  boot ID, the revision and the delivery and uncertainty counters.
- `resume` starts the units again in `restart_order`; it is idempotent.
- `verify` runs after the restart: every unit active, the revision converged on
  the paused revision, no unresolved uncertain execution or stalled work, and
  no growth of unknown deliveries since the drain.

No hold survives the host restart. Enabled units start at boot as usual and
`verify` checks them. Queued Telegram updates wait in Telegram. The transient
resume timer disappears with the host, so it only restarts a pause that was
never followed by a restart (default 90 minutes).

## Consequences

- A host restart no longer interrupts work. If Hub stays busy, the drain
  refuses and changes nothing, and the archive owner postpones the restart.
- A hold that survives boot was rejected. It would need changed unit files or
  enablement, and a hold someone forgets to release leaves Hub dead with no
  chat path to notice. The receipt plus `verify` gives the post-boot check
  without that failure mode.
- A provider turn that needs an approval answer cannot finish once the
  controller is stopped. The drain then times out and restores Hub.
- The external caller owns the schedule, the `wsl --shutdown` itself and the
  disk work. Hub owns the drain, the resume and the verification.
