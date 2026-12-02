from __future__ import annotations

import re

# The CPA route's exact refusal of a model it does not serve.
_ROUTE_UNKNOWN_MODEL = re.compile(
    r"unknown provider for model ([A-Za-z0-9][A-Za-z0-9._:/-]{0,199})"
)


def model_arguments(model: str | None, effort: str | None) -> tuple[str, ...]:
    """Use the same AGY model selection for productive turns and native resume."""
    if not model:
        return ()
    selected = model
    if effort and effort != "default":
        base, separator, suffix = model.rpartition("-")
        if separator and suffix in {"low", "medium", "high"}:
            selected = base
        selected = f"{selected}-{effort}"
    return ("--model", selected)


def turn_models(argv: object, model: str | None) -> frozenset[str]:
    """The turn's requested model and the exact ``--model`` value AGY received."""
    models = {model} if model else set()
    if isinstance(argv, (list, tuple)):
        for index, value in enumerate(argv[:-1]):
            if value == "--model" and isinstance(argv[index + 1], str) and argv[index + 1]:
                models.add(argv[index + 1])
    return frozenset(models)


def route_refused_turn_model(output: str, models: frozenset[str]) -> bool:
    """Whether the provider route refused this turn's own model.

    The route refuses every request for a model it does not serve, so the
    turn's first model request already failed: the agent received no answer
    and could not call a tool. A refusal naming any other model, or a turn
    without an explicit model, proves nothing and stays uncertain.
    """
    if not models or "model_not_found" not in output:
        return False
    named = set(_ROUTE_UNKNOWN_MODEL.findall(output))
    return bool(named) and named <= models
