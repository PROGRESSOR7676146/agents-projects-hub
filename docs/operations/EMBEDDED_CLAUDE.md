# Attended replacement of an embedded Claude executable

A separately reviewed supervisor can couple one explicitly requested embedded
Claude change to one same-schema Hub release on the host profile. Keep both
publisher-verified native files at distinct, durable, immutable paths. Keep the
original descriptor and accepted plan intact during preparation. Provide a
private proposed descriptor differing only in `native_claude` and
`native_sha256`. Bind both descriptor hashes and both Hub revisions in
`Host.embedded_claude`. Verify the model-free adapter and continuation in
both directions using the selected binaries before offering the release.
Keep the ordinary [owner press](HUB_RESTART.ru.md) and archive gates.

The installer validates the current window against the original descriptor.
The release plan binds both descriptor snapshots. The supervisor must check
`source_installation(plan)` before the switch, pin the target descriptor
independently and pass the source, `input_path`, `expected_digest` and
`embedded_claude_sha256` to the supervised window under the existing locks.
Require the exact target for acceptance and the exact source for rollback.
The observer must verify the corresponding descriptor, sealed executable,
service identities and external archive result. Use transition-aware tools
for interrupted recovery. An unrelated descriptor edit requires inspection.
Keep both binaries while either can be needed for recovery. A later ordinary
build reads the accepted native pin.

This path excludes migrations, worker changes, personal chat activation,
nightly updates and store conversion. It leaves the terminal installation
under its current updater. Shared adoption remains planned under
[ADR 0152](../decisions/0152-shared-host-cli.md).

## Recovery constraints

Rehearse atomic replacement in the descriptor's parent directory. Losing
the original native file can leave the window in `RECOVERY_REQUIRED` even
if the old sealed release is intact. Preserve both paths independently of
the terminal updater. A staged root belongs to one release revision and
one executable digest. If it conflicts with an earlier preparation, stop
and inspect the existing operation. Never patch or reseal that root.
