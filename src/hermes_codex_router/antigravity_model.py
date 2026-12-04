from __future__ import annotations

import re
from collections.abc import Iterable

# A selector such as `gemini-4-neon-high` names one model and one level. AGY's
# built-in selectors send the bare model name on the wire and carry the level
# separately (ADR 0120). The vocabulary is closed: an unknown trailing word
# stays part of the model name.
LEVELS = ("minimal", "low", "medium", "high", "xhigh", "max")
# The levels AGY's `--effort` option accepts.
CLI_EFFORTS = frozenset({"low", "medium", "high", "xhigh", "max"})
# The menu's choice for an exact route ID that carries no level.
DEFAULT_EFFORT = "default"

# AGY's exact selector form sends the ID unchanged to its route (ADR 0122).
EXACT_PREFIX = "gemini-api://"
# Exact IDs come only from the route's own model list, never from Telegram.
_ROUTE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")

# Verified exceptions where AGY sends a different wire name for every level.
_WIRE_EXCEPTIONS = {"gemini-3.1-pro": "gemini-3.1-pro-preview"}


def split_selector(selector: str) -> tuple[str, str | None]:
    """Return the model name and the recognized level suffix, if any."""
    base, separator, suffix = selector.rpartition("-")
    if separator and base and suffix in LEVELS:
        return base, suffix
    return selector, None


def wire_model(selector: str) -> str:
    """The model name AGY's built-in selector sends for this menu model or selector."""
    base, _ = split_selector(selector)
    return _WIRE_EXCEPTIONS.get(base, base)


def valid_route_id(value: object) -> bool:
    return isinstance(value, str) and _ROUTE_ID.fullmatch(value) is not None


def group_route_ids(ids: Iterable[str]) -> dict[str, tuple[str, ...]]:
    """Menu models from the exact IDs a route serves (ADR 0122).

    IDs that differ only by a level suffix become one model with those levels;
    `default` stands for the ID without a suffix. Nothing is assumed about how
    a bare ID relates to its suffixed siblings: each stays its own choice.
    """
    groups: dict[str, set[str]] = {}
    for model_id in ids:
        if not valid_route_id(model_id):
            continue
        base, level = split_selector(model_id)
        groups.setdefault(base, set()).add(level or DEFAULT_EFFORT)
    order = (DEFAULT_EFFORT, *LEVELS)
    return {
        base: tuple(level for level in order if level in levels)
        for base, levels in sorted(groups.items())
    }


def serves(model: str, served: frozenset[str]) -> bool:
    """Whether a route serves this menu model in some exact or built-in form."""
    return (
        model in served
        or wire_model(model) in served
        or any(split_selector(name)[0] == model for name in served)
    )


def exact_route_id(model: str, effort: str | None, served: frozenset[str]) -> str | None:
    """The exact route ID that one menu choice launches, if the route serves it.

    A level names its own suffixed ID first. Otherwise the bare ID carries the
    level in `--effort`, which is the request AGY's built-in selector sends and
    which the proxy itself maps to a suffixed variant when one exists. A level
    AGY cannot send that way, and a model whose built-in selector targets a
    different wire name, keep the built-in selector so their meaning stays.
    """
    if model in _WIRE_EXCEPTIONS:
        return None
    level = effort if effort and effort != DEFAULT_EFFORT else None
    if level is not None:
        suffixed = f"{model}-{level}"
        if suffixed in served and valid_route_id(suffixed):
            return suffixed
        if level not in CLI_EFFORTS:
            return None
    if model in served and valid_route_id(model):
        return model
    return None


def request_served(model: str, effort: str | None, served: frozenset[str]) -> bool:
    """Whether the request this choice launches names a model the route serves.

    Family membership is for the menu; a launch is judged by its actual wire
    target: the exact ID, or else the built-in selector's bare wire name.
    """
    return exact_route_id(model, effort, served) is not None or wire_model(model) in served


def model_arguments(model: str | None, effort: str | None) -> tuple[str, ...]:
    """AGY's built-in selector: the path for installations without route evidence."""
    if not model:
        return ()
    selected = model
    if effort and effort != DEFAULT_EFFORT:
        selected = f"{split_selector(model)[0]}-{effort}"
    return ("--model", selected)


def launch_arguments(
    model: str | None, effort: str | None, served: frozenset[str] | None
) -> tuple[str, ...]:
    """One resolver for productive turns and native resume (ADR 0122).

    With route evidence the exact ID goes to the route unchanged, and the level
    travels in a matching `--effort`, so a proxy that picks variants by the
    requested level keeps the suffixed ID. Without evidence, or without an
    exact match, AGY's built-in selector keeps today's behavior.
    """
    if not model:
        return ()
    exact = exact_route_id(model, effort, served) if served is not None else None
    if exact is None:
        return model_arguments(model, effort)
    arguments: tuple[str, ...] = ("--model", EXACT_PREFIX + exact)
    if effort is not None and effort in CLI_EFFORTS:
        arguments += ("--effort", effort)
    return arguments
