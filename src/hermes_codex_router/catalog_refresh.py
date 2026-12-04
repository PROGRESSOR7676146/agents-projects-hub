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
from .hub_config import AgentDefinition, HubConfig
from .model_selection import available_openai_models
from .provider_catalog import (
    DEFAULT_CATALOG_TTL,
    ProviderCatalogError,
    ProviderModel,
    antigravity_models,
    opencode_models,
    provider_source_version,
)
from .provider_catalog_cache import PROVIDER_SELECTED, ProviderCatalogCache
from .served_models import (
    ROUTE_RULES,
    antigravity_route_models,
    default_request_served,
    read_served_models,
    record_route,
)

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


# A cache written by releases that still shipped a built-in Antigravity list.
LEGACY_FALLBACK = "built-in fallback"


def _mark_failure(cache: ProviderCatalogCache, agent_id: str, observed_at: datetime) -> None:
    try:
        cache.mark_failure(agent_id, observed_at=observed_at)
    except OSError:
        pass  # Reporting a cache failure must not stop monitoring.


def _replace_legacy_fallback(
    cache: ProviderCatalogCache, agent: AgentDefinition, observed_at: datetime
) -> None:
    """The retired built-in list is not a last good discovery (ADR 0120)."""
    try:
        cache.store(
            agent.agent_id,
            (ProviderModel(agent.default_model, agent.default_model, (agent.default_effort,)),),
            source_version="configured fallback",
            observed_at=observed_at,
        )
    except OSError:
        pass


# Owner decision (2026-12-02): hourly while the Hub is in use, much rarer when idle.
ACTIVE_REFRESH = DEFAULT_CATALOG_TTL
IDLE_REFRESH = timedelta(hours=12)


def _antigravity_route_discovery(
    route_environment: Path,
    executable: str,
    run: Run,
    reads: list[dict[str, frozenset[str]]],
) -> tuple[ProviderModel, ...]:
    """Antigravity choices from the account's route, ordered by AGY's own table.

    The read is kept in `reads`, so the caller records the same evidence for
    the route check and the launch resolver: menu and launch never disagree.
    """
    try:
        read = read_served_models(route_environment)
    except ValueError as error:  # malformed JSON from the route
        raise ProviderCatalogError("route model list is malformed") from error
    try:
        table = antigravity_models(executable, run=run)
    except (OSError, subprocess.SubprocessError, ProviderCatalogError):
        table = ()  # the table only orders the menu and adds levels to bare IDs
    models = antigravity_route_models(read.get("antigravity", frozenset()), table)
    reads.append(read)
    return models


ACTIVITY_WINDOW = timedelta(hours=3)


def refresh_interval(last_activity_at: datetime | None, now: datetime) -> timedelta:
    """Hourly unless the last incoming message is older than the activity window."""
    if last_activity_at is not None and now - last_activity_at > ACTIVITY_WINDOW:
        return IDLE_REFRESH
    return ACTIVE_REFRESH


def check_routes(
    config: HubConfig, cache: ProviderCatalogCache, *, now: datetime, max_age: timedelta
) -> tuple[dict[str, tuple[str, ...]], tuple[str, ...], tuple[str, ...]]:
    """Read each due route once (metadata only, never inference); judge from evidence."""
    reads: dict[Path, dict[str, frozenset[str]] | None] = {}
    hidden: dict[str, tuple[str, ...]] = {}
    failed: list[str] = []
    default_unserved: list[str] = []
    for agent in config.agents:
        if agent.runtime not in ROUTE_RULES or agent.managed_externally:
            continue
        path = agent.catalog_route_environment
        try:
            # A removed or replaced route setting must not keep filtering the menu.
            current = cache.load(agent.agent_id)
            if (
                current is not None
                and current.route is not None
                and (path is None or current.route.route_file != str(path))
            ):
                cache.clear_route(agent.agent_id)
        except OSError:
            pass  # Monitoring continues; the next cycle retries.
        if path is None:
            continue
        if cache.route_due(agent.agent_id, max_age=max_age, now=now):
            if path not in reads:
                try:
                    reads[path] = read_served_models(path)
                except (ProviderCatalogError, OSError, ValueError):
                    reads[path] = None
            served = reads[path]
            try:
                if served is None:
                    raise ProviderCatalogError("route model list is unavailable")
                record_route(cache, agent, served, now=now)
            except (ProviderCatalogError, OSError, ValueError):
                # Route unknown: the last good result and its age stay in place,
                # and the next read waits for the same interval.
                failed.append(agent.agent_id)
                try:
                    cache.mark_route_failure(agent.agent_id, observed_at=now)
                except OSError:
                    pass
        # Judged from the last good evidence every cycle, so results do not flap.
        snapshot = cache.load(agent.agent_id)
        route = snapshot.route if snapshot is not None else None
        if snapshot is None or route is None:
            continue
        if snapshot.hidden:
            hidden[agent.agent_id] = snapshot.hidden
        if agent.default_model != PROVIDER_SELECTED and not default_request_served(
            route.rule, agent.default_model, agent.default_effort, route.served
        ):
            default_unserved.append(agent.agent_id)
    return hidden, tuple(failed), tuple(default_unserved)


def refresh_provider_catalogs(
    config: HubConfig,
    *,
    now: datetime | None = None,
    max_age: timedelta | None = None,
    last_activity_at: datetime | None = None,
    run: Run = subprocess.run,
) -> CatalogRefreshResult:
    """Refresh stale catalogs from deterministic provider CLIs.

    This belongs to the monitor plane, never to Telegram command handling. A
    failed refresh preserves the last known-good snapshot. Without an explicit
    age, the interval follows Hub activity (`refresh_interval`).
    """
    observed_at = now or datetime.now(timezone.utc)
    if observed_at.tzinfo is None:
        observed_at = observed_at.replace(tzinfo=timezone.utc)
    if max_age is None:
        max_age = refresh_interval(last_activity_at, observed_at)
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
                    and (before.source_version == ROUTE_SOURCE or before.last_failure_at)
                    and not cache.due(agent.agent_id, max_age=max_age, now=observed_at)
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
                and (before.source_version == native_source or before.last_failure_at)
                and not cache.due(agent.agent_id, max_age=max_age, now=observed_at)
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
                _mark_failure(cache, agent.agent_id, observed_at)
                failed.append(agent.agent_id)
                continue
            refreshed.append(agent.agent_id)
            new_ids = tuple(
                item.model_id for item in discovered if item.model_id not in previous_ids
            )
            if new_ids:
                added[agent.agent_id] = new_ids
            continue
        before = cache.load(agent.agent_id, include_hidden=True)
        legacy = before is not None and before.source_version == LEGACY_FALLBACK
        if not legacy and not cache.due(agent.agent_id, max_age=max_age, now=observed_at):
            continue
        previous_ids = {item.model_id for item in before.models} if before else set()
        route_reads: list[dict[str, frozenset[str]]] = []
        if agent.runtime == "opencode":
            executable = agent.executable or "opencode"
            discover: Callable[[], tuple[ProviderModel, ...]] = partial(
                opencode_models, executable, run=run
            )
        elif agent.catalog_route_environment is not None:
            executable = agent.executable or "agy"
            discover = partial(
                _antigravity_route_discovery,
                agent.catalog_route_environment,
                executable,
                run,
                route_reads,
            )
        else:
            executable = agent.executable or "agy"
            discover = partial(antigravity_models, executable, run=run)
        try:
            models = discover()
            with catalog_write_lock(cache):
                cache.store(
                    agent.agent_id,
                    models,
                    source_version=provider_source_version(executable, run=run),
                    observed_at=observed_at,
                )
                if route_reads:
                    # One read shapes both the menu and the route evidence (ADR 0122).
                    record_route(cache, agent, route_reads[-1], now=observed_at)
        except (
            OSError,
            subprocess.SubprocessError,
            ProviderCatalogError,
            RuntimeError,
            ValueError,
        ):
            if legacy:
                _replace_legacy_fallback(cache, agent, observed_at)
            _mark_failure(cache, agent.agent_id, observed_at)
            failed.append(agent.agent_id)
            continue
        refreshed.append(agent.agent_id)
        # From the discovery itself: a model the route hides is still reported.
        new_ids = tuple(item.model_id for item in models if item.model_id not in previous_ids)
        if before is not None and new_ids:
            added[agent.agent_id] = new_ids

    hidden, route_failed, default_unserved = check_routes(
        config, cache, now=observed_at, max_age=max_age
    )
    # Report only additions the menu actually shows after this cycle's route check.
    for agent_id, new_ids in tuple(added.items()):
        visible = [model_id for model_id in new_ids if model_id not in hidden.get(agent_id, ())]
        if visible:
            added[agent_id] = tuple(visible)
        else:
            del added[agent_id]
    return CatalogRefreshResult(
        tuple(refreshed), tuple(failed), added, hidden, route_failed, default_unserved
    )
