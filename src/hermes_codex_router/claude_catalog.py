"""Claude choices: explicit configuration, else the CPA route's model metadata.

Neither proves availability, entitlement or billing. Route discovery reads only
the loopback proxy's model list (no inference) and keeps Anthropic-owned models.
"""

from __future__ import annotations

import http.client
import json
import re
import time
import urllib.request
from collections.abc import Sequence
from datetime import datetime, timedelta
from pathlib import Path
from typing import Protocol

from .provider_catalog import DEFAULT_CATALOG_TTL, ProviderCatalogError, ProviderModel
from .provider_catalog_cache import (
    CatalogSnapshot,
    ProviderCatalogCache,
    catalog_write_lock,
)

CLAUDE_EFFORTS = frozenset({"low", "medium", "high", "xhigh", "max"})
_EFFORT_ORDER = ("low", "medium", "high", "xhigh", "max")
CONFIGURED_SOURCE = "configured Claude choices; availability unverified"
ROUTE_SOURCE = "Claude route model list; availability unverified"
# Presentation only (ADR 0122): any family word parses; other names still appear.
_ROUTE_MODEL = re.compile(r"claude-([a-z]+)-([0-9]{1,2})(?:-([0-9]{1,2}))?(?:-([0-9]{8}))?")
_ROUTE_DEADLINE_SECONDS = 15.0
_FAMILIES = ("fable", "opus", "sonnet", "haiku")
_MAX_ROUTE_BYTES = 1024 * 1024
_MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/+-]{0,127}")
# Older route names put the version first ("Claude 4.6 Opus").
_VERSION_FIRST_LABEL = re.compile(r"Claude ([0-9]+(?:\.[0-9]+)*) (Fable|Opus|Sonnet|Haiku)")


class ClaudeRouteSettings(Protocol):
    @property
    def profile(self) -> str: ...

    @property
    def route_environment(self) -> Path | None: ...


class ClaudeCatalogAgent(Protocol):
    @property
    def agent_id(self) -> str: ...

    @property
    def default_model(self) -> str: ...

    @property
    def default_effort(self) -> str: ...

    @property
    def model_catalog(self) -> tuple[ProviderModel, ...] | None: ...

    @property
    def auth_route(self) -> str: ...


def claude_route_environment(
    permissions: ClaudeRouteSettings | None, agent: ClaudeCatalogAgent
) -> Path | None:
    """The route file when this agent's catalog comes from the route, else none."""
    if (
        permissions is None
        or permissions.profile != "host"
        or agent.auth_route != "cpa"
        or agent.model_catalog
    ):
        return None
    return permissions.route_environment


def parse_claude_catalog(
    value: object, *, default_model: str, default_effort: str
) -> tuple[ProviderModel, ...]:
    if not isinstance(value, list) or not 1 <= len(value) <= 32:
        raise ValueError("model_catalog must contain 1–32 configured Claude choices")
    models: list[ProviderModel] = []
    seen: set[str] = set()
    for row in value:
        if not isinstance(row, dict) or set(row) != {"model_id", "label", "efforts"}:
            raise ValueError("model_catalog entries require model_id, label and efforts only")
        model_id, label, efforts = row["model_id"], row["label"], row["efforts"]
        if not isinstance(model_id, str) or not _MODEL_ID.fullmatch(model_id) or model_id in seen:
            raise ValueError("model_catalog model_id must be unique and bounded ASCII")
        if (
            not isinstance(label, str)
            or not 1 <= len(label) <= 96
            or not label.isprintable()
            or label != label.strip()
        ):
            raise ValueError("model_catalog labels must contain 1–96 printable characters")
        if (
            not isinstance(efforts, list)
            or not 1 <= len(efforts) <= len(CLAUDE_EFFORTS)
            or not all(isinstance(effort, str) and effort in CLAUDE_EFFORTS for effort in efforts)
            or len(set(efforts)) != len(efforts)
        ):
            raise ValueError("model_catalog efforts must be a unique supported Claude subset")
        seen.add(model_id)
        models.append(ProviderModel(model_id, label, tuple(efforts)))
    if not any(
        model.model_id == default_model and default_effort in model.efforts for model in models
    ):
        raise ValueError("model_catalog must include the configured default model and effort")
    return tuple(models)


def configured_claude_models(agent: ClaudeCatalogAgent) -> tuple[ProviderModel, ...]:
    return agent.model_catalog or (
        ProviderModel(agent.default_model, agent.default_model, (agent.default_effort,)),
    )


def configured_claude_snapshot(
    cache: ProviderCatalogCache,
    agent: ClaudeCatalogAgent,
    *,
    refresh: bool = False,
    now: datetime | None = None,
    max_age: timedelta = DEFAULT_CATALOG_TTL,
) -> CatalogSnapshot:
    models = configured_claude_models(agent)
    before = cache.load(agent.agent_id)
    if (
        not refresh
        and before is not None
        and before.source_version == CONFIGURED_SOURCE
        and tuple((model.model_id, model.label, model.efforts) for model in before.models)
        == tuple((model.model_id, model.label, model.efforts) for model in models)
        and not cache.is_stale(agent.agent_id, max_age=max_age, now=now)
    ):
        return before
    snapshot = cache.store(
        agent.agent_id, models, source_version=CONFIGURED_SOURCE, observed_at=now
    )
    # Store reloads the shared file. A monitor with older configuration may
    # replace it between the write and read; that must never authorize a choice.
    if (
        snapshot.agent_id != agent.agent_id
        or snapshot.source_version != CONFIGURED_SOURCE
        or tuple((model.model_id, model.label, model.efforts) for model in snapshot.models)
        != tuple((model.model_id, model.label, model.efforts) for model in models)
    ):
        raise ProviderCatalogError("configured Claude choices changed during cache reconciliation")
    return snapshot


def route_claude_models(
    rows: object, *, default_model: str, default_effort: str
) -> tuple[ProviderModel, ...]:
    """Every Anthropic model in a proxy model list, newest per family first (ADR 0122).

    The newest model of each known family leads as a quick pick with the
    efforts the selector always offered. Older versions, new families and names
    that do not parse follow, offered at the configured effort only: their
    names are for presentation, not proof of effort support. Proxy aliases owned by
    other providers are never offered as Claude choices.
    """
    parsed: list[tuple[str, tuple[int, int, int], str, str]] = []
    other: list[tuple[str, str]] = []
    seen: set[str] = set()
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        model_id = row.get("id")
        if not isinstance(model_id, str):
            continue
        if row.get("owned_by") != "anthropic":
            if model_id == default_model:
                # The configured default must not be another provider's alias.
                raise ProviderCatalogError(
                    "the default Claude model is not Anthropic on this route"
                )
            continue
        if model_id in seen or _MODEL_ID.fullmatch(model_id) is None:
            continue
        seen.add(model_id)
        display = row.get("display_name")
        label = display.strip() if isinstance(display, str) and display.strip() else model_id
        if len(label) > 96 or not label.isprintable():
            label = model_id
        reordered = _VERSION_FIRST_LABEL.fullmatch(label)
        if reordered is not None:
            label = f"Claude {reordered[2]} {reordered[1]}"
        match = _ROUTE_MODEL.fullmatch(model_id)
        if match is None:
            other.append((model_id, label))
            continue
        # Undated identifiers name the current release, so they rank above dated ones.
        dated = int(match[4]) if match[4] else 99999999
        parsed.append((match[1], (int(match[2]), int(match[3] or 0), dated), model_id, label))
    families = sorted(
        {family for family, *_ in parsed},
        key=lambda family: (
            _FAMILIES.index(family) if family in _FAMILIES else len(_FAMILIES),
            family,
        ),
    )
    # Equal numeric versions fall back to the ID, so row order never decides.
    ordered = sorted(
        parsed,
        key=lambda item: (families.index(item[0]), tuple(-n for n in item[1]), item[2]),
    )
    # Quick picks only for the known families: a new family's name is not
    # evidence that it supports the full effort list.
    newest = {
        family: next(item for item in ordered if item[0] == family)
        for family in families
        if family in _FAMILIES
    }
    models: list[ProviderModel] = []
    for family in newest:
        _, _, model_id, label = newest[family]
        efforts = (
            (default_effort,)
            if family == "haiku"
            else tuple(sorted(CLAUDE_EFFORTS, key=_EFFORT_ORDER.index))
        )
        models.append(ProviderModel(model_id, label, efforts))
    quick = {item[2] for item in newest.values()}
    for _, _, model_id, label in ordered:
        if model_id not in quick:
            models.append(ProviderModel(model_id, label, (default_effort,)))
    for model_id, label in sorted(other, reverse=True):
        models.append(ProviderModel(model_id, label, (default_effort,)))
    if not any(model.model_id == default_model for model in models):
        models.append(ProviderModel(default_model, default_model, (default_effort,)))
    return tuple(models)


def fetch_route_model_rows(route_environment: Path, *, anthropic: bool = True) -> list[object]:
    """Read the loopback proxy's model list; metadata only, never inference.

    The Anthropic form carries display names for Claude. Other providers use the
    plain form, whose rows keep each provider's own model names (ADR 0120).
    """
    from .claude_local import read_route_environment

    route = read_route_environment(route_environment)
    headers = {"Authorization": "Bearer " + route["ANTHROPIC_AUTH_TOKEN"]}
    if anthropic:
        headers["anthropic-version"] = "2023-06-01"
    request = urllib.request.Request(
        route["ANTHROPIC_BASE_URL"].rstrip("/") + "/v1/models", headers=headers
    )

    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args: object, **kwargs: object) -> None:
            raise ProviderCatalogError("Claude route model list redirected")

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)
    deadline = time.monotonic() + _ROUTE_DEADLINE_SECONDS
    body = b""
    try:
        with opener.open(request, timeout=10) as response:
            while chunk := response.read(65536):
                body += chunk
                if len(body) > _MAX_ROUTE_BYTES:
                    raise ProviderCatalogError("Claude route model list is too large")
                if time.monotonic() > deadline:
                    raise ProviderCatalogError("Claude route model list took too long")
    except http.client.HTTPException as error:
        raise ProviderCatalogError("Claude route model list failed") from error
    document = json.loads(body)
    rows = document.get("data") if isinstance(document, dict) else None
    if not isinstance(rows, list):
        raise ProviderCatalogError("Claude route model list is malformed")
    return rows


def route_claude_snapshot(
    cache: ProviderCatalogCache,
    agent: ClaudeCatalogAgent,
    rows: Sequence[object],
    *,
    now: datetime | None = None,
) -> CatalogSnapshot:
    models = route_claude_models(
        rows, default_model=agent.default_model, default_effort=agent.default_effort
    )
    with catalog_write_lock(cache):
        return cache.store(agent.agent_id, models, source_version=ROUTE_SOURCE, observed_at=now)


def controller_claude_snapshot(
    cache: ProviderCatalogCache,
    agent: ClaudeCatalogAgent,
    permissions: ClaudeRouteSettings | None,
    *,
    refresh: bool = False,
    max_age: timedelta = DEFAULT_CATALOG_TTL,
) -> CatalogSnapshot:
    """Cache-only Controller view: the route catalog, else the configured fallback.

    Under the write lock the fallback never replaces a route catalog that the
    monitor stored after the first read.
    """
    if snapshot := cached_claude_snapshot(cache, agent, permissions):
        return snapshot
    with catalog_write_lock(cache):
        if snapshot := cached_claude_snapshot(cache, agent, permissions):
            return snapshot
        return configured_claude_snapshot(cache, agent, refresh=refresh, max_age=max_age)


def cached_claude_snapshot(
    cache: ProviderCatalogCache,
    agent: ClaudeCatalogAgent,
    permissions: ClaudeRouteSettings | None,
) -> CatalogSnapshot | None:
    """A saved route catalog that still offers the configured default, else none."""
    if claude_route_environment(permissions, agent) is None:
        return None
    snapshot = cache.load(agent.agent_id)
    if (
        snapshot is None
        or snapshot.source_version != ROUTE_SOURCE
        or not any(
            model.model_id == agent.default_model and agent.default_effort in model.efforts
            for model in snapshot.models
        )
    ):
        return None
    return snapshot
