from __future__ import annotations

import json
import subprocess
from collections import OrderedDict
from dataclasses import dataclass
from datetime import timedelta
from typing import Callable

from .antigravity_model import split_selector

Run = Callable[..., subprocess.CompletedProcess[str]]

# Metadata only; hourly so new models reach the selector without manual refresh.
DEFAULT_CATALOG_TTL = timedelta(hours=1)


class ProviderCatalogError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class ProviderModel:
    model_id: str
    label: str
    efforts: tuple[str, ...]


def _version_part(word: str) -> bool:
    return word.isdigit() and len(word) <= 2


def pretty_model_name(value: str) -> str:
    """Readable label from an ID: ``claude-opus-5-5`` becomes ``Claude Opus 5.5``.

    Adjacent short numbers form one dotted version; a date stays a separate word.
    """
    words: list[str] = []
    previous = ""
    for word in value.replace("_", "-").split("-"):
        if words and _version_part(word) and _version_part(previous):
            words[-1] += f".{word}"
        else:
            words.append(word.upper() if word.lower() == "gpt" else word.title())
        previous = word
    return " ".join(words)


def distinct_labels(models: tuple[ProviderModel, ...]) -> tuple[ProviderModel, ...]:
    """Show the exact ID where two models would otherwise read the same."""
    counts: dict[str, int] = {}
    for model in models:
        counts[model.label] = counts.get(model.label, 0) + 1
    return tuple(
        model
        if counts[model.label] == 1
        else ProviderModel(model.model_id, model.model_id, model.efforts)
        for model in models
    )


def _run_lines(argv: tuple[str, ...], run: Run) -> str:
    result = run(
        argv,
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()[:300]
        raise ProviderCatalogError(f"provider model catalog failed safely: {detail}")
    return result.stdout


def provider_source_version(executable: str, *, run: Run = subprocess.run) -> str | None:
    try:
        result = run(
            (executable, "--version"),
            check=False,
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    lines = (result.stdout or result.stderr).strip().splitlines()
    return lines[0][:128] if lines else None


def opencode_models(executable: str, *, run: Run = subprocess.run) -> tuple[ProviderModel, ...]:
    output = _run_lines((executable, "models", "opencode-go", "--verbose"), run)
    decoder = json.JSONDecoder()
    models: list[ProviderModel] = []
    position = 0
    while position < len(output):
        start = output.find("{", position)
        if start < 0:
            break
        try:
            value, consumed = decoder.raw_decode(output[start:])
        except json.JSONDecodeError:
            position = start + 1
            continue
        position = start + consumed
        if not isinstance(value, dict) or value.get("providerID") != "opencode-go":
            continue
        model_id = value.get("id")
        if not isinstance(model_id, str):
            continue
        name = value.get("name")
        variants = value.get("variants")
        efforts = (
            tuple(str(item) for item in variants)
            if isinstance(variants, dict) and variants
            else ("default",)
        )
        models.append(
            ProviderModel(
                f"opencode-go/{model_id}",
                str(name) if isinstance(name, str) else pretty_model_name(model_id),
                efforts,
            )
        )
    if not models:
        raise ProviderCatalogError("OpenCode returned no usable Go models")
    return tuple(models)


def antigravity_models(executable: str, *, run: Run = subprocess.run) -> tuple[ProviderModel, ...]:
    output = _run_lines((executable, "models"), run)
    grouped: OrderedDict[str, list[str]] = OrderedDict()
    for raw in output.splitlines():
        line = raw.strip()
        if not line:
            continue
        if "\t" in line:
            model_id = line.split("\t", 1)[0]
        elif " " in line:
            continue
        else:
            model_id = line
        base, level = split_selector(model_id)
        effort = level or "default"
        grouped.setdefault(base, [])
        if effort not in grouped[base]:
            grouped[base].append(effort)
    models = distinct_labels(
        tuple(
            ProviderModel(model_id, pretty_model_name(model_id), tuple(efforts))
            for model_id, efforts in grouped.items()
        )
    )
    if not models:
        raise ProviderCatalogError("Antigravity returned no usable models")
    return models
