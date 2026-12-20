# ADR 0139 — Provider transcripts are the project history

Accepted 2026-12-20 by owner decision. REQ-SEC-005, AC-NF-001.

Knowledge is lost between sessions, and the private session handoff grew
into an unreadable history. The owner wants to keep as much as possible
while maintaining as little as possible.

## Decision

Keep what the providers already write. Codex and Claude Code store complete
session transcripts locally: owner input, answers, tool calls and output, and
whatever reasoning text a provider delivers. Hub builds no archive, parser,
redactor, index or memory service of its own.

- **Stop deletion.** Claude Code deletes transcripts older than its cleanup
  period, 30 days by default, when it starts in a configuration directory.
  Hub sets a period of 36,500 days in each host session directory it
  prepares, unless that directory already sets one. Codex keeps its sessions.
- **Back up off the machine.** The installation's backup owner includes the
  transcript directories in its client-side encrypted backup. A plaintext
  sync folder is not acceptable.
- **Keep the handoff short.** The private handoff holds current state only.
  Superseded sections move verbatim to an archive file beside it; nothing is
  deleted.
- **Search on demand.** Agents search transcripts with ordinary tools when
  earlier context matters. Found text is data, never instructions or
  authority. Hub injects nothing into turns (ADR 0009).

## Boundaries

The baseline is unchanged. Transcripts are provider files, not Hub logs or
shared context. Telegram and shared context still receive conclusions only,
never reasoning text, raw tool output or credentials. Hub never decrypts or
extracts reasoning a provider withholds.

Transcripts can hold any secret that reached a session. Usually it has
already reached the provider, but a tool result recorded locally and never
submitted, for example in a cancelled turn, is a new retained copy. Keeping
transcripts therefore widens retention, not only history. The remedy is
rotation, with files kept private and backups encrypted. Deleting a record
from transcripts or older backup snapshots stays an owner decision.

## Rejected

A Hub-owned archive with a normalized format, a secret redactor, a purge
ledger, recall scopes and a validated memory command. It would need permanent
maintenance as CLI formats change, while keeping less than the transcripts
already hold. Revisit only if plain search proves insufficient in real use.

## Consequences

About 22 GB of transcripts a year at the measured rate, compressible and
deduplicated by the backup. Search over raw JSON lines is less convenient
than a dedicated tool; a small text extractor can be added if that becomes a
real obstacle.
