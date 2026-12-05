"""What real turns showed about each menu model (ADR 0124).

The menu learns only from turns the owner already ran: no extra request,
no inference, no separate store. The latest definite outcome of a model on an
agent within a bounded window ranks that model in the menu. Nothing is hidden
and nothing blocks a launch.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Literal, Protocol, TypeVar

from .diagnostic_log import survived

# Provider refusals that name the model itself, not a limit, an outage or the
# account's access in general. Only the Claude adapter emits these codes, and
# the Hub starts Claude without a fallback model, so the refusal belongs to
# the requested model. Only adapter-tested codes belong here.
MODEL_REFUSAL_CODES = frozenset({"claude_model_not_found", "claude_model_unavailable"})
# A real outcome ranks its model for this long; after that the model is
# unverified again. Entitlements change without any version change.
EVIDENCE_WINDOW = timedelta(days=7)
REFUSED_MARK = "⚠️ "
# Exact provider sentences that carry no account, organisation, request or
# credential value. Only these are quoted or stored; any other text is not.
PROVIDER_SENTENCES = ("Usage credits are required for this model.",)

_OUTCOME_QUERY = """
    SELECT j.model, j.status, j.error_code, j.error_detail, j.updated_at,
           r.actual_model, r.created_at
    FROM provider_jobs AS j
    LEFT JOIN provider_job_results AS r ON r.job_id = j.job_id
    WHERE j.agent_id = ? AND j.updated_at >= ?
      AND (j.status IN ('completed', 'result_ready')
           OR (j.status = 'failed' AND j.error_code IN ({codes})))
""".format(codes=", ".join(f"'{code}'" for code in sorted(MODEL_REFUSAL_CODES)))


@dataclass(frozen=True, slots=True)
class ModelOutcome:
    """The latest definite real outcome of one model on one agent."""

    state: Literal["working", "refused"]
    at: datetime
    reason: str | None = None


def provider_reason(text: object) -> str | None:
    """The provider's own vetted refusal sentence found in `text`, or nothing.

    The Hub quotes only an exact sentence from `PROVIDER_SENTENCES`, never
    other provider text, and never substitutes a guessed reason.
    """
    if not isinstance(text, str):
        return None
    folded = text.casefold()
    return next((known for known in PROVIDER_SENTENCES if known.casefold() in folded), None)


def latest_outcomes(
    rows: Iterable[tuple[str, str, str | None, str | None, datetime, str | None]],
) -> dict[str, ModelOutcome]:
    """Fold `(model, status, error_code, error_detail, at, actual_model)` rows.

    `at` is when the provider answered: the result's time for a success, the
    terminal failure's time for a refusal. A completed turn counts only when
    the recorded model is the requested one; a refusal counts only for a
    model-specific code. Anything else, such as a limit, an outage, a timeout,
    a stop or an uncertain end, proves nothing and leaves the earlier outcome
    in place. The newest definite outcome wins.
    """
    outcomes: dict[str, ModelOutcome] = {}
    for model, status, error_code, error_detail, at, actual_model in rows:
        if status in {"completed", "result_ready"} and actual_model == model:
            outcome = ModelOutcome("working", at)
        elif status == "failed" and error_code in MODEL_REFUSAL_CODES:
            stored = error_detail if error_detail in PROVIDER_SENTENCES else None
            outcome = ModelOutcome("refused", at, stored)
        else:
            continue
        previous = outcomes.get(model)
        if previous is None or previous.at <= at:
            outcomes[model] = outcome
    return outcomes


def _utc(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed.astimezone(timezone.utc) if parsed.tzinfo is not None else None


def read_model_outcomes(
    connection: sqlite3.Connection, agent_id: str, *, now: datetime | None = None
) -> dict[str, ModelOutcome]:
    """Fold the agent's job rows of the evidence window; a read, no request.

    The evidence is optional: a database error leaves the menu unranked.
    """
    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    cutoff = current - EVIDENCE_WINDOW
    try:
        # A row's last update is never earlier than its outcome, so this
        # bound only narrows the read; the outcome time is checked below.
        rows = connection.execute(_OUTCOME_QUERY, (agent_id, cutoff.isoformat())).fetchall()
    except sqlite3.Error as exc:
        survived("model_evidence.read", exc)
        return {}
    folded: list[tuple[str, str, str | None, str | None, datetime, str | None]] = []
    for model, status, error_code, error_detail, updated_at, actual_model, result_at in rows:
        at = _utc(result_at if status != "failed" else updated_at)
        if at is None or at < cutoff:
            continue
        folded.append((model, status, error_code, error_detail, at, actual_model))
    return latest_outcomes(sorted(folded, key=lambda row: row[4]))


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


def refused_note(models: Sequence[tuple[str, str]], outcomes: dict[str, ModelOutcome]) -> str:
    """Menu lines for refused models on this page: when, and the provider's words."""
    lines: list[str] = []
    for model_id, label in models:
        outcome = outcomes.get(model_id)
        if outcome is None or outcome.state != "refused":
            continue
        reason = f": {outcome.reason}" if outcome.reason else ""
        lines.append(f"{REFUSED_MARK}{label} — provider refused on {outcome.at:%Y-%m-%d}{reason}")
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
