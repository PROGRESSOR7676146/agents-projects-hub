from __future__ import annotations

import html
from datetime import datetime
from zoneinfo import ZoneInfo

from .codex_appserver import (
    LimitWindow,
    RateLimits,
    TurnResult,
    context_remaining_percent,
    context_remaining_tokens,
)
from .codex_turn_modes import goal_mode_label
from .quota_windows import quota_window_label
from .reply_choices import append_choice_suffix, extract_reply_choices
from .session_handoff import append_handoff_suffix, extract_handoff

_ABSENT_DETAIL_VALUES = {"", "unavailable", "unknown", "none", "n/a"}
_MONTH_LABELS = (
    "",
    "Jan.",
    "Feb.",
    "Mar.",
    "Apr.",
    "May",
    "June",
    "July",
    "Aug.",
    "Sept.",
    "Oct.",
    "Nov.",
    "Dec.",
)


def _available_detail(value: str | None) -> bool:
    return value is not None and value.strip().casefold() not in _ABSENT_DETAIL_VALUES


def _compact_details(details: dict[str, str]) -> str:
    session = details.get("Session", "").strip()
    agent = details.get("Agent", "").strip()
    model = details.get("Model", "").strip()
    effort = details.get("Effort", "").strip()

    # Older callers included the agent in both fields.  Accept that shape while
    # keeping the user-facing footer free of duplicate information.
    if session and agent and session.endswith(f" · {agent}"):
        session = session[: -len(f" · {agent}")]

    identity = f"Session: {session}" if _available_detail(session) else ""
    if _available_detail(agent):
        identity += f" / Agent: {agent}" if identity else f"Agent: {agent}"
    if _available_detail(model):
        model_label = model
        if _available_detail(effort):
            model_label = f"{model_label}-{effort.casefold()}"
        identity += f" · {model_label}" if identity else model_label

    telemetry: list[str] = []
    modes = details.get("Modes")
    if _available_detail(modes) and modes:
        telemetry.append(f"Modes: {modes.strip()}")
    context = details.get("Context remaining")
    if _available_detail(context):
        telemetry.append(f"Context remaining: {context}")

    window_keys: set[str] = set()
    for remaining_key in tuple(details):
        if remaining_key == "Context remaining" or not remaining_key.endswith(" remaining"):
            continue
        label = remaining_key
        reset_key = f"{remaining_key.removesuffix(' remaining')} reset"
        window_keys.update((remaining_key, reset_key))
        remaining = details.get(remaining_key)
        reset = details.get(reset_key)
        if not _available_detail(remaining) and not _available_detail(reset):
            continue
        value = remaining.strip() if _available_detail(remaining) and remaining else ""
        if _available_detail(reset) and reset:
            value = f"{value}, reset: {reset.strip()}" if value else f"reset: {reset.strip()}"
        telemetry.append(f"{label}: {value}")

    consumed = {
        "Session",
        "Agent",
        "Runtime",
        "Model",
        "Effort",
        "Modes",
        "Context remaining",
        *window_keys,
    }
    for key, value in details.items():
        if key in consumed or not _available_detail(value):
            continue
        label = "Usage" if key == "Usage windows" else key
        telemetry.append(f"{label}: {value.strip()}")

    return "\n".join(part for part in (identity, *telemetry) if part)


def format_agent_response(answer: str, details: dict[str, str], *, notices: str = "") -> str:
    answer, choices = extract_reply_choices(answer or "")
    handoff = None if choices else extract_handoff(answer)
    if handoff is not None:
        answer = handoff[0]
    # Only the provider answer can supply controls. Render Hub notices as ordinary text.
    visible = html.escape(
        (answer + notices) or "The agent completed without a visible text response."
    )
    # Agent text never forms a Hub control part: "&#91;" still shows "[".
    visible = visible.replace("[[hub-", "&#91;[hub-")
    block = _compact_details(details)
    if block:
        visible = f"{visible}\n\n<blockquote expandable>{html.escape(block)}</blockquote>"
    if handoff is not None:
        return append_handoff_suffix(visible, handoff[1])
    return append_choice_suffix(visible, choices)


def _reset_text(window: LimitWindow | None, timezone: ZoneInfo) -> str:
    if window is None or window.resets_at is None:
        return "unavailable"
    reset = datetime.fromtimestamp(window.resets_at, timezone)
    return f"{_MONTH_LABELS[reset.month]} {reset.day}, {reset:%H:%M}"


def _remaining_text(window: LimitWindow | None) -> str:
    if window is None:
        return "unavailable"
    return f"{window.remaining_percent}%"


def _context_remaining(result: TurnResult) -> str:
    percent = context_remaining_percent(result)
    tokens = context_remaining_tokens(result)
    if percent is None or tokens is None:
        return "unavailable"
    return f"{percent:.1f}% ({tokens:,} tokens)"


def format_telegram_response(
    *,
    result: TurnResult,
    agent: str,
    model: str,
    effort: str,
    session_label: str,
    limits: RateLimits,
    timezone_name: str,
    notices: str = "",
) -> str:
    timezone = ZoneInfo(timezone_name)
    details = {
        "Session": session_label,
        "Agent": agent,
        "Model": model,
        "Effort": effort,
        "Modes": goal_mode_label(result.modes) or "unavailable",
        "Context remaining": _context_remaining(result),
    }
    for slot, window in (("primary", limits.primary), ("secondary", limits.secondary)):
        label = quota_window_label(
            window.duration_minutes if window is not None else None,
            slot=slot,
            compact=False,
        )
        details[f"{label} remaining"] = _remaining_text(window)
        details[f"{label} reset"] = _reset_text(window, timezone)
    return format_agent_response(
        result.text
        if result.text or notices
        else "Codex completed the turn without a text response.",
        details,
        notices=notices,
    )
