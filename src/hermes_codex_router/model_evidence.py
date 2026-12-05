"""What real turns showed about each menu model (ADR 0124).

The menu learns only from turns the owner already ran: no extra request,
no inference, no separate store. The latest definite outcome of a model on an
agent within a bounded window ranks that model in the menu. Nothing is hidden
and nothing blocks a launch.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Literal, Protocol, TypeVar

# Provider refusals that name the model itself, not a limit, an outage or the
# account's access in general. Only adapter-tested codes belong here.
MODEL_REFUSAL_CODES = frozenset({"claude_model_not_found", "claude_model_unavailable"})
# A real outcome ranks its model for this long; after that the model is
# unverified again. Entitlements change without any version change.
EVIDENCE_WINDOW = timedelta(days=7)
REFUSED_MARK = "⚠️ "
_REASON_LIMIT = 200
_REASON_PREFIX = re.compile(r"^API Error:[^·]*·\s*")
_REASON_RESET = re.compile(r"\s*\(reset after [^)]*\)\s*$")
# Text that may carry an account, organisation, request or credential value.
_REASON_UNSAFE = re.compile(r"@|https?:|\d{6,}|[0-9a-fA-F]{16,}|[A-Za-z0-9_-]{32,}")
_REASON_ALLOWED = re.compile(r"[A-Za-z0-9 .,:;'\"()_\-/]+")


@dataclass(frozen=True, slots=True)
class ModelOutcome:
    """The latest definite real outcome of one model on one agent."""

    state: Literal["working", "refused"]
    at: datetime
    reason: str | None = None


def provider_reason(text: object) -> str | None:
    """The provider's own refusal sentence, or nothing when it is not safe to show.

    Claude CLI writes `API Error: Request rejected (429) · <provider text> (reset
    after 1s)`. Only the provider text is kept, and only when it is short,
    printable plain text without anything that looks like an identifier.
    The Hub never substitutes a guessed reason.
    """
    if not isinstance(text, str):
        return None
    value = _REASON_RESET.sub("", _REASON_PREFIX.sub("", text.strip())).strip()
    if (
        not value
        or len(value) > _REASON_LIMIT
        or _REASON_ALLOWED.fullmatch(value) is None
        or _REASON_UNSAFE.search(value) is not None
    ):
        return None
    return value


def latest_outcomes(
    rows: Iterable[tuple[str, str, str | None, str | None, datetime, str | None]],
) -> dict[str, ModelOutcome]:
    """Fold `(model, status, error_code, error_detail, at, actual_model)` rows.

    A completed turn counts only when the provider reported the requested model;
    a refusal counts only for a model-specific code. Anything else, such as a
    limit, an outage, a timeout or an uncertain end, proves nothing and leaves
    the earlier outcome in place. The newest definite outcome wins.
    """
    outcomes: dict[str, ModelOutcome] = {}
    for model, status, error_code, error_detail, at, actual_model in rows:
        if status in {"completed", "result_ready"} and actual_model == model:
            outcome = ModelOutcome("working", at)
        elif status == "failed" and error_code in MODEL_REFUSAL_CODES:
            outcome = ModelOutcome("refused", at, provider_reason(error_detail))
        else:
            continue
        previous = outcomes.get(model)
        if previous is None or previous.at <= at:
            outcomes[model] = outcome
    return outcomes


def read_model_outcomes(
    connection: sqlite3.Connection, agent_id: str, *, now: datetime | None = None
) -> dict[str, ModelOutcome]:
    """Fold the agent's job rows of the evidence window; a read, no request."""
    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    rows = connection.execute(
        """SELECT j.model, j.status, j.error_code, j.error_detail, j.updated_at,
                  r.actual_model
           FROM provider_jobs AS j
           LEFT JOIN provider_job_results AS r ON r.job_id = j.job_id
           WHERE j.agent_id = ? AND j.updated_at >= ?
             AND j.status IN ('completed', 'result_ready', 'failed')
           ORDER BY j.updated_at, j.rowid""",
        (agent_id, (current - EVIDENCE_WINDOW).isoformat()),
    ).fetchall()
    folded: list[tuple[str, str, str | None, str | None, datetime, str | None]] = []
    for model, status, error_code, error_detail, updated_at, actual_model in rows:
        try:
            at = datetime.fromisoformat(updated_at)
        except (TypeError, ValueError):
            continue
        if at.tzinfo is None:
            continue
        folded.append((model, status, error_code, error_detail, at, actual_model))
    return latest_outcomes(folded)


class _MenuModel(Protocol):
    @property
    def model_id(self) -> str: ...


M = TypeVar("M", bound=_MenuModel)


def rank_models(
    models: Sequence[M], outcomes: dict[str, ModelOutcome], pinned: Sequence[str]
) -> tuple[M, ...]:
    """Default and current choice first, then working, unverified and refused.

    The order inside each group is the catalog's own, so a menu without any
    evidence keeps its order apart from the pinned choices.
    """
    pinned_order = {model_id: index for index, model_id in enumerate(dict.fromkeys(pinned))}

    def tier(item: tuple[int, M]) -> tuple[int, int, int]:
        index, model = item
        if model.model_id in pinned_order:
            return (0, pinned_order[model.model_id], index)
        outcome = outcomes.get(model.model_id)
        if outcome is None:
            return (2, 0, index)
        return (1 if outcome.state == "working" else 3, 0, index)

    return tuple(model for _, model in sorted(enumerate(models), key=tier))


def refused_note(
    models: Sequence[tuple[str, str]], outcomes: dict[str, ModelOutcome], *, limit: int = 3
) -> str:
    """Menu lines for refused models on this page: when, and the provider's words."""
    lines: list[str] = []
    for model_id, label in models:
        outcome = outcomes.get(model_id)
        if outcome is None or outcome.state != "refused":
            continue
        reason = f": {outcome.reason}" if outcome.reason else ""
        lines.append(f"{REFUSED_MARK}{label} — provider refused on {outcome.at:%Y-%m-%d}{reason}")
        if len(lines) == limit:
            break
    return "\n".join(lines)


class _MarkedModel(_MenuModel, Protocol):
    @property
    def label(self) -> str: ...

    @property
    def is_new(self) -> bool: ...


def menu_mark(model: _MarkedModel, outcomes: dict[str, ModelOutcome]) -> str:
    """A recent provider refusal outranks the "new" highlight on a button."""
    outcome = outcomes.get(model.model_id)
    if outcome is not None and outcome.state == "refused":
        return REFUSED_MARK
    if model.is_new and "🆕" not in model.label and not model.label.lower().endswith("(new)"):
        return "🆕 "
    return ""
