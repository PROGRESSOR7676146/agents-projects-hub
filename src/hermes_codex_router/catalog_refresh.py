from __future__ import annotations

import subprocess
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from functools import partial
from pathlib import Path
from typing import Callable

from .claude_catalog import (
    ROUTE_SOURCE,
    catalog_write_lock,
    claude_route_environment,
    configured_claude_snapshot,
    fetch_route_model_rows,
    route_claude_snapshot,
)
from .codex_appserver import CodexAppServerClient, UnixWebSocketTransport
from .hub_config import HubConfig
from .model_selection import available_openai_models
from .provider_catalog import (
    DEFAULT_CATALOG_TTL,
    ProviderCatalogError,
    ProviderModel,
    antigravity_models,
    opencode_models,
    provider_source_version,
)
from .provider_catalog_cache import ProviderCatalogCache
from .served_models import ROUTE_RULES, read_served_models, record_route

Run = Callable[..., subprocess.CompletedProcess[str]]


def native_codex_catalog_source(model_provider: str | None) -> str:
    if model_provider is None:
        return "codex model/list openai-only"
    return f"codex model/list route-filtered {model_provider}"


def native_codex_models(config: HubConfig) -> tuple[ProviderModel, ...]:
    """Read capabilities only; never start a server, thread, or inference turn."""
    client = CodexAppServerClient(UnixWebSocketTransport(config.codex_socket_path))
    try:
        client.initialize()
        listed = client.list_models()
        discovered = available_openai_models(listed, model_provider=config.codex_model_provider)
        models = tuple(
            ProviderModel(model_id, model_id, efforts) for model_id, efforts in discovered.items()
        )
        if not models:
            raise ProviderCatalogError("Codex returned no usable models")
        return models
    finally:
        client.close()


@dataclass(frozen=True, slots=True)
class CatalogRefreshResult:
    refreshed: tuple[str, ...]
    failed: tuple[str, ...]
    added: dict[str, tuple[str, ...]]
    # Route checks (ADR 0120): menus hide what the route does not serve.
    hidden: dict[str, tuple[str, ...]] = field(default_factory=dict)
    route_failed: tuple[str, ...] = ()
    default_unserved: tuple[str, ...] = ()


def check_routes(
    config: HubConfig, cache: ProviderCatalogCache, *, now: datetime
) -> tuple[dict[str, tuple[str, ...]], tuple[str, ...], tuple[str, ...]]:
    """Read each configured route once per cycle; metadata only, never inference."""
    reads: dict[Path, dict[str, frozenset[str]] | None] = {}
    hidden: dict[str, tuple[str, ...]] = {}
    failed: list[str] = []
    default_unserved: list[str] = []
    for agent in config.agents:
        if agent.runtime not in ROUTE_RULES or agent.managed_externally:
            continue
        path = agent.catalog_route_environment
        if path is None:
            try:
                # A removed route setting must not keep filtering the menu.
                cache.clear_route(agent.agent_id)
            except OSError:
                pass  # Monitoring continues; the next cycle retries.
            continue
        if path not in reads:
            try:
                reads[path] = read_served_models(path)
            except (ProviderCatalogError, OSError, ValueError):
                reads[path] = None
        served = reads[path]
        try:
            if served is None:
                raise ProviderCatalogError("route model list is unavailable")
            outcome = record_route(cache, agent, served, now=now)
        except (ProviderCatalogError, OSError, ValueError):
            # Route unknown: the last good result and its age stay in place.
            failed.append(agent.agent_id)
            continue
        if outcome.snapshot is not None and outcome.snapshot.hidden:
            hidden[agent.agent_id] = outcome.snapshot.hidden
        if not outcome.default_served:
            default_unserved.append(agent.agent_id)
    return hidden, tuple(failed), tuple(default_unserved)


def refresh_provider_catalogs(
    config: HubConfig,
    *,
    now: datetime | None = None,
    max_age: timedelta = DEFAULT_CATALOG_TTL,
    run: Run = subprocess.run,
) -> CatalogRefreshResult:
    """Refresh stale catalogs from deterministic provider CLIs.

    This belongs to the monitor plane, never to Telegram command handling. A
    failed refresh preserves the last known-good snapshot.
    """
    observed_at = now or datetime.now(timezone.utc)
    if observed_at.tzinfo is None:
        observed_at = observed_at.replace(tzinfo=timezone.utc)
    cache = ProviderCatalogCache(config.state_path.with_name("provider-model-catalogs.json"))
    refreshed: list[str] = []
    failed: list[str] = []
    added: dict[str, tuple[str, ...]] = {}

    for agent in config.agents:
        if agent.managed_externally or agent.runtime not in {
            "codex",
            "claude",
            "opencode",
            "antigravity",
        }:
            continue
        if agent.runtime == "claude":
            before = cache.load(agent.agent_id)
            route = claude_route_environment(config.claude_file_permissions, agent)
            try:
                if route is None:
                    snapshot = configured_claude_snapshot(
                        cache, agent, now=observed_at, max_age=max_age
                    )
                elif (
                    before is not None
                    and before.source_version == ROUTE_SOURCE
                    and not cache.is_stale(agent.agent_id, max_age=max_age, now=observed_at)
                ):
                    continue
                else:
                    # Model metadata from the loopback route; no inference.
                    snapshot = route_claude_snapshot(
                        cache, agent, fetch_route_model_rows(route), now=observed_at
                    )
            except (ProviderCatalogError, OSError, ValueError):
                if route is not None:
                    try:
                        with catalog_write_lock(cache):
                            # Do not mark a catalog refreshed by another writer as failed.
                            if cache.load(agent.agent_id) == before:
                                cache.mark_failure(agent.agent_id, observed_at=observed_at)
                    except OSError:
                        pass  # Reporting a cache failure must not stop monitoring.
                failed.append(agent.agent_id)
                continue
            if snapshot != before:
                refreshed.append(agent.agent_id)
            continue
        if agent.runtime == "codex":
            before = cache.load(agent.agent_id)
            native_source = native_codex_catalog_source(config.codex_model_provider)
            if (
                before is not None
                and before.source_version == native_source
                and not cache.is_stale(agent.agent_id, max_age=max_age, now=observed_at)
            ):
                continue
            previous = cache.load(agent.agent_id, include_hidden=True)
            previous_ids = {item.model_id for item in previous.models} if previous else set()
            try:
                discovered = native_codex_models(config)
                cache.store(
                    agent.agent_id,
                    discovered,
                    source_version=native_source,
                    observed_at=observed_at,
                )
            except (OSError, RuntimeError):
                cache.mark_failure(agent.agent_id, observed_at=observed_at)
                failed.append(agent.agent_id)
                continue
            refreshed.append(agent.agent_id)
            new_ids = tuple(
                item.model_id for item in discovered if item.model_id not in previous_ids
            )
            if new_ids:
                added[agent.agent_id] = new_ids
            continue
        if not cache.is_stale(agent.agent_id, max_age=max_age, now=observed_at):
            continue
        before = cache.load(agent.agent_id, include_hidden=True)
        previous_ids = {item.model_id for item in before.models} if before else set()
        if agent.runtime == "opencode":
            executable = agent.executable or "opencode"
            discover: Callable[[], tuple[ProviderModel, ...]] = partial(
                opencode_models, executable, run=run
            )
        else:
            executable = agent.executable or "agy"
            discover = partial(antigravity_models, executable, run=run)
        try:
            models = discover()
            cache.store(
                agent.agent_id,
                models,
                source_version=provider_source_version(executable, run=run),
                observed_at=observed_at,
            )
        except (OSError, subprocess.SubprocessError, ProviderCatalogError, RuntimeError):
            cache.mark_failure(agent.agent_id, observed_at=observed_at)
            failed.append(agent.agent_id)
            continue
        refreshed.append(agent.agent_id)
        # From the discovery itself: a model the route hides is still reported.
        new_ids = tuple(item.model_id for item in models if item.model_id not in previous_ids)
        if before is not None and new_ids:
            added[agent.agent_id] = new_ids

    hidden, route_failed, default_unserved = check_routes(config, cache, now=observed_at)
    return CatalogRefreshResult(
        tuple(refreshed), tuple(failed), added, hidden, route_failed, default_unserved
    )
