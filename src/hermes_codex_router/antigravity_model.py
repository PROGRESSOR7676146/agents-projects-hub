from __future__ import annotations

# A selector such as `gemini-4-neon-high` names one model and one level. AGY
# sends the bare model name on the wire and carries the level separately, so a
# route must serve the bare name (ADR 0120). The vocabulary is closed: an
# unknown trailing word stays part of the model name.
LEVELS = ("minimal", "low", "medium", "high", "xhigh", "max")

# Verified exceptions where AGY sends a different wire name for every level.
_WIRE_EXCEPTIONS = {"gemini-3.1-pro": "gemini-3.1-pro-preview"}


def split_selector(selector: str) -> tuple[str, str | None]:
    """Return the model name and the recognized level suffix, if any."""
    base, separator, suffix = selector.rpartition("-")
    if separator and base and suffix in LEVELS:
        return base, suffix
    return selector, None


def wire_model(selector: str) -> str:
    """The model name AGY sends to its route for this menu model or selector."""
    base, _ = split_selector(selector)
    return _WIRE_EXCEPTIONS.get(base, base)


def model_arguments(model: str | None, effort: str | None) -> tuple[str, ...]:
    """Use the same AGY model selection for productive turns and native resume."""
    if not model:
        return ()
    selected = model
    if effort and effort != "default":
        selected = f"{split_selector(model)[0]}-{effort}"
    return ("--model", selected)
