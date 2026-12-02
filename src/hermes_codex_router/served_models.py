"""Model menus follow what each provider's route serves (ADR 0120).

The monitor reads the loopback proxy's model list (metadata, never inference)
and records, per provider, the names that route serves. The cached menu then
leaves out discovered models whose wire name the route does not serve, and an
Antigravity launch with such a model is refused before start. A failed or
implausible read changes nothing: the last good result stays, with its age.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Protocol

from .claude_catalog import catalog_write_lock, fetch_route_model_rows
from .provider_catalog import ProviderCatalogError
from .provider_catalog_cache import CatalogSnapshot, ProviderCatalogCache

# Runtime -> (catalog owner of its models on the route, wire-name rule).
ROUTE_RULES: Mapping[str, tuple[str, str]] = {
    "codex": ("openai", "exact"),
    "antigravity": ("antigravity", "antigravity"),
}
# A launch refusal needs a recent observation; older evidence only shapes the menu.
PREFLIGHT_MAX_AGE = timedelta(hours=1)


class RouteAgent(Protocol):
    @property
    def agent_id(self) -> str: ...
    @property
    def runtime(self) -> str: ...
    @property
    def default_model(self) -> str: ...


@dataclass(frozen=True, slots=True)
class RouteOutcome:
    snapshot: CatalogSnapshot | None
    default_served: bool


def served_by_owner(rows: Sequence[object]) -> dict[str, frozenset[str]]:
    """Group a proxy model list by owner; any malformed row rejects the read."""
    grouped: dict[str, set[str]] = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ProviderCatalogError("route model list row is malformed")
        model_id, owner = row.get("id"), row.get("owned_by")
        if not isinstance(model_id, str) or not isinstance(owner, str) or not model_id:
            raise ProviderCatalogError("route model list row is malformed")
        grouped.setdefault(owner, set()).add(model_id)
    return {owner: frozenset(ids) for owner, ids in grouped.items()}


def read_served_models(route_environment: Path) -> dict[str, frozenset[str]]:
    return served_by_owner(fetch_route_model_rows(route_environment, anthropic=False))


def record_route(
    cache: ProviderCatalogCache,
    agent: RouteAgent,
    served: Mapping[str, frozenset[str]],
    *,
    now: datetime,
) -> RouteOutcome:
    """Store one successful route read for this agent's discovered menu."""
    owner, rule = ROUTE_RULES[agent.runtime]
    names = served.get(owner)
    if not names:
        # An owner with no models at all is more likely a renamed scheme or a
        # partial proxy start than a route that serves nothing: route unknown.
        raise ProviderCatalogError(f"route lists no {owner} models")
    with catalog_write_lock(cache):
        snapshot = cache.set_route(
            agent.agent_id,
            served=names,
            rule=rule,
            keep=agent.default_model,
            checked_at=now,
        )
    route = snapshot.route if snapshot is not None else None
    default_served = (
        agent.default_model == "provider-selected"
        or route is None
        or route.wire_name(agent.default_model) in route.served
    )
    return RouteOutcome(snapshot, default_served)


def model_unserved(
    cache: ProviderCatalogCache,
    agent_id: str,
    model: str,
    *,
    now: datetime | None = None,
) -> bool:
    """True only when a recent successful route read shows the model is not served."""
    snapshot = cache.load(agent_id)
    route = snapshot.route if snapshot is not None else None
    if route is None:
        return False
    evaluated = now or datetime.now(timezone.utc)
    if evaluated - route.checked_at > PREFLIGHT_MAX_AGE:
        return False
    return route.wire_name(model) not in route.served and model != route.keep


class LaunchAgent(RouteAgent, Protocol):
    @property
    def catalog_route_environment(self) -> Path | None: ...


def launch_check(state_path: Path, agent: LaunchAgent) -> Callable[[str], bool] | None:
    """The adapter's pre-start check for a route-checked Antigravity agent."""
    if agent.runtime != "antigravity" or agent.catalog_route_environment is None:
        return None
    cache = ProviderCatalogCache(state_path.with_name("provider-model-catalogs.json"))
    return lambda model: model_unserved(cache, agent.agent_id, model)
