# tlive approval evidence and independent Codex lifecycle

Status: source candidate. Owner: Hub maintainer. Last verified base: `19e9c2704119e71deabcd59ea4c331a00cac54c6`.
Next trigger: independent exact-candidate review and canonical/hosted gates,
then separately authorized migration and live acceptance. Closure remains open.
The behavior is owned by [REQ-OPS-005](../product/PERSISTENCE_AND_RECOVERY.md)
and [ADR 0073](../decisions/0073-tlive-approval-evidence-and-server-custody.md).

## Offline source gate

Use the pinned archive, combined patch and build/test command in
[integration instructions](../../integrations/tlive/README.md). The owning CI
`tlive` job verifies the archive before extraction, applies the patch, builds and
executes the carried Node regressions, protected-host smoke and IPC adversarial
suite. Tests use fictional providers/adapters. IPC tests require socket binding;
a sandbox refusal is a failed/unavailable check, never a skip or passing E2E.
Focused Python selectors are `tests.test_tlive_extension`,
`tests.test_approval_surface`, `tests.test_approval_surface_state`,
`tests.test_approval_surface_monitor`, `tests.test_approval_surface_ipc` and
`tests.test_codex_server_service`, `tests.test_unix_listener_custody` and
`tests.test_maintenance_window`, plus `tests.test_unix_socket_diag`,
`tests.test_codex_restart_context` and `tests.test_codex_listener_observation`.
The published npm archive lacks tsconfig and plugin-lock tooling, so this is not
a full upstream typecheck/test claim. Dependency resolution is separate from
source-byte verification; CI installs dependencies with lifecycle scripts disabled.
The IPC suite starts at umask 022, applies the production drop-in umask, and
keeps Node asynchronous while a Python child parses fictional native frames
through `normalize_codex_activity`/`CodexActivityEvent` and `approval_metadata`.
It reads the actual daemon socket through `read_snapshot` and `assess_surface`,
requiring sent=1 for numeric and string request IDs, distinct typed identities,
private ownership/modes, matching config/socket paths and newline framing.
A passing run establishes agreement for supplied companion frames. Native
request-ID parity between separate app-server connections remains live acceptance.

Hub monitor output includes aggregate `approval_surface` counts when tlive
recovery is configured. It reads only `daemon.sock` beside that explicit tlive
configuration; it does not open the configuration or signing keys. A private
canonical parent and owned socket are required. The response budget is two
seconds and 128 KiB; snapshots older than five seconds, truncated output, changed
socket inode and malformed identities remain unknown. A native wait receives
30 seconds of initial diagnostic grace; a matched snapshot also preserves the
actual configured send grace (bounded to one day). Neither grace claims delivery.
A missing snapshot cannot establish recovery. An unchanged actionable condition
uses the existing operational-alert episode; it re-arms after confirmed recovery.

## Check whether maintenance controls itself

Before planning a Codex server restart, identify the actual listener, its owning
process and executable, and the manifest's pinned executable separately. A failed
owning service does not mean the socket is unused, and an empty Hub queue does not
mean native clients or the current agent turn are absent. Record any mismatch in
the private handoff; never copy deployment identities into this repository.

For an already identified same-UID listener descriptor holder, the passive
diagnostic below accepts a canonical socket or one direct leaf alias. It checks
kernel listener ownership and process incarnation around the ancestry read.
On Linux it holds a process descriptor (`pidfd`) and watches the socket, alias
and their ancestor directories for moves or loss with inotify. A temporary
rename followed by restoration invalidates the result even if both endpoint
checks agree. Unavailable evidence, a linked parent or a chain of aliases
returns `unknown`. A Python build without `os.pidfd_open` can use libc's same
operation; a denied call is not retried. This short observation does not prove
exclusive ownership, detect mount changes or every descriptor transfer, or
remain valid after it ends. It neither connects nor invokes a provider:

```sh
python -m hermes_codex_router.codex_restart_context /home/example/.codex/app-server-control/app-server-control.sock 12345
```

`dependent` means the diagnostic observed itself inside that holder's process tree:
stopping that server would interrupt the agent performing maintenance. A reusable
independent native-server restart operation is not yet available; the
[owner-step defect](OWNER_STEP_DEFECTS.md) tracks the missing executor and observer.
Until its reviewed, reusable removal change lands, stop the automated restart:
do not arm or start an improvised executor or observer, or reuse a consumed one.
Report the dependency and retain effect-free preparation and rollback evidence;
development and offline verification of the missing operation may continue.
`not_observed` is only an ancestry
observation: a client can depend on the server over a socket without being its
descendant, and PID namespaces can hide ancestry. It is not proof of independence,
an idle turn, delivery, closed clients or permission to restart. `unknown`
means the process, namespace, listener or socket evidence was unavailable or
changed; obtain the required host-level evidence rather than treating it as idle.

The existing `codex_rollout_completion` reader is a bounded, private native-turn
observation. It is not a delivery receipt, a client-drain proof, or an authorization
to start a server. Model-free maintenance and observation never invoke inference.
An existing owner authorization persists only for the same approved target,
artifacts, maintenance scope, window and rollback across the handoff; it does not
replace any gate or authorize expanded scope. For this dependent case, it applies
only to the reviewed executor delivered by the removal change, within the approved
window. Do not ask again merely because the same authorized operation needs an
independent executor.

## Explicit independent-server migration

This procedure is local operator work. Source publication does not authorize
service actions, native calls, credential access or state mutation. Preserve
private exact-source, backup and rollback receipts outside Git.

1. Pin the candidate and compatible rollback artifacts, the native executable,
   Codex HOME, owning control socket and tlive daemon. Pin the actual native
   Codex binary, never a mutable npm wrapper whose vendor binary/PATH can change.
   Record attach-only source revision, archive/combined-patch manifest hashes,
   verified apply/build results and exact compiled daemon hash privately for
   both candidate and rollback. The service manifest pins the compiled artifact,
   not a source file or version label. Pinned runtime files must be read-only.
   Verify effective service units and namespace/force-free settings. Inventory all clients,
   worker slots, pending approvals, retained control sends and outboxes. Close
   native interactive clients explicitly. A green doctor or an idle heartbeat
   cannot prove this boundary. Use the existing worker drain procedure plus exact
   terminal/control and history evidence; unknown native controls block migration.
2. At a separately approved idle boundary, close admission and stop the old
   client/old server through their actual service ownership. Confirm original
   process incarnations and cgroup have exited and retained native history is
   intact. Do not use arbitrary process kills, SIGKILL or automatic retry.
   A leftover socket requires the separate owner-only procedure below; the
   automatic start guard preserves the path and refuses it.
3. Prepare a private mode-0600 `codex-server.json` with this shape (all values
   below are fictional placeholders):

   ```json
   {
     "version": 1,
     "hub_git_sha": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
     "state_path": "/home/example/.local/state/agents-projects-hub/state.db",
     "codex_home": "/home/example/.codex",
     "socket_path": "/home/example/.codex/app-server-control/app-server-control.sock",
     "codex_binary": {"path": "/home/example/runtime/codex", "sha256": "REPLACE_WITH_EXACT_SHA256"},
     "tlive_daemon": {"path": "/home/example/runtime/tlive/dist/src/tlive-daemon.mjs", "sha256": "REPLACE_WITH_EXACT_SHA256"}
   }
   ```

   The guard opens only existing current-schema Hub state read-only. It refuses
   queued/in-flight work, unsettled control owners, read claims except those
   left on final jobs, local writers, existing sockets or same-UID app-servers,
   unknown process custody and pin mismatches. Fresh server creation is independent of historical
   delivery and execution uncertainty; it never resolves, resumes, replays or
   confirms either. Jobs, delivery records and control fences remain intact.
4. Stage the independent unit (the bootstrap installer only copies it and
   refuses existing installations) and explicitly install the reviewed
   `systemd/tlive.service.d/30-external-codex.conf` opt-in
   in the operator's unit drop-in directory. Preserve any stronger local
   namespace/permission restrictions. Verify effective tlive `UMask=0077` and
   an existing canonical, same-UID tlive home at mode 0700; umask cannot repair
   an existing public directory/socket. For a manual daemon launch, explicitly
   use umask 077 too. Unsafe permissions must remain unknown to `read_snapshot`,
   never be waived. Align every client with the same explicit Codex HOME/socket.
   The service intentionally has no automatic restart, and tlive neither
   starts nor stops it. Its install target is opt-in; see
   [Opt-in start at boot](#opt-in-start-at-boot).

   After all start gates, `run` increases the calling thread's nice value by 10
   immediately before replacing itself with the pinned Codex executable. The
   value is relative to the inherited priority and capped at 19; tool processes
   inherit it unless they change it themselves. A failed adjustment is logged
   and does not prevent startup. Claude turns also use a relative `nice -n 10`
   when `/usr/bin/nice` is available. The protected app-server unit template is
   unchanged, so this does not block `hub_deploy`. Since that tool leaves the
   server running, the setting takes effect at its next guarded start.

   Nice orders CPU time across the Hub services only when they share the same
   CPU scheduling group. A sufficient arrangement is no `cpu` controller
   enabled for their parent slice, no separation at an ancestor, and kernel
   autogrouping disabled. With the CPU controller enabled for sibling service
   cgroups, nice orders tasks within the app-server cgroup rather than assigning
   it a lower weight against siblings. Autogroups follow sessions and may not
   match cgroups. Check the parent slice's `cgroup.subtree_control`, relevant
   ancestor controls and `/proc/sys/kernel/sched_autogroup_enabled` (zero means
   disabled); use `ps -o ni=` on the server, its tools and Hub processes to
   check their actual nice values. This does not reserve CPU or control I/O.
5. With old clients still quiesced, generate an exact start receipt from the
   installed clean Hub runtime and save stdout privately with umask 077:

   ```sh
   python -m hermes_codex_router.codex_server_service plan \
     --manifest /home/example/.config/agents-projects-hub/codex-server.json \
     --assert-native-clients-closed
   ```

   Save it as `codex-server-start.json` beside the manifest. It expires after
   60 seconds and binds the complete manifest; it is a local assertion, not
   independent native idle proof. Explicitly start only
   `agents-projects-hub-codex-app-server.service` within that interval. Its
   start path checks the receipt, pins, exact clean Hub revision and idle
   preconditions again before exec. A refused or unknown outcome requires
   inspection, never a blind repeat or new receipt against unknown work.
   Keep admission closed and all client/worker/control owners quiesced through
   startup and custody verification. The read-only SQLite snapshot, process
   inventory and short-lived receipt do not lock admission or prevent a client
   from reconnecting; concurrent admission invalidates this procedure's premise.
6. Verify the new server's exact executable/process/cgroup/socket custody before
   starting the attach-only tlive client. Confirm every required component's
   exact revision, retained thread/history and unknown-control fences. A client
   reconnect does not establish pending approval recovery. Perform the separately
   authorized bounded human Allow/Deny and client-restart acceptance; preserve
   request/item identities, actual card receipts and denied effects privately.

### Failure-safe maintenance wrapper

For the next procedure, enclose **every service stop and subsequent diagnostic**
in `maintenance_window.MaintenanceWindow`. Do not reuse a consumed activation
script or put restoration only after the last successful check. The wrapper is
for this explicit maintenance operation, never a monitor or automatic updater.

Supply a fixed reviewed `Unit` list of consumers (attach-only tlive, workers,
sender and previously active diagnostics as applicable), then admission units.
Exclude the independent native server: its start is a separately guarded,
single-use step of the main procedure. Snapshot all units before effects;
initially inactive units remain inactive. Close admission before stopping
consumers through `window.stop(name)`. Each callback has a finite deadline;
its private receipt records effect intent before submission. No pending
supervisor job, physical old-incarnation exit and empty cgroup are required
before reporting `inactive`. Unavailable observations are `unknown`.

The procedure uses this structure (deployment callbacks and identities stay
private):

```python
from dataclasses import asdict
from hermes_codex_router.maintenance_window import MaintenanceWindow


def guarded_cutover(reviewed_units, cutover, persist_result):
    window = MaintenanceWindow(reviewed_units)
    primary = None
    try:
        with window:
            # cutover must use window.stop for every eligible unit.
            # Preserve the separate fresh native-start/idle/backup gates.
            cutover(window)
    except BaseException as error:
        primary = error
        raise
    finally:
        result = {
            "primary_failure_type": None if primary is None else type(primary).__name__,
            "restoration": asdict(window.report),
            "restoration_complete": window.report.complete,
            "status": (
                "COMPLETED" if primary is None and window.report.complete else "INSPECT_NO_RETRY"
            ),
        }
        try:
            persist_result(result)
        except BaseException as error:
            if primary is None:
                raise
            primary.add_note("Failed saving maintenance report: " + type(error).__name__)
```

Restoration verifies prerequisites and readiness, and starts only initially
active units whose stop this operation attempted. It verifies an already
running unit without another start. Consumers precede admission; any required
consumer failure keeps admission closed, while independent safe restoration
continues. Every consumer prerequisite must verify compatible current config,
worker safety and (where applicable) unchanged native custody. For tlive it
also proves effective attach-only mode. Never use general liveness as readiness.
An uncertain start is observed, never retried. Preserve the primary error and
separate restoration report; incomplete restoration is a failed maintenance
result requiring explicit recovery, never success or silent waiting.
The report retains initial states, stop attempts, per-unit outcomes and an
explicit phase. Interruption during finalization leaves `interrupted` with
`complete=False`, preserves any primary failure and never authorizes a retry.
Persist `restoration_complete` explicitly: `asdict` does not include properties,
and phase `finished` alone does not mean every unit became ready. If saving the
report fails, preserve that failure alongside the primary error; neither failure
permits replay. Durable pre-effect receipts remain authoritative for attempted
starts, including an interrupted or unobserved outcome.

Use `unix_listener_custody.verify_listener` for passive host socket evidence.
Compare the expected PID, boot ID, start ticks, executable, UID and cgroup with
reviewed pins before passing the identity. The helper selects exactly one Unix
stream **listener** using a bounded binary Linux `SOCK_DIAG` dump, binds its
VFS device/inode to the current owned filesystem socket and verifies the kernel
inode in that process's FDs twice, rechecking listener and incarnation. Text
`/proc/net/unix` paths can contain unescaped newlines and are not custody
authority. Accepted connections may share a pathname and are not additional
listeners. The verifier requires the same network namespace as the server;
missing binary evidence, a different namespace or a replaced path refuses.
Resolve any approved socket alias separately; a symlink is not accepted as the
kernel filesystem path. Keep directory, artifact and effective-unit checks in
the private wrapper; no socket removal,
native restart, inference, database rollback or uncertain work replay follows
from this diagnostic.

Before arming a new procedure, inject an error after attach and before normal
service return in an offline fixture using these production helpers. Require
consumer return before admission, independent restoration after one failure,
no duplicate start, unknown-custody refusal and an explicit incomplete result.
`tests.test_maintenance_window` and the real local multi-connection Unix fixture
are the reusable regression gate. They do not establish live deployment
acceptance. Python finalization cannot survive SIGKILL, interpreter loss or a
host crash: the private pre-effect receipt remains authoritative for inspection
and explicit recovery; never auto-replay the procedure after such an exit.

### Next-update preparation and closure

The next private plan must close the following finite checklist **before arming**.
This checklist grants no arming, deployment or live-test authority.
The generic helpers above do not discover deployment units, perform peer
authentication, publish a handoff or establish runtime convergence. Source tests
alone cannot establish that the private plan wires these gates correctly.

1. **Freeze the complete inventory.** Bind each reviewed unit and configured
   slot to its expected role, initial supervisor state, effective immutable
   launch/configuration and readiness evidence. Include Controller, separate
   ingress services, provisioner, every configured worker slot, sender and
   monitoring. Record disabled/inactive units too; they must stay inactive.
   Keep the independent native server outside automatic restoration. Reject a
   missing, extra or unknown required unit before any stop; a short hand-written
   list of only tlive and one worker is insufficient.
   Use fresh supervisor canonical IDs and resolved aliases, not display names;
   exclude native custody by canonical unit/process/cgroup identity too. Compare
   the reviewed inventory with the supervisor's full relevant readback, including
   unexpected active units. Equality of two caller-supplied name lists alone does
   not establish inventory completeness or native exclusion.
2. **Rehearse the actual sequence offline.** Use disposable AF_UNIX sockets and
   fictional service callbacks, never production state or installed units.
   Verify custody before companion connect, after accept and with several
   clients; inject the post-attach diagnostic failure before ordinary service
   return. Also exercise missing/replaced listeners, foreign PID, failed
   consumer readiness, unknown start and interrupted receipt publication.
   Check both service order and the terminal report. The new executor's reviewed
   wiring must pass this rehearsal before closing production admission; inactive
   staging and isolated unit tests are not substitutes.
3. **Verify endpoint and artifact identity.** Pin the returned listener inode
   across the before/after checks, not just its pathname. Binary stream LISTEN
   evidence distinguishes a listener from accepted endpoints; an owned local
   fixture can also assert `SO_ACCEPTCONN`. The authorized private endpoint check
   separately compares `SO_PEERCRED` PID/UID to the pinned server incarnation,
   then rechecks passive custody. Connecting changes transport state and requires
   explicit scope; it is not a purely passive host observation. This direct-server
   check does not support socket activation or passed listener FDs: peer credentials
   can identify the socket creator instead of its current holder. Refuse an
   unsupported custody model rather than relaxing the identity check.
   Same UID alone is insufficient. Keep transport
   deadlines finite; no provider request is needed. Verify executable content
   hashes and effective units against the reviewed plan; an executable path alone
   is not a content pin. A replaced listener or peer mismatch blocks advancement,
   without restart, socket removal or retry.
4. **Check access passively.** Record the configured productive inference route
   separately from connector/OAuth status and cached limits, including age and
   unknown values. A connector's HTTP 401 does not prove inference failure or
   authorize logout, token/account replacement or another provider. Neither this
   gate nor monitoring invokes a model. Recheck idle/control/writer guards after
   admission closes and before stopping consumers, then take the consistent
   backup and verify candidate/rollback compatibility under the existing gates.

The plan must name a safe failure action for every phase, rather than relying
on a happy-path list or an unconditional restart in `finally`:

| Observed phase | Required disposition |
| --- | --- |
| Preparation failed before effects | Preserve the failed check; do not stop services or arm a consumed intent |
| Admission closed, consumers not yet stopped | Recheck current prerequisites and return only input that is safe; failed prerequisites remain an explicit availability blocker |
| Stops/configuration/attach attempted | Persist each intent before its effect; observe exact current process/configuration and retain effects already made |
| Post-attach diagnostic failed | Use bounded compensating restoration of compatible initially active consumers, then admission; preserve the primary diagnostic failure even if restoration succeeds |
| Start or restoration outcome unknown | Read back once within the plan's budget; keep unsafe admission closed, continue independent safe returns, and report incomplete without resubmission |
| Core returned | Verify the complete expected unit set and readiness, then separately verify monitor one-shot and restore a previously active timer |
| Executor/host lost or report publication interrupted | Inspect durable receipts and exact state; any recovery is a new narrow operation with a new receipt, never replay of the consumed plan |

The monitor one-shot and timer are separate from the two-level consumer/admission
ordering of `MaintenanceWindow`. The private procedure owns their bounded final
phase after core return, including on a failed cutover when core restoration is
safe. Check the one-shot separately even when its timer was initially inactive;
this does not enable that timer. Verify the one-shot's actual result and status, timer state and next
scheduled run, and preserve their initial enablement policy. Do not make timer
activation a consumer prerequisite or silently leave it stopped. A monitoring
failure is recorded explicitly even if productive services recovered. Neither a
successful exit of an old process nor tlive liveness proves that these units
are running now. Every unavailable or mismatched readback remains incomplete.

Use one authoritative, versioned private phase receipt. Bind the operation ID,
plan digest, observed phase, attempted effects, per-unit before/after evidence,
safe next action and `restoration_complete`. Never overwrite the original
consumed operation with recovery evidence. The handoff must reference the exact
receipt generation/digest and observed phase, not retain an earlier armed label.
Two independent file replacements are not an atomic multi-file commit: either
publish immutable receipt and handoff snapshots behind one atomic current pointer,
or make the receipt authoritative and require digest/phase agreement before any
reader can treat the handoff as actionable. Persist with private modes and durable
file/directory synchronization. A missing, stale or mismatched projection blocks
rearming and requires inspection; it grants no replay. Interrupted publication
must be one of the offline fault cases. Report success or failure to the owner
from the saved outcome; retain notification delivery as unknown without blind
resend when no positive delivery receipt exists.

Close the maintenance report with three separate results:

| Result | Required evidence |
| --- | --- |
| Installation/configuration | Exact artifact/configuration/unit readback and retained rollback compatibility |
| Runtime convergence | Fresh exact clean revision from every required long-running component, including all worker slots; a private component-to-revision table for mixed or unknown state |
| User-facing acceptance | Separately authorized real execution, exact human Allow/Deny and actual Telegram result-delivery receipts |

One result cannot stand in for another. A restored mixed stack remains mixed;
installation or a green doctor cannot close convergence or human acceptance.
Carry auth, manual-after-reboot, convergence and acceptance limitations into the
terminal receipt and handoff. Keep current state/history after external effects;
do not restore an old database to make runtime rollback appear successful.
Refresh and verify the private recovery directory/capsule against the prepared
candidate and compatible rollback before release/deploy authorization; reference
its digest in the plan. This is a standard preparation step, not permission to
rewrite an existing signed capsule or run external host-backup infrastructure.

### Opt-in start at boot

`systemctl --user enable agents-projects-hub-codex-app-server.service` lets the
first start attempt of each boot authorize itself without a receipt
([ADR 0088](../decisions/0088-boot-time-codex-server-start.md)). That attempt:

- records a marker in `$XDG_RUNTIME_DIR` (cleared on reboot) before any check,
  so it is spent even when the start is refused. Every later start in the same
  boot needs a fresh `plan` receipt as above;
- requires user lingering, so the runtime directory lives for the whole boot;
- proves closed clients itself and fails closed: no same-UID process may run
  any Codex or tlive installation (by executable, program or script name), name
  a pinned artifact, or carry an `app-server` argument. A process that denies
  reading its executable is read again until a deadline of two seconds shared
  by the whole scan. It refuses if it is still denied, and every title seen
  while waiting is checked, not only the last. The user manager and
  `(sd-pam)` are the only permanent exceptions. The refusal names the PID,
  the error, and the kernel-set parent PID and permitted capabilities, so
  that the process can be identified afterwards;
- removes only an owned link at the exact manifest socket path whose target is
  gone and which predates the current boot. The real socket lived on a
  filesystem the reboot cleared. A socket, a regular file, a live link or a
  link from this boot stays, and the pins refuse the start;
- removes that link only after the static manifest and pin checks pass;
- then passes the same pins, release pin, server refusal and exact idle state
  as a manual start.

The Controller, the Hub workers, the Codex bot and tlive order themselves
`After=` the unit, without depending on it. Its `ready` step waits for kernel
listener evidence, never a client connection, so they start only after the
server listens. That wait runs beside the start gates, so its readiness
budget is minutes, not seconds, for a loaded boot. It normally ends as soon as
a refused start exits, but it does not bound the start job: the unit's
`TimeoutStartSec` must stay above that budget, also in deployment drop-ins. A refusal leaves the unit failed and the external
server down, with no retry; the monitor's `codex_app_server_unavailable` alert reports it, and
recovery follows the manual procedure. The unit's journal line
`external Codex start refused: <reason>` names the refused gate and, for a
process check, only the offending PID; a readiness timeout reads
`external Codex readiness failed: <reason>`.

## Stale socket after unclean shutdown

This is explicit local incident work by the installation owner (or an explicitly
assigned trusted recovery operator), outside `plan`/`run`. The guard never deletes
or kills. After **every reboot**, the external server remains unavailable until
an explicit fresh **plan + start**, unless the
[opt-in start at boot](#opt-in-start-at-boot) succeeds; there is no automatic
restart. Preserve the
incident, exact old boot/PID/start-tick/cgroup identities and uncertainty privately.

The monitor raises `codex_app_server_unavailable` once per episode when the
configured socket has no kernel listener: a stale socket file, a dangling link,
or a non-socket path. A fully removed path alerts too when the external server
is expected, that is without a stdio fallback or with tlive configured.
Incomplete kernel evidence reports `unverified` and raises nothing.
It reads kernel `SOCK_DIAG` evidence only; it never connects, deletes or starts
anything. With a stdio fallback the alert is a warning, because Hub keeps
working while tlive cannot attach.

1. Close Codex admission and quiesce all client/worker/control owners using the
   [drain and cleanup boundaries](WORKER_DRAIN_PREPARATION.md#explicit-local-candidate-workflow).
   Stop the exact owning units through the service manager in separately authorized work.
   Verify supervisor state is confirmed inactive, no pending start/restart, empty
   cgroups, and physical exit of each recorded process incarnation. PID absence
   alone is insufficient; compare boot ID and `/proc/PID/stat` start ticks to
   prevent PID reuse. A changed boot ID excludes only the old incarnation.
   Unavailable supervisor or host `/proc` visibility means stop, not cleanup.
2. Inventory **all current same-UID processes** through host `/proc`, including
   command argv and cgroups privately. `refuse_existing_servers()` below performs
   the conservative app-server scan; it does not prove client/control quiescence.
   Any same-UID app-server, unreadable live process, surviving owner, native
   client or possible concurrent launcher blocks cleanup. Keep launchers stopped
   throughout inspection/removal; this assumes trusted same-UID cooperation.
3. Inspect the exact manifest socket under the canonical owned private Codex
   home/control directory. Record its device, inode and owner privately using
   `stat -c '%d %i %u %a %F' -- SOCKET`. It must be an owned non-symlink Unix
   socket, not an arbitrary path. A bounded AF_UNIX stream connect must fail with
   **ECONNREFUSED**; success, timeout, ENOENT or any other error is not stale proof.
4. Only the owner may explicitly remove that reviewed inode. With the previous
   conditions still held, run this local snippet using the installed Hub Python,
   replacing only the fictional path and reviewed `(device, inode)` pair. It
   rechecks private directory custody, same-UID inventory, ECONNREFUSED and exact
   socket identity immediately before descriptor-relative unlink. A changed
   directory/path/inode or any exception aborts; never substitute `rm -f`.

   ```python
   import os, socket, stat
   from pathlib import Path
   from hermes_codex_router.codex_server_service import refuse_existing_servers

   path = Path("/home/example/.codex/app-server-control/app-server-control.sock")
   expected = (123, 456)  # Replace with the privately reviewed device and inode.


   def private_directory(p):
       s = p.lstat()
       if (
           p.resolve() != p
           or not stat.S_ISDIR(s.st_mode)
           or s.st_uid != os.getuid()
           or s.st_mode & 0o077
       ):
           raise RuntimeError("directory custody unavailable")
       return s.st_dev, s.st_ino


   private_directory(path.parent.parent)
   parent = private_directory(path.parent)
   fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
   try:

       def exact_socket():
           if private_directory(path.parent) != parent:
               raise RuntimeError("directory changed")
           d = os.fstat(fd)
           s = os.stat(path.name, dir_fd=fd, follow_symlinks=False)
           if (
               (d.st_dev, d.st_ino) != parent
               or not stat.S_ISSOCK(s.st_mode)
               or s.st_uid != os.getuid()
               or (s.st_dev, s.st_ino) != expected
           ):
               raise RuntimeError("socket changed or unowned")

       refuse_existing_servers()
       exact_socket()
       with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
           client.settimeout(2)
           try:
               client.connect(str(path))
           except ConnectionRefusedError:
               pass  # Only ECONNREFUSED qualifies.
           else:
               raise RuntimeError("socket has a listener")
       refuse_existing_servers()
       exact_socket()
       os.unlink(path.name, dir_fd=fd)  # Explicit owner action, never guard cleanup.
   finally:
       os.close(fd)
   ```

5. Generate a **new** plan only after cleanup; all idle/uncertainty/control gates
   still apply. Socket removal or server disappearance proves no native turn
   terminality. Retain current state/history, origin/root binding and send fences.

If queued, leased or executing work, an unsettled control, a read claim on a
non-final job or an active local writer blocks the new plan, preserve the evidence and use the
supported recovery path for that blocker. Historical delivery and execution
uncertainty alone do not block fresh server creation and remain unresolved;
starting grants no replay or delivery authority and does not release any root,
writer or send fence. Stale-socket cleanup solves only path custody.

## Rollback and acceptance limits

Stop admission first. Keep the external server running when rolling back only
tlive. The target must be a source/hash-verified **attach-only-capable build**
(this combined patch or a reviewed successor); unpatched **5.3.1 is incompatible**.
The environment setting alone does not work on unpatched 5.3.1: on a failed probe
it can spawn a competing server. Verify the target source provenance/build and
compiled `tlive_daemon` hash against the private service manifest before switching,
and keep attach-only enabled. Without such a target, tlive rollback is blocked;
retain the verified build and assign the incident to the installation owner.
Retain current SQLite state and unknown evidence;
do not restore a pre-change database over newer work. Never roll back the server
while work or send ownership is active/unknown. Server rollback requires a new
idle/custody gate, exact retained compatible executable/history and fresh receipt.
A stale socket or surviving process blocks it just as it blocks forward startup.

Required live evidence remains: real permission-card receipt/visibility, human
Allow-once/Deny, duplicate/stale controls, send outage/ambiguity, tlive-only restart
preserving the exact external server incarnation and history, fresh daemon epoch,
and unchanged native uncertainty/no replay. Also verify typed request/item IDs
observed by Hub and companion on **separate native connections** agree for each
genuine approval; the offline shared-frame fixture does not prove per-connection
server identity semantics. Pin the tested native Codex binary for that check.
Offline fixtures establish source and synthetic-fault behavior only. This procedure does not claim a host migration,
recovered pending approvals, live subscription billing or cold-boot acceptance.
