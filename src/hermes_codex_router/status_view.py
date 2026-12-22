from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from .claude_usage import format_tokens
from .codex_appserver import LimitWindow, RateLimits
from .provider_limits import ProviderLimit
from .quota_windows import quota_window_label


def _name(value: str) -> str:
    if value == "gpt-5.6-sol":
        return "GPT-5.6 Sol"
    return value.replace("_", " ").replace("-", " ").title()


def _health(remaining: int | None, *, warning: int = 20) -> str:
    if remaining is None:
        return "🟡"
    if remaining <= 0:
        return "🔴"
    if remaining <= warning:
        return "🟡"
    return "🟢"


def _provider_problem(state: str | None, error_code: str | None) -> str | None:
    if state == "unknown":
        return "🟡 Provider availability unknown"
    if state == "unavailable":
        if error_code == "unsupported_network_location":
            return "🔴 Current network location unsupported"
        return "🔴 Provider unavailable"
    if state in {"limited", "exhausted"}:
        return "🔴 Provider limit reached"
    return None


def _window(
    label: str,
    window: LimitWindow | None,
    timezone: ZoneInfo,
    *,
    stale: bool = False,
) -> str | None:
    if window is None:
        return None
    marker = "🟡" if stale else _health(window.remaining_percent)
    text = f"{marker} {label} {window.remaining_percent}%"
    if window.resets_at is not None:
        reset = datetime.fromtimestamp(window.resets_at, timezone)
        text += f" ↻ {reset:%d.%m %H:%M}"
    if stale:
        text += " · cached"
    return text


def format_session_status(
    *,
    agent: str,
    model: str,
    effort: str,
    writer: str,
    context_remaining: float | None,
    account_hint: str | None,
    limits: RateLimits,
    timezone_name: str,
    limits_stale: bool = False,
    provider_state: str | None = None,
    provider_error_code: str | None = None,
    context_tokens: int | None = None,
    context_estimate: str | None = None,
) -> str:
    headline = f"{agent} · {_name(model)} · {effort.title()}"
    if writer != "telegram":
        headline += f" · {writer.title()}"
    detail: list[str] = []
    if context_remaining is not None:
        detail.append(f"Context {context_remaining:.1f}%")
    elif context_tokens is not None:
        detail.append(f"Context {format_tokens(context_tokens)} (last request)")
        if context_estimate:
            detail.append(f"Context remaining {context_estimate}")
    if account_hint:
        detail.append(f"Account {account_hint}")
    lines = [headline]
    if detail:
        lines.append(" · ".join(detail))
    if problem := _provider_problem(provider_state, provider_error_code):
        lines.append(problem)
    timezone = ZoneInfo(timezone_name)
    windows = [
        value
        for value in (
            _window(
                quota_window_label(
                    limits.primary.duration_minutes if limits.primary else None,
                    slot="primary",
                    compact=True,
                ),
                limits.primary,
                timezone,
                stale=limits_stale,
            ),
            _window(
                quota_window_label(
                    limits.secondary.duration_minutes if limits.secondary else None,
                    slot="secondary",
                    compact=True,
                ),
                limits.secondary,
                timezone,
                stale=limits_stale,
            ),
        )
        if value is not None
    ]
    lines.extend(windows)
    return "\n".join(lines)


def format_accounts(
    *,
    include_opencode_go: bool,
    opencode_limit: ProviderLimit | None = None,
    provider_account_hints: dict[str, tuple[str, ...]] | None = None,
    provider_limits: dict[str, ProviderLimit] | None = None,
    provider_current_accounts: dict[str, str] | None = None,
    provider_states: dict[str, str] | None = None,
    provider_error_codes: dict[str, str] | None = None,
    timezone_name: str = "Europe/Moscow",
) -> str:
    lines: list[str] = []
    if include_opencode_go:
        if lines:
            lines.append("")
        lines.extend(("OpenCode Go", "🟢 plan: 5h $12 · week $30 · month $60"))
        if opencode_limit is not None:
            reset = datetime.fromtimestamp(opencode_limit.resets_at, ZoneInfo(timezone_name))
            label = {
                "5-hour": "5h",
                "weekly": "Week",
                "monthly": "Month",
            }.get(opencode_limit.window, opencode_limit.window)
            lines.append(
                f"{_health(opencode_limit.remaining_percent)} {label} "
                f"{opencode_limit.remaining_percent}% ↻ {reset:%d.%m %H:%M}"
            )
    for provider, hints in (provider_account_hints or {}).items():
        if lines:
            lines.append("")
        lines.append(provider.replace("_", " ").replace("-", " ").title())
        state = (provider_states or {}).get(provider)
        problem = _provider_problem(state, (provider_error_codes or {}).get(provider))
        if problem:
            lines.append(problem)
        limit = (provider_limits or {}).get(provider)
        current = (provider_current_accounts or {}).get(provider)
        matched = False
        for hint in hints:
            display_hint = hint if hint.endswith("…") else f"{hint}…"
            if limit is not None and current is not None and current.startswith(hint):
                reset = datetime.fromtimestamp(limit.resets_at, ZoneInfo(timezone_name))
                marker = (
                    "🔴"
                    if state in {"unavailable", "limited", "exhausted"}
                    else "🟡"
                    if state == "unknown"
                    else _health(limit.remaining_percent)
                )
                lines.append(
                    f"{marker} ✓ {display_hint} · quota "
                    f"{limit.remaining_percent}% ↻ {reset:%d.%m %H:%M}"
                )
                matched = True
            else:
                lines.append(f"🟡 {display_hint} · limits unknown")
        if limit is not None and not matched:
            reset = datetime.fromtimestamp(limit.resets_at, ZoneInfo(timezone_name))
            lines.append(
                f"{_health(limit.remaining_percent)} current account unknown · quota "
                f"{limit.remaining_percent}% ↻ {reset:%d.%m %H:%M}"
            )
    return "\n".join(lines)
