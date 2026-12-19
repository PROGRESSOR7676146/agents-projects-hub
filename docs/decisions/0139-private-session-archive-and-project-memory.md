# ADR 0139 — Private session archive and active project memory

Proposed 2026-12-20 by owner direction, revised after a GPT Astra
consultation (PROCEED-WITH-CHANGES). The owner's acceptance of the baseline
amendments below is pending. Touches product principle 6, the non-goal on
full CLI transcript mirroring, AC-NF-001, REQ-CTX-005, REQ-SEC-004,
REQ-SEC-005, REQ-EVAL-009, REQ-OPS-012 and
[ADR 0009](0009-explicit-context-no-automatic-handoff.md). Nothing here is
implemented.

## Context

Knowledge is lost between sessions. Each provider keeps its own memory and
compaction inside its own loop, and no provider shares it with another. The
private session handoff was meant to hold only current state and has grown
into an unreadable history. Hub cannot prune context inside the Claude Code or
Codex loop, which those CLIs own. Hub can keep what was said and done, make it
searchable, and keep a short list of current facts.

The owner also wants to find recurring agent mistakes and their causes. That
needs more than the visible dialogue: what the agent read, the tools it called
and what they returned, and whatever reasoning text a provider delivers.

The current baseline forbids part of this. AC-NF-001 keeps reasoning and raw
screens out of logs, shared context and handoffs. Principle 6 limits sharing
to visible dialogue, and full CLI transcript mirroring is a rejected non-goal.
Keeping session evidence therefore needs an explicit owner revision of the
baseline, not a quiet new log.

## Decision

Hub keeps a bounded, validated active memory and a private archive of
sanitized session evidence, retained indefinitely. The archive is
intentionally lossy. Precedence is fixed:

1. Exclude access-granting material.
2. Keep evidence useful for continuity and diagnosis.
3. Be as complete as the first two allow.

Provider-native transcripts are ingestion sources, not archived replicas.

### Active memory

A short file of current facts per project. Each entry has an ID, one
self-contained claim, its source (session, date, revision or evidence
reference), how to verify it, when it was last verified and a state:
verified, stale, superseded or disputed. A stale entry is not presented as
fact.

Agents change it only through a validating `hub memory` command (put, verify,
supersede, list). The command checks required fields, refuses a stale
revision, enforces a hard cap of 32 KiB per project and records every change
in the archive before it publishes the new file. It rejects an oversized
update instead of truncating or evicting. Verification text is a description
or a suggested command; Hub never runs it automatically.

### What the archive keeps

Evidence in priority order: the owner's instruction and the applicable rules,
the revision and relevant configuration, what the agent read, tool calls and
their observable results, changes, tests and failures, and the agent's visible
claims and later corrections. Hub-visible records (inputs, accepted materials,
quotes, answers, progress, handoffs, letters, job metadata and usage) and
sanitized events from native transcripts both qualify.

Reasoning text that a provider delivers, such as Claude thinking summaries,
is optional supplementary evidence. It is off unless the installation enables
it, and never a prerequisite for continuity. Opaque reasoning content and
signatures are dropped.

### What it never keeps

- **Access-granting material:** keys, tokens, passwords, private keys, session
  cookies, one-time and recovery codes, private invite links, signed URLs and
  connection strings with passwords. A deterministic detector replaces them
  with a generic marker such as `[REDACTED:credential]`, with no digest,
  before anything reaches archive files, temporary files or the index. Parser
  errors never include payloads.
- **Whole high-risk classes**, where reliable redaction is impractical:
  environment dumps, binary attachments and contents of known credential
  files.
- **Withheld reasoning.** Hub never decrypts reasoning, asks a model to reveal
  hidden reasoning or intercepts traffic to obtain it.

The detector is heuristic and retention is indefinite, so exclusion cannot be
absolute for free text. When a secret is found, rotate or revoke it first,
then purge. Fixture and regression tests cover the detector; a later sweep by
the same detector is weak evidence on its own.

### Ingestion

- Parse at ingestion into one small versioned envelope: record ID, project,
  session, provider, time, source revision, event kind, actor, sanitized
  payload, source reference and omission flags. Provider-specific payload
  structure is kept where useful; there is no universal model of every CLI.
- An unknown record type produces a content-free omission marker and a
  coverage warning. A CLI update may reduce coverage; it must never weaken
  the exclusions.
- Incremental and idempotent, with a per-source checkpoint and handling for
  truncation, replacement and incomplete trailing records. A catch-up pass
  runs at startup before any provider session that can clean up its own
  transcripts, then periodically and on session close. Claude Code deletes
  transcripts older than its cleanup period (30 days by default) when it
  starts in a configuration directory; Hub also sets a long period for its
  own session directories as defence in depth.
- Deterministic and model-free, like every background job.

### Storage and custody

- Private directory under the operator's XDG data home, mode `0700`, files
  `0600`, verified to resolve to the Linux filesystem without following
  unexpected symlinks. Never inside a project tree, Git, the release tree or a
  Windows mount.
- Project- and date-partitioned compressed JSON Lines in closed segments with
  a small manifest. No permanent plaintext copy; a rebuildable full-text index
  only if searches become slow. No embeddings or vector store.
- One archiver is the only writer. Files only, no SQLite schema change, so a
  release needs no migration.
- A project can be excluded from archiving. Linux permissions do not protect
  against a privileged Windows-side operator; disk encryption and whole-machine
  copies are part of the custody model.

### Reading

Recall is explicit, project-scoped, bounded and attributed.

- **Ordinary recall:** active memory and sanitized visible dialogue, at most
  five excerpts and a few kilobytes in total.
- **Diagnostic recall:** adds sanitized tool evidence and, where enabled,
  provider summaries, only when explicitly requested for one investigation.
- Each excerpt carries source, date, event kind and an untrusted-data
  boundary. Recall never follows references inside archived text, authorizes
  tools or edits memory. An archived owner instruction is evidence of past
  intent, not current authorization.
- Recall by an agent sends excerpts to that agent's provider in its next
  request. The owner is told this. Material that must stay local is inspected
  without a model.
- Following ADR 0009, Hub injects no archive or memory content into ordinary
  turns. The turn contract may name the recall command; the agent decides.
- Telegram and shared context keep their prohibitions. An agent reports
  conclusions and safe evidence references, never reasoning summaries or raw
  tool output.
- Confined Claude profiles stay excluded. Unconfined profiles can read the
  files with the owner's UID; these are interface rules, not OS isolation.

### Retention, purge and restore

Retention is indefinite by default, subject to explicit owner purge. A purge
is permanent deletion and stays owner-reserved. It writes a content-free
ledger entry, removes the records and rebuilds derived data, and prevents
re-import from source transcripts. A restore reapplies the current ledger
before recall is enabled; the ledger is recoverable independently of the
snapshot being restored. A purge reports what was removed locally and what
remains in historical backups until those snapshots are removed, which is a
separate owner decision. For personal data, deletion itself is the remedy.

### Off-machine copy

The installation's external backup consumer carries the archive off the
machine with client-side encryption, after its check passes. A real restore
test covers permissions, the purge ledger and rebuilt search. Recovery keys
are held outside the archive. A plaintext sync folder is not acceptable.

### Defaults

Indefinite retention, provider-native ingestion, reasoning summaries and
backup enrollment are explicit installation choices, off by default for other
installations.

## Baseline amendments on acceptance

- AC-NF-001 and REQ-CTX-005 keep every current exclusion for Git, logs,
  status, shared context, handoffs and Telegram. They add one private
  exception: the session archive may hold sanitized tool evidence and, where
  enabled, provider-delivered reasoning summaries for local and explicitly
  diagnostic use under this ADR.
- The non-goal on full CLI transcript mirroring is clarified to mean live
  mirroring into Telegram or a replayable session copy. A sanitized evidence
  archive is in scope.
- The security model adds the archive and active memory as assets, with the
  leak response and purge-aware restore above.

## Delivery

1. **MVP.** Sanitized import of the existing private handoff, active memory
   with the validating command, ordinary recall and basic purge. Before the
   split, fix 20–30 questions from real work: current decisions, rejected
   approaches, incidents, facts that changed and questions without an answer.
2. **Second.** Automatic archiving of Hub-visible records, backup enrollment
   and a restore test.
3. **Third.** Incremental native ingestion for one provider, starting with
   tool evidence, and diagnostic recall.
4. **Later, if data justifies it.** More providers, reasoning summaries
   (after a technical live check under ADR 0121 that the route delivers them
   and a check of provider terms), and owner-requested mistake analysis in an
   interactive session.

## Success criteria

- At least 80% of answerable questions return correct supporting evidence in
  the first five results.
- Superseded facts are not presented as current, and unanswerable questions
  produce no invented evidence.
- Active memory stays within its cap.
- Median cost per task does not grow materially.
- Purge and restore pass an explicit test.
- The owner has to repeat context noticeably less often. This is the main
  measure; search hit rate is a proxy.

## Consequences

- Continuity no longer depends on one provider's memory or compaction.
- The archive is a sensitive asset protected by file permissions, the trusted
  single-owner model and encrypted off-machine copies. It is lossy by design
  and cannot guarantee that free text never contained a secret.
- CLI format changes cost ingestion maintenance and may reduce coverage until
  an adapter is updated, never the exclusions.
- Native transcripts arrive at about 22 GB a year at the measured rate, about
  6–7 GB after compression and dropping opaque reasoning, acceptable for one
  owner.
