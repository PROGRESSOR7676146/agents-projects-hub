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

from .antigravity_model import (
    CLI_EFFORTS,
    DEFAULT_EFFORT,
    group_route_ids,
    request_served,
    split_selector,
)
from .antigravity_model import serves as antigravity_serves
from .claude_catalog import fetch_route_model_rows
from .provider_catalog import (
    ProviderCatalogError,
    ProviderModel,
    distinct_labels,
    pretty_model_name,
)
from .provider_catalog_cache import (
    PROVIDER_SELECTED,
    CatalogSnapshot,
    ProviderCatalogCache,
    wire_name,
)

# Runtime -> (catalog owner of its models on the route, wire-name rule).
ROUTE_RULES: Mapping[str, tuple[str, str]] = {
    "codex": ("openai", "exact"),
    "antigravity": ("antigravity", "antigravity"),
}
# A launch refusal needs a recent observation (an active Hub rereads hourly);
# older evidence only shapes the menu.
PREFLIGHT_MAX_AGE = timedelta(hours=2)


class RouteAgent(Protocol):
    @property
    def agent_id(self) -> str: ...
    @property
    def runtime(self) -> str: ...
    @property
    def default_model(self) -> str: ...
    @property
    def default_effort(self) -> str: ...
    @property
    def catalog_route_environment(self) -> Path | None: ...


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
        if (
            not isinstance(model_id, str)
            or not isinstance(owner, str)
            or not model_id.strip()
            or not owner.strip()
        ):
            raise ProviderCatalogError("route model list row is malformed")
        grouped.setdefault(owner, set()).add(model_id)
    return {owner: frozenset(ids) for owner, ids in grouped.items()}


def read_served_models(route_environment: Path) -> dict[str, frozenset[str]]:
    try:
        rows = fetch_route_model_rows(route_environment, anthropic=False)
    except RecursionError as error:  # deeply nested JSON within the size bound
        raise ProviderCatalogError("route model list is malformed") from error
    return served_by_owner(rows)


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
    assert agent.catalog_route_environment is not None
    snapshot = cache.set_route(
        agent.agent_id,
        served=names,
        rule=rule,
        keep=agent.default_model,
        keep_effort=agent.default_effort,
        route_file=str(agent.catalog_route_environment),
        checked_at=now,
    )
    # Judged from the read itself, so it holds before the first discovery too.
    default_served = agent.default_model == PROVIDER_SELECTED or default_request_served(
        rule, agent.default_model, agent.default_effort, names
    )
    return RouteOutcome(snapshot, default_served)


def default_request_served(
    rule: str, default_model: str, default_effort: str, served: frozenset[str]
) -> bool:
    """Whether the configured default's actual request names a served model."""
    if rule != "antigravity":
        return wire_name(rule, default_model) in served
    base, level = split_selector(default_model)
    return request_served(base, level or default_effort, served)


def model_unserved(
    cache: ProviderCatalogCache,
    agent_id: str,
    model: str,
    effort: str | None = None,
    *,
    route_file: str,
    now: datetime | None = None,
) -> bool:
    """True only when a recent read of this route shows the request is not served.

    The request is the model at its level (ADR 0122), not the family: a family
    with other levels on the route still refuses a level it does not serve. The
    configured default is refused too: the menu keeps it selectable, but a turn
    with it would only fail later with an unknown outcome.
    """
    snapshot = cache.load(agent_id)
    route = snapshot.route if snapshot is not None else None
    if route is None or route.route_file != route_file or model == PROVIDER_SELECTED:
        return False
    age = (now or datetime.now(timezone.utc)) - route.checked_at
    if not timedelta(0) <= age < PREFLIGHT_MAX_AGE:
        return False
    if route.rule != "antigravity":
        return not route.serves(model)
    return not request_served(model, effort, route.served)


def launch_check(state_path: Path, agent: RouteAgent) -> Callable[[str, str | None], bool] | None:
    """The adapter's pre-start check for a route-checked Antigravity agent."""
    if agent.runtime != "antigravity" or agent.catalog_route_environment is None:
        return None
    cache = ProviderCatalogCache(state_path.with_name("provider-model-catalogs.json"))
    route_file = str(agent.catalog_route_environment)
    return lambda model, effort=None: model_unserved(
        cache, agent.agent_id, model, effort, route_file=route_file
    )


@dataclass(frozen=True, slots=True)
class LaunchRoute:
    """One read of an Antigravity route's evidence, used for a whole launch."""

    served: frozenset[str]
    # Recent enough to refuse a launch; older evidence still resolves exact IDs.
    fresh: bool


def launch_route(
    cache: ProviderCatalogCache,
    agent_id: str,
    *,
    route_file: str,
    now: datetime | None = None,
) -> LaunchRoute | None:
    """The last good read of this route, of any age, with its launch freshness.

    Exact launch IDs rarely move; a launch with a vanished one fails at the
    route like any refused model, while the menu follows the next read.
    """
    snapshot = cache.load(agent_id)
    route = snapshot.route if snapshot is not None else None
    if route is None or route.route_file != route_file or route.rule != "antigravity":
        return None
    age = (now or datetime.now(timezone.utc)) - route.checked_at
    return LaunchRoute(route.served, timedelta(0) <= age < PREFLIGHT_MAX_AGE)


def route_ids(state_path: Path, agent: RouteAgent) -> Callable[[], LaunchRoute | None] | None:
    """The adapter's route evidence for a route-checked Antigravity agent (ADR 0122).

    The adapter reads it once per launch, so its refusal and its arguments are
    judged from the same snapshot.
    """
    if agent.runtime != "antigravity" or agent.catalog_route_environment is None:
        return None
    cache = ProviderCatalogCache(state_path.with_name("provider-model-catalogs.json"))
    route_file = str(agent.catalog_route_environment)
    return lambda: launch_route(cache, agent.agent_id, route_file=route_file)


def antigravity_route_models(
    served: frozenset[str], table: Sequence[ProviderModel] = ()
) -> tuple[ProviderModel, ...]:
    """The Antigravity menu from the exact IDs the account's route serves (ADR 0122).

    AGY's own table orders the menu and, for a model the route serves without
    any level variant, offers the levels AGY itself sends for it. Every other
    model the route serves appears too, so a new family needs no change. Table
    models the route does not serve stay in the discovery, so the route check
    hides and reports them instead of losing them silently.
    """
    groups = group_route_ids(served)
    if not groups:
        raise ProviderCatalogError("route lists no usable antigravity models")
    known = {model.model_id: index for index, model in enumerate(table)}
    levels = {model.model_id: model.efforts for model in table}
    for model in table:
        if model.model_id not in groups and not antigravity_serves(model.model_id, served):
            groups[model.model_id] = model.efforts
    models = []
    for base in sorted(groups, key=lambda name: (known.get(name, len(known)), name)):
        efforts = groups[base]
        if efforts == (DEFAULT_EFFORT,):
            # Only levels AGY can send beside a bare ID; others would change meaning.
            efforts = (DEFAULT_EFFORT,) + tuple(
                level for level in levels.get(base, ()) if level in CLI_EFFORTS
            )
        models.append(ProviderModel(base, pretty_model_name(base), efforts))
    return distinct_labels(tuple(models))
