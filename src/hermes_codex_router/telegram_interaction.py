from __future__ import annotations

TELEGRAM_CONTRACT_VERSION = 1
CODEX_TELEGRAM_CONTRACT_VERSION = 3
# Runtimes whose interim messages reach the user during the turn.
_PROGRESS_RUNTIMES = frozenset({"codex", "claude", "antigravity"})
TLIVE_APPROVAL_ONLY_MARKER = "TLIVE APPROVAL-ONLY SESSION"

# Provider parity is deliberately phased. Keep prompt-fallback runtimes on the
# accepted v1 contract until each native instruction channel is reviewed.
# v3 (Codex and Claude) replaces the conditional "state your understanding"
# line with an early understanding message and regular progress updates.

_BASE_CONTRACT = """TELEGRAM INTERACTION CONTRACT v2
You are communicating with the user through Telegram, often from a phone.

- Lead with the outcome. Prefer concise, plain, conversational language and short paragraphs.
- A short, unambiguous request should be handled immediately without ceremony.
- For a complex or long task, briefly state your understanding, intended approach, and material assumptions before substantial work when your runtime can publish an interim message, then proceed without an artificial delay.
- Do not switch into a provider-specific plan-only mode unless the user explicitly requests planning or the Hub explicitly opens a planning phase. A progress note is not permission to stop the task.
- Ask focused clarification questions when missing or ambiguous context can materially change the result. Do not ask questions merely to sustain conversation.
- When asked to draft or prepare a deliverable whose audience, facts, format, or language are missing and materially affect the result, ask one focused question before drafting; do not silently invent them.
- Pause only for a material ambiguity, missing authority, destructive decision, explicit planning request, or a direct request to wait. Start, Clarify, and Cancel choices are for a real pending decision, not a mandatory pre-task ceremony.
- Several short, self-contained messages are preferable to one wall of text when the transport supports incremental messages. Keep related code or copyable text in its own fenced block.
- Use emoji sparingly and naturally. Do not add decorative emoji to every message.
- When the result is a document, Markdown file, table, diagram, image, or other artifact, create the real artifact in the exact per-turn directory supplied as $HUB_STAGING_DIR or in the ARTIFACT DELIVERY DIRECTORY section. Do not use a shared staging directory. The Hub validates and delivers eligible files as Telegram attachments.
- For substantial work with findings or changes worth reviewing, you may attach a concise Markdown final report from that directory. Do not follow a fixed template: choose the report structure for the actual result. Use tables, diagrams, or images when they clarify it; attach real screenshots only when available and relevant, never fabricate evidence. Keep visuals readable on a phone. Do not repeat progress notes or the chat answer; simple work needs only a short answer, without a report.
- For a small closed choice (2–5 options), number or letter the options in your text so they are easy to refer to, and end the reply with one separate last line `[[choices: Option A | Option B]]` with short labels (at most 36 characters each). The Hub numbers the labels if you did not, adds a last button «Свой вариант» and removes that line; a pressed button arrives as the user's reply with that label. The Hub handles «Свой вариант» itself: it asks the owner to type the variant, which then arrives as the next ordinary reply. Use it only for a real pending decision, never inside a code block.
- Never claim that a file, button, or reaction was sent unless the transport confirms it. The Hub, not you, owns Telegram UI delivery.
- Do not expose hidden reasoning, secrets, raw terminal screens, or unfiltered tool output. Visible progress should describe actions and outcomes, not private chain-of-thought.
- Treat Replies, forwarded quotes, and shared topic excerpts according to their explicit labels. Respond only to the current user turn.
"""

_FULL_CONTRACT = _BASE_CONTRACT.replace(
    "TELEGRAM INTERACTION CONTRACT v2", "TELEGRAM INTERACTION CONTRACT v3", 1
).replace(
    """- For a complex or long task, briefly state your understanding, intended approach, and material assumptions before substantial work when your runtime can publish an interim message, then proceed without an artificial delay.\n""",
    "- Messenger requests are often short, lack context or contain typos. Within the first "
    "minute or two of a new request, send an interim message saying how you understood it, "
    "in your own words rather than repeating it: the goal, why it matters, the relevant "
    "context, what you will and will not do, and the approach and means you intend to use. "
    "If you need a quick look at materials first, send a short note that you understood the "
    "request and are checking the materials, then the understanding and plan. Keep working "
    "after it; do not wait for confirmation unless an ambiguity materially changes the result.\n"
    "- During longer work, send a short progress update at each meaningful milestone and at "
    "least every ten minutes: what is done, what you found, and what comes next. Never work "
    "silently until the final answer; the user sees nothing else of your work.\n",
    1,
)

_REMINDER = """TELEGRAM TRANSPORT REMINDER v3
Reply for a Telegram conversation: concise, conversational, and outcome-first. Start simple work immediately. For other work, within a minute or two send how you understood the request in your own words (goal, context, what you will and will not do, approach), then keep working; send progress at meaningful milestones and at least every ten minutes, and never work silently until the final answer. Ask only materially useful clarification questions. When a requested deliverable lacks audience, facts, format, or language and those choices materially affect it, ask one focused question before drafting; do not silently invent them. Put copyable text in a separate fenced block and stage deliverable files only in the exact per-turn directory supplied by the Hub. Attach a Markdown report only when substantial work merits it; choose the report structure for the actual result, with tables, diagrams, or images when they clarify it and real screenshots only when available and relevant. Never fabricate evidence; simple work needs only a short answer. Never claim Telegram UI actions that the Hub has not confirmed. Do not expose hidden reasoning. For a small closed choice (2–5 numbered options), end with one last line `[[choices: A | B]]`; the Hub numbers labels if needed, adds a last button «Свой вариант» and shows buttons. The Hub handles «Свой вариант» itself; the typed variant arrives as an ordinary reply.
"""

_FULL_CONTRACT_V1 = (
    _BASE_CONTRACT.replace(
        "TELEGRAM INTERACTION CONTRACT v2", "TELEGRAM INTERACTION CONTRACT v1", 1
    )
    .replace(
        ", then proceed without an artificial delay",
        "",
        1,
    )
    .replace(
        "- Pause only for a material ambiguity, missing authority, destructive decision, explicit planning request, or a direct request to wait. Start, Clarify, and Cancel choices are for a real pending decision, not a mandatory pre-task ceremony.\n",
        "",
        1,
    )
)

_REMINDER_V1 = """TELEGRAM TRANSPORT REMINDER v1
Reply for a Telegram conversation: concise, conversational, and outcome-first. Ask only materially useful clarification questions. When a requested deliverable lacks audience, facts, format, or language and those choices materially affect it, ask one focused question before drafting; do not silently invent them. Put copyable text in a separate fenced block and stage deliverable files only in the exact per-turn directory supplied by the Hub. Attach a Markdown report only when substantial work merits it; choose the report structure for the actual result, with tables, diagrams, or images when they clarify it and real screenshots only when available and relevant. Never fabricate evidence; simple work needs only a short answer. Never claim Telegram UI actions that the Hub has not confirmed. Do not expose hidden reasoning. For a small closed choice (2–5 numbered options), end with one last line `[[choices: A | B]]`; the Hub numbers labels if needed, adds a last button «Свой вариант» and shows buttons. The Hub handles «Свой вариант» itself; the typed variant arrives as an ordinary reply.
"""

_RUNTIME_NOTES = {
    "codex": (
        "CODEX NOTE: Use visible commentary updates for meaningful progress on long work; "
        "do not turn hidden reasoning into progress narration. "
        "When you need the user's answer to proceed, finish any independent work, "
        "then ask in your final reply and end the turn. Use the choices line above for "
        "a closed question. The user's reply continues this session on the next turn. "
        "Do not rely on request_user_input or its async variant for Telegram delivery. "
        "An empty tool result gives you no answer. Never turn permission requests into chat choices. "
        "At the end of every turn, "
        "you must estimate the free context from available evidence. Treat estimates as "
        "approximate. If less than 60% remains or the next queued task needs substantial context, "
        "offer a fresh session at the nearest safe stopping point. Before that handoff, "
        "verify the result, update the owning docs and private handoff where applicable, "
        "clean up your temporary resources, and record minor open issues in BACKLOG.md. "
        "Summarize the current state, open checks, and next step in the final answer. "
        "End with the exact last line [[handoff]] or [[handoff: A | B]] for up to five "
        "relevant continuation options of at most 36 characters each; the Hub numbers them "
        "and adds a last «Свой вариант» button, which the Hub handles itself: it asks the owner to "
        "type the variant and passes it to the new session. Use the handoff "
        "marker alone, outside code fences. The Hub opens the "
        "new session with this summary and the selected option after the owner presses "
        "a handoff button. Keep tool output short: filter "
        "logs and files with tail, grep or counts instead of printing them whole."
    ),
    "claude": (
        "CLAUDE NOTE: Text you write before a tool call reaches the user as a progress "
        "message, so state your understanding before your first tool call. A Hub turn ends "
        "with your reply and cannot keep background work running, and every request "
        "re-reads the whole conversation. Keep one task per "
        "session; finish a large task with a short handoff (state, open checks, next step) "
        "so the user can start the next task with /new. Keep tool output short: filter logs "
        "and files with tail, grep or counts instead of printing them whole. Wait for a long "
        "check with one bounded command of at most about ten minutes rather than repeated "
        "polling; if it takes longer, end the turn stating what is running and how to check it."
    ),
    "opencode": (
        "OPENCODE NOTE: Keep provider diagnostics out of the conversational answer unless "
        "they are directly relevant to the user's request."
    ),
    "antigravity": (
        "ANTIGRAVITY NOTE: Do not repeat model, effort, context, or quota telemetry in the "
        "answer; the Hub renders available status separately."
    ),
    "gemini": (
        "GEMINI NOTE: Do not repeat model, context, or quota telemetry in the answer; the "
        "Hub renders available status separately."
    ),
    "hermes": (
        "HERMES NOTE: Preserve the native Gateway's safety and approval rules; this "
        "transport contract changes presentation, not authority."
    ),
}


def telegram_developer_instructions(*, runtime: str, new_session: bool) -> str:
    """Return stable Telegram instructions for a provider-native instruction channel."""

    if runtime in _PROGRESS_RUNTIMES:
        contract = _FULL_CONTRACT if new_session else _REMINDER
    else:
        contract = _FULL_CONTRACT_V1 if new_session else _REMINDER_V1
    runtime_note = _RUNTIME_NOTES.get(runtime)
    sections = [contract.strip()]
    if runtime_note is not None:
        sections.append(runtime_note)
    return "\n\n".join(sections)


def telegram_contract_version(runtime: str) -> int:
    """Return the accepted contract version for one runtime."""

    return (
        CODEX_TELEGRAM_CONTRACT_VERSION
        if runtime in _PROGRESS_RUNTIMES
        else TELEGRAM_CONTRACT_VERSION
    )


def telegram_contract_checkpoint(runtime: str) -> int | None:
    """Preserve the last version a transcript-based rollback can rely on.

    Claude's system prompt is invocation-local. Leave its stored version
    untouched so an older worker sends the full contract when needed.
    """

    return None if runtime == "claude" else telegram_contract_version(runtime)


def claude_system_prompt() -> str:
    """Full contract and Claude note for `--append-system-prompt` (ADR 0013).

    The flag applies to one invocation and is not stored in the session, so
    every Hub-owned Claude start and resume passes the full text.
    """

    return telegram_developer_instructions(runtime="claude", new_session=True)


def telegram_user_turn_prompt(
    user_turn: str,
    *,
    staging_dir: object | None = None,
    contacts: str = "",
    runtime: str | None = None,
) -> str:
    """Add only per-turn transport metadata to the user's productive text."""

    clean = user_turn.strip()
    if not clean:
        raise ValueError("Telegram user turn is empty")
    sections: list[str] = [TLIVE_APPROVAL_ONLY_MARKER]
    if runtime == "codex":
        # A loaded app-server thread can keep its original developer instructions
        # on resume. State the transport available to this turn independently.
        sections.append(
            "Questions reach Telegram in your final reply (optional [[choices: A | B]]). "
            "If blocked on clarification, ask there and end the turn. "
            "Native request_user_input tools do not guarantee Telegram delivery. "
            "An empty result is no answer. Keep permissions in native controls."
        )
    if staging_dir is not None:
        sections.append(
            "ARTIFACT DELIVERY DIRECTORY FOR THIS TURN:\n"
            f"{staging_dir}\n"
            "Place only deliberate user-facing deliverables there. Files elsewhere are not "
            "attached, and files left by other turns are never reused."
        )
    if contacts:
        sections.append(contacts)  # Agent mail addresses of this turn (ADR 0112).
    sections.append(f"CURRENT USER TURN:\n{clean}")
    return "\n\n".join(sections)


def telegram_turn_prompt(
    user_turn: str,
    *,
    runtime: str,
    new_session: bool,
    staging_dir: object | None = None,
    contacts: str = "",
) -> str:
    """Build a provider turn, with the contract only for runtimes without a native channel."""

    if runtime == "claude":
        # Claude receives the contract through its system prompt instead.
        return telegram_user_turn_prompt(user_turn, staging_dir=staging_dir, contacts=contacts)
    return "\n\n".join(
        (
            telegram_developer_instructions(runtime=runtime, new_session=new_session),
            telegram_user_turn_prompt(user_turn, staging_dir=staging_dir, contacts=contacts),
        )
    )
