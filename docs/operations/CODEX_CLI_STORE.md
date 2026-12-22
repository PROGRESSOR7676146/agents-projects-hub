# Codex version qualification

This is the inactive-store contract of [ADR 0129](../decisions/0129-provider-cli-stores-and-nightly-promotion.md).
The installed Hub release must include the gate. The host runs the deployment tool
outside a provider turn. The checks need Linux x64, OpenSSL, bubblewrap with user
namespaces and HTTPS access to the npm registry for admission. Only admission
uses the network. No credentials are needed.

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

The switch transaction is tested with controlled service operations. A durable
window amendment commits the manifest change. Before that point recovery
restores the original bytes. Afterwards it only completes the recorded return
to service. An unknown manifest retains the fence. The rollback projection
requires the complete amendment chain, a matching confirmed tree and evidence
for the receiving Hub release. The test doubles do not prove systemd behavior.
The [remaining integration and activation gates](STABILIZATION_PLAN.md#live-acceptance-backlog)
must be met before connecting any mutating host automation.
