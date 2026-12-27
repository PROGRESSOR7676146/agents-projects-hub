# Codex version qualification

This component can test versions for [shared installation](../decisions/0152-shared-host-cli.md).
It cannot adopt or update a user's CLI. The server pin declares an
expected digest. Check the actual listener separately.

This is the inactive-store contract of [ADR 0129](../decisions/0129-provider-cli-stores-and-nightly-promotion.md).
The installed Hub release must include the gate. The host runs the deployment tool
outside a provider turn. The checks need Linux x64, OpenSSL, bubblewrap with user
namespaces and HTTPS access to the npm registry for admission. Only admission
uses the network. No credentials are needed.

## Read-only discovery

On Linux, run the first command in the intended terminal, even before Hub
configuration exists. Run the second after configuring Hub.

```sh
./scripts/install.sh --check-codex
agents-projects-hub doctor /home/example/hub.json
```

The first command prints one JSON object and exits without installing anything.
Exit 0 means the observation completed. Normal bootstrap reports the same
observation before creating its virtual environment. If the isolated system
Python check fails, normal setup warns and continues. The explicit check
exits nonzero. Bootstrap still refuses an existing deployment. Neither
check starts a discovered program, runs a shell profile, changes a selection
or grants permission to use a build.

The installer checks the caller's `PATH`. A single native Linux x64 or arm64
ELF or a recognized npm launcher with a matching nested platform package can
yield `observed`. The digest covers the native file. `version` is an npm package
label when available, otherwise null. Shell aliases and functions are outside
this observation. Multiple executable entries yield `ambiguous`. Directory
aliases count once and non-executable entries are skipped. Missing commands,
unreadable evidence and unsupported launchers (including unknown shims) can
yield `missing`, `unavailable` or `unverified`. Check the local search path,
permissions and package layout. `update_owner: unknown` means these files do
not establish who controls updates.

Read the local doctor's `codex_comparison` separately from its health exit
code. The periodic monitor skips this additional work.

- `terminal` repeats discovery in the doctor's own environment. Run it in the
  intended shell to compare that shell's command. A service invocation sees
  its own search path.
- `server` hashes the kernel executable of a visible same-user process holding
  the configured Unix listener. Missing custody evidence leaves the comparison
  unknown. This does not establish exclusive custody.
- `stdio` inspects the configured fallback target without starting it.
  A [guarded NVM entry](#guarded-codex-stdio) reports
  `guarded_npm` only for the exact reviewed guard, full pinned package and
  matching open native file. Drift yields `unverified`. This read-only
  observation does not run the launcher or grant update authority.
  `not_configured` excludes that pair. Invalid configuration, including a
  missing configured executable, still fails configuration loading first.
- `comparisons` reports `same_native` only for the same device, inode and
  SHA-256. Separate copies count as a mismatch even with identical bytes.
  `manifest_pin` compares the server digest with the declaration in a private
  adjacent `codex-server.json` for the same state and socket, if present.
  That comparison alone cannot identify which manifest started the service.

Any observed difference, including a conflicting declared digest, gives
`mismatch`. Incomplete pair evidence gives `unknown` when no difference was
established. Recheck the intended package, server binding and fallback before
planning a switch. This snapshot keeps no history and establishes neither
publisher authenticity nor compatibility. Qualification remains separate.

## Guarded Codex stdio

This optional, attended amendment protects an existing Linux x64 NVM
fallback when the Node installation moves. It preserves the selected Codex
package, account, arguments, native server and approval policy. It requires
a reviewed source checkout, the existing reversible window and an independent
host outside the Hub worker. Follow the [restart procedure](HUB_RESTART.ru.md)
including backup, idle checks, ingress hold, observation, return and archive
adoption. A provider turn cannot restart its own worker. An installation with
an external updater needs that updater held throughout the change.

1. Verify the original NVM entry, current native image, npm launcher, helpers
   and package metadata against independently approved publisher artifacts.
   Qualify server → stdio → server with a disposable home, the current and
   rollback adapters and no external inference. Confirm both original and
   rollback configurations still load. Keep the original Node tree for return.
   The host must supply the approved **tree** digest. Never infer approval
   from the current directory. Its format is SHA-256 of the UTF-8 Python
   `repr(sorted(inventory.items()))` for the complete npm package, mapping
   each relative POSIX filename to `(bool(mode & 0o111), sha256_hex)`.
   This includes both package manifests, the JS launcher, data and helpers.
2. Provision an unchanged copy of
   `src/hermes_codex_router/codex_stdio_guard.py` as
   `~/.local/bin/codex-stdio-<tree>`, mode 0500, in the service user's
   trusted home. The name uses the full lowercase digest. Never replace a
   different file. Check the isolated system Python (3.11 or later) and
   execute the qualification with this exact copy. Include it in the host's
   recovery inventory. Retain the source that verifies it for recovery.
3. In a private candidate change only `codex_stdio_executable` from the
   selected NVM `bin/codex` link to the absolute guard path. From the
   reviewed checkout the host invokes

   ```sh
   python3.12 -I scripts/hub_deploy.py reconfigure --installation /home/example/private/installation.json \
     --config /home/example/private/stdio.json --codex-stdio-tree "$approved_tree"
   ```

   The installer verifies the allowed pair before stopping, after drain and
   before accepting. Mixed edits, adoption, removal and unrelated launchers
   are refused. A failed monitor also causes return. If the old entry cannot
   be verified, keep admission closed and reconcile `RECOVERY_REQUIRED` with
   the same checkout and `reconfigure --recover`.
4. Recheck the effective manifest with the backup consumer. Verify the
   listener remained unchanged and the [doctor comparison](#read-only-discovery)
   identifies the guarded native image. A different server version remains
   visible. Older deployed doctors may lack this field. For an attended
   return use the same flag and a private candidate restoring the original
   NVM entry, with the same verified package and Node available. A release
   rollback still drops amendments as described in the [amendment runbook](HUB_DEPLOY.md#hub-config-amendments).

Only a numeric NVM default is supported. A missing or stale numeric alias
requires a single installation. The launcher runs the verified native file
directly and needs no Node executable at launch. A new or modified package
fails closed. Before external updates, return under the same maintenance
controls, qualify the replacement and its previous version, issue a new
tree pin and repeat the guarded amendment and verification. Never remove
an old path while any retained release or rollback configuration needs it.
This procedure does not coordinate automatic updates or change the server.

## Host interface

Use the private installation file already used for Hub deployment. The two
version arguments are stable numeric versions. The seed must reproduce the
server manifest's native executable by SHA-256. Example with fictional paths
and versions:

```sh
python3 -I scripts/hub_deploy.py cli-status --cli codex --installation /home/example/hub-deploy.json
python3 -I scripts/hub_deploy.py cli-qualify --cli codex --installation /home/example/hub-deploy.json \
  --seed-version 1.2.3 --candidate-version 1.3.0
```

The tool serializes against deploy, rejects unfinished Hub windows and archive
holds before writing, and invokes the configured clean release's own Python.
Qualification creates a private `codex-cli-store` below the operations directory.
Allow roughly half a GiB per build. Inactive qualification caps the store at six
objects and checks for two GiB of spare space beyond its archive and expanded
tree bounds. Capacity exhaustion refuses a new version without pruning existing
objects. The child has a 1,400 second budget within the host's 1,500 seconds.
An expired qualification budget returns `inconclusive`.
It never edits the server manifest, restarts units, opens the installation's
Codex home, creates an active selection or updates terminal entries. A failure
can leave admitted candidates and earlier evidence intact. Repeating a check
verifies the artifacts again and reuses matching successful evidence.

Read one JSON object on stdout. Require schema 1, `cli=codex`, the expected
Hub revision in `release`, and a recognized outcome with its matching exit
code. Refusal before release discovery can omit the revision. Missing or
malformed output is an unknown result. A caller must never infer activation
from exit 0.

| Action | Exit | Outcome and meaning |
| --- | --- | --- |
| Status | 0 | `inactive` means there is no confirmed selection. `active` and `previous` are null. Each candidate has a version, tree SHA-256, entry SHA-256, admission time and an age flag. Age alone grants no permission. |
| Qualification | 0 | `passed` binds the reproduced `seed`, the `tested` object and the named `checks`. Both `activated` and `service_confirmed` remain false. |
| Qualification | 1 | `inconclusive` can be retried later. `quarantined` requires a passing predecessor baseline and the same failure twice. Inspect `reason`. |
| Either | 2 | Pending service or inspection. Do not continue maintenance. |
| Either | 3 | Refused. Recheck inputs and prerequisites before another attempt. |

The host must leave all existing update, backup and launch paths in place.
No live `cli-promote` or `cli-rollback` is exposed by this increment.

## Evidence and recovery

The admission checks the exact package, fixed origin, SHA-512 and a pinned
npm registry signature before extraction. Registry signatures authenticate
registry metadata. They do not attest to the publisher's build process.
A new registry key needs release review. Tree identity covers paths, bytes and
execute bits. The launch module resolves the manifest entry against a committed
selection and keeps the shared lock until its direct child exits. The same local entry
is intended for terminal, discovery and stdio. The separate app-server keeps
its manifest. No production entry is repointed here.

The release gate uses an isolated loopback Responses fixture, private home
and the production supervisor, full profile and rollout reader. It checks
successful, interrupted and overloaded turns, exact fallback, both directions
of continuation and a fresh SQLite backup including WAL and an earlier
fixture rollout. Both `state_5.sqlite` and `thread_history_1.sqlite` are
required. A failed turn can have a completion event. The client checks the
stored outcome and the full answer for each successful challenge.

For `saved_answer_readback` the isolated check takes one nonempty answer from
the sampled rollout and reads that exact thread, project and turn through the
Hub client. The candidate must return the same completed text before any new
turn. The predecessor repeats the read after candidate writes and again over
stdio after continuing the older session. Missing, unreadable or changed
answers prevent switching even if the server recreates an empty database.
Only the check name leaves the isolated process. Coverage is limited to
one sampled answer. Never reuse fixture results as evidence about
installed state.

## Independent service integration (inactive)

The source adapter accepts an already locked deployment and checks the
exclusive descriptor against the kernel. It only controls the dedicated
user app-server and the configured Codex worker slots. It refuses a serving
turn, managed server, non-external queue, human approvals or enabled tlive.
No release job, service template or timer selects this adapter.

On an isolated stand the service and workers share a private launch file
via `HUB_CODEX_LAUNCH_CONFIG`. It names the manifest and store used by the
terminal launcher. Without that binding existing installations keep their
start and fallback paths. A bound worker acquires a shared lock before a
job or connection lease. A busy or interrupted switch leaves the queue
alone. Bound workers require a working socket at startup. If that socket
later fails, the stdio fallback uses the same launcher under the release Python.
The ordinary boot path holds the exclusive lock through exec and refuses
an unresolved switch. A switch start consumes a single-use permit bound
to the pending bytes, manifest, boot, process start time and live lock.
Its inventory runs again before exec. The permit cannot start a server
once the owner exits.

Server verification binds the systemd main process to the native file,
listener inode, socket handshake version and paginated model list.
A socket-only initialization in each worker records a private proof tied
to the worker process, boot, start marker, binary digest and listener.
Confirmation also requires its fresh healthy heartbeat at the exact release.
The adapter checks for unexpected consumers before stopping any unit.
A remaining cgroup process, timeout or uncertain stop prevents a switch.
An interrupted attempt can retain the original server after re-verification.
Before activation, measure lock contention under idle polling, verify the
slot and main PID mapping, and confirm the socket link disappears after stop.

The service adapter is tested with simulated systemd operations. A durable
window amendment commits the manifest change. Before that point recovery
restores the original bytes. Afterwards it only completes the recorded return
to service. An unknown manifest retains the fence. The rollback projection
requires the complete amendment chain, a matching confirmed tree and evidence
for the receiving Hub release. The host checks the projection before stopping units and again after
quiescence. A retry can accept the exact projected bytes. The adapter
refuses foreign edits and missing compatibility evidence. Deployment
of a further release with an active store remains fenced until its
release and nightly gates are qualified.

Run `tests.test_codex_service_integration` alongside
`tests.test_codex_cli_switch`. These fixtures do not prove systemd behavior.
The [remaining integration and activation gates](STABILIZATION_PLAN.md#live-acceptance-backlog)
must be met before connecting any mutating host automation.
