# ADR 0152. Use the user's installed provider tools

**Direction accepted 2026-12-26. Implementation and installed acceptance pending.**
[REQ-OPS-015](../product/PERSISTENCE_AND_RECOVERY.md#13-persistence-restart-monitoring-and-recovery)
owns the outcome. The protocol below is the proposed implementation. This decision
does not authorize an installation, new privileges, a scheduler or a profile change.

## Why updates stalled

An updater that asks a pinned server what version to install cannot discover a
newer release. A terminal that advances before the worker can change shared
session data before a rollback has been tested. Requiring both to follow a
Hub-private installation also makes onboarding depend on replacing a working CLI.

This direction replaces the host-first ordering for shared Claude in
[ADR 0113](0113-claude-cli-store-and-nightly-promotion.md) and the ownership and
interactive-launch portions of [ADR 0129](0129-provider-cli-stores-and-nightly-promotion.md).
Keep their verification, admission age, profile limits, recovery and authorization
rules. Existing installations keep their current behavior until migrated.
An existing host updater can coordinate the work. A fresh installation must
also work without any particular updater, package manager or provisioning project.

## Installation and repair

1. **Discover without changing anything.** For each configured provider inspect
   the installing user's actual launcher and the service user's configured
   executable, fallback, wrappers and running process. Include version-manager
   shims and package ownership. Compare both launch contexts, including their
   search order. A WSL distribution and Windows are different environments.
   Do not source arbitrary shell startup files, run unknown candidates, copy
   credentials or accept paths from chat.
2. **Resolve the target.** Follow known launchers to the native executable and
   required helpers. Validate origin, ownership, permissions, resolved tree and
   digest under the existing trust policy before probing capabilities. Preserve
   route arguments, login, profile, sandbox and isolated homes. A matching name,
   path string or version banner alone proves nothing. Recheck identity at use.
3. **Adopt in place.** Validate the installed build in isolation with the Hub
   adapter. If the terminal and service differ, prefer the user's compatible
   build as the migration target. Do not silently downgrade either side. A
   running server needs a controlled switch even if its link already changed.
   Report missing, ambiguous, untrusted, incompatible or confined tools per
   provider, with a local remedy. Do not silently download a private replacement.
   Repeating setup on the same installation has no effect.
4. **Establish update ownership per tool.** Offer the supported choices below
   locally. Show what would change, the release channel, schedule, fallback,
   last known good version and how to disconnect. Preserve the user's command
   and an independent recovery path when Hub is stopped or removed.

| Mode | Who writes | What Hub can guarantee |
| --- | --- | --- |
| Existing installation | The user's package manager or administrator | Check on setup, before use and on maintenance. Detect changes and validate before reuse. No promise of coordinated rollback. |
| Coordinated updates | One authorized host updater, existing or supplied with setup | Stage, test, switch and roll back the shared installation together. No privileged Hub service. |

A read-only system package can be adopted. If its manager cannot stage, lock
and roll back, keep the first mode. For unattended updates prefer a supported
per-user installation accessible to the terminal and services. A machine-wide
administrator may provide a separate restricted package service. Never grant
Hub general sudo, write access to system tools or arbitrary installer commands.
Do not take over an existing updater, edit shell startup or change trust silently.

## One nightly operation per tool

    publisher -> host updater -> staged build -> isolated Hub checks
                                      | pass and idle
                                      v
                         one shared host selection
                         /           |            \
                    terminal    service/worker    fallback
                         \           |            /
                          verify actual executables
                            commit or roll back

Discover the newest eligible stable release from the official channel,
independently of the Hub release or its previous pin. Distinguish published,
installed, running, eligible and last verified versions. Show why a newer
build waits, including admission age, active work or a failed check. Preserve
the agreed one-day policy where applicable. No second delay for Hub.

- Stage alongside the active installation. Keep a verified predecessor for rollback. Disable competing self-updates only
  as part of an authorized integration. If an updater cannot be coordinated,
  report that limitation and do not offer unattended switching.
- Verify signed metadata or publisher integrity as required by each provider.
  Test the actual adapter, saved answers, continuation in both directions and
  recovery on disposable state, without inference. Test shared data on a fresh
  isolated copy before switching. Never run a candidate on the live home as a probe.
- Serialize with deploy, backup and other changes. Block new starts across
  participating entry points, wait for idle or defer. Recheck identities and
  consent under lock. Preserve the old build and a verified way back without
  restoring a backup. Record intent before changing the shared selection.
- Switch once. Where the server uses a pinned manifest, update its binding
  under the same fence and restart it in the approved window. Verify the real
  executable, helpers, listener, worker attachment and fallback before reopening.
  A failed post-check restores and verifies the previous selection and bindings together.
  An interrupted change must reconcile before new work. If rollback is unsafe
  or uncertain, keep the affected provider unavailable and report recovery.
- Recheck external upgrades, downgrades and same-version replacements before
  admitting work. In externally managed mode never overwrite the user's change.
  If compatibility is unknown, hold new Hub work for that tool and explain why.
  Never start a stale fallback. Hub upgrades and rollbacks revalidate the shared
  selection and cannot silently reinstate a bundled CLI.

## What counts as done

Start with a clean user installation and a machine with divergent versions.
Use Codex server, terminal and stdio first. Include Claude host workers in the
same policy, then OpenCode and both Antigravity launch routes. A proxy is a
separate service. Confined profiles retain their existing safeguards and must
be reported separately. No implicit conversion to a host profile.

Require evidence per provider from actual user services and commands, including
setup twice, a changed search path, a second installation, a manual update, a
busy client, a failed check, interruption during switch, verified rollback,
Hub rollback and removal with the terminal still usable. Test a host without
an external updater. Confirm the actual process and package identities after
each transition. A staged object, passing fixture, merged change or timer exit
alone never proves adoption or nightly operation.
