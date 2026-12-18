# ADR 0013: Native provider channels for Telegram interaction instructions

Status: accepted; Codex and Claude phases implemented, other provider capability checks planned
Date: 2026-09-05

## Context

The first Telegram interaction contract wrapped stable product instructions and
the current user request into one provider prompt. That is a safe compatibility
fallback, but it gives product policy the same apparent role as user content and
makes prompt-presence tests look stronger than the user-visible evidence they
actually provide.

Codex app-server exposes `developerInstructions` on both `thread/start` and
`thread/resume`. The contract can therefore use a provider-native instruction
channel without changing the user's request or weakening the existing sandbox,
approval, session, and one-writer boundaries.

## Decision

1. Telegram Interaction Contract v2 separates stable semantic instructions from
   per-turn transport metadata and user content.
2. Codex receives the full contract or compact reminder through
   `developerInstructions` on every Hub-owned `thread/start` and
   `thread/resume`. The exact user request and bounded per-turn artifact staging
   directory remain turn input because the directory changes for every job.
3. A session acknowledges v2 only after a successful productive turn. A session
   that acknowledged v1 receives the full v2 contract once before later compact
   reminders.
4. A provider without a verified native instruction/profile interface keeps the
   existing bounded prompt fallback. OpenCode and Antigravity move only after
   separate capability and behavioral acceptance; this decision does not claim
   parity.
5. Contract wiring tests remain necessary adapter evidence, but acceptance
   requires provider-specific behavioral scenarios for short, ambiguous, long,
   and artifact-producing tasks.
6. The Hub continues to own Telegram UI effects and durable delivery. Provider
   instructions cannot send or prove a draft, button, attachment, message part,
   reaction, or delivery receipt.

## Claude phase (2026-12-18)

Claude Code CLI has no thread-level instruction API, but `--append-system-prompt`
adds text to the system prompt of one invocation and is not stored in the
session. Every Hub-owned Claude start and resume, including stream-json input
for images and corrections and the confined and host profiles, therefore passes
the full current contract and the Claude note there. The user turn keeps the
per-turn transport metadata, staging directory, optional agent-mail addresses,
applicable execution-environment orientation and the user text, but no longer
the stable contract or the Claude note. Claude does not use compact reminders,
whatever its acknowledged version: the full text costs little after prompt caching,
and a resumed session would otherwise lose the policy.

The Claude CLI capability check requires `--append-system-prompt` with a text
argument for confined and host launches; a CLI without it refuses the turn
before it starts instead of silently dropping the contract. A Claude turn
leaves the stored contract version unchanged. A previous runtime can then
send the full contract on resume if the transcript lacks the current version.
Sessions with a previously acknowledged contract retain that marker. The channel
changes no profile permission, tool list or approval owner. Behavioral
acceptance for short, ambiguous, long and artifact-producing Claude tasks,
including resumed sessions, remains open as for other providers.

## Consequences

- Codex sees the interaction policy at the intended instruction priority while
  the productive request remains identifiable as user input.
- Existing provider sessions upgrade without reset or transcript injection.
- The fallback remains explicit and removable per provider instead of becoming
  a permanent provider-neutral abstraction.
- Behavioral E2E and the OpenCode/Antigravity capability checks remain required
  before the v2 checkpoint is accepted across the configured provider set.
