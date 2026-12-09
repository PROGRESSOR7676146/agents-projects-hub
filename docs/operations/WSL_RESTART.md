# Pausing Hub for a WSL restart

Decision: [ADR 0125](../decisions/0125-wsl-restart-pause.md). The caller is
the installation's scheduler or archive owner, usually a Windows client. No
step needs the owner.

A scheduler may leave `XDG_RUNTIME_DIR` unset. The command then uses
`/run/user/<uid>` to reach the caller’s systemd user manager.

Run every verb with the installed runtime's Python and the release tool's
installation file, for example:

```bash
RUNTIME=/home/example/.local/share/agents-projects-hub-runtime/releases/REVISION/venv
"$RUNTIME/bin/agents-projects-hub-wsl-pause" check \
  --installation /home/example/.config/agents-projects-hub/hub-deploy.json
```

| Verb | Effect | Exit codes |
| --- | --- | --- |
| `check` | reads only | 0 a drain would start now, 2 busy, paused, upgrading or a unit inactive |
| `drain [--wait-seconds 1800] [--resume-after-seconds 5400]` | waits for quiet, stops Hub | 0 stopped, 2 refused and Hub running, 3 partly stopped |
| `resume` | starts Hub units again (idempotent) | 0 running, 3 a unit did not start |
| `verify` | after the restart, waits up to 15 minutes for Hub to come up | 0 verified, 1 a problem is listed |

Sequence:

1. Optionally `check` a few minutes before the slot.
2. `drain`. On exit 2, cancel the restart: Hub is running as before. On exit
   3, do not restart and report to the Hub topic.
3. On exit 0, run `wsl --shutdown` within the printed
   `shutdown_within_seconds`, counted from the end of `drain` (the printed
   `shutdown_before` is the same moment in UTC), then do the host work. If
   that time has passed, run `resume` instead and retry another day.
4. If the host work touched the distribution's virtual disk (for example
   compaction), check its file system **before** booting it: attach the
   disk to a helper distribution with `wsl --mount <disk> --vhd --bare`, run
   a read-only `e2fsck -f -n` on it there, then `wsl --unmount <disk>`. Only
   a clean result allows the boot; otherwise do not start the distribution
   and report to the Hub topic. Hub needs no hold for this: nothing of Hub
   runs until the distribution boots.
5. Start WSL, then `verify`. Hub units start at boot by themselves. On exit 1, report
   `verify.json` to the Hub topic. Do not restart or repeat anything.
6. If the restart is cancelled after a successful drain, run `resume`. If
   nobody does, the transient resume timer starts Hub after
   `--resume-after-seconds`.

The receipt, a refused drain and the verification result are written as
`wsl-pause/receipt.json`, `wsl-pause/drain-refused.json` and
`wsl-pause/verify.json` under the installation's `ops_dir`. `verify` fails
when the host was not actually restarted since the drain. Do not run
`drain` from a Hub-hosted turn: that turn keeps Hub busy, so the drain can
only time out.

## Release acceptance of the resume timer

The timer's run is bound to its pause: `resume --pause-id ID` with an ID that
is not the current pause answers `NOTHING_TO_RESUME` and changes nothing, and
with the current ID it resumes Hub once. A release that changes this command
keeps both checks in its acceptance. The stale-ID check is safe on a running
Hub and may run at any time. The matching-ID check needs a real pause, so it
belongs to a scheduled restart window, never to a daytime test. If the timer
cannot be armed, `drain` refuses before stopping anything (exit 2, reason
`could not arm the resume timer`).
