from __future__ import annotations

import fcntl
import hashlib
import json
import os
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, TypeGuard

from .antigravity_model import serves as antigravity_serves
from .antigravity_model import split_selector, wire_model
from .provider_catalog import DEFAULT_CATALOG_TTL, ProviderModel

# How a menu model becomes the name its route must serve (ADR 0120).
WIRE_RULES = frozenset({"exact", "antigravity"})
MAX_SERVED_MODELS = 1024
# The default that means "let the provider choose"; it never names a route model.
PROVIDER_SELECTED = "provider-selected"

_held = threading.local()


@contextmanager
def catalog_write_lock(cache: ProviderCatalogCache) -> Iterator[None]:
    """Serialize every read-modify-write of the shared catalog file.

    The file holds all providers, so any writer that skips the lock can undo
    another's update. The lock is reentrant within one thread, so a caller may
    hold it around several cache operations.
    """
    held: dict[Path, int] = getattr(_held, "paths", None) or {}
    _held.paths = held
    if cache.path in held:
        held[cache.path] += 1
        try:
            yield
        finally:
            held[cache.path] -= 1
        return
    cache.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor = os.open(
        cache.path.with_name(cache.path.name + ".lock"),
        os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC,
        0o600,
    )
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        held[cache.path] = 1
        try:
            yield
        finally:
            del held[cache.path]
    finally:
        os.close(descriptor)


def wire_name(rule: str, model_id: str) -> str:
    """The name a provider sends to its route for this menu model."""
    return wire_model(model_id) if rule == "antigravity" else model_id


def _rule_serves(rule: str, model_id: str, served: frozenset[str]) -> bool:
    if rule == "antigravity":
        # An exact ID, AGY's built-in wire name, or any level variant of it.
        return antigravity_serves(model_id, served)
    return wire_name(rule, model_id) in served


@dataclass(frozen=True, slots=True)
class CachedProviderModel:
    model_id: str
    label: str
    efforts: tuple[str, ...]
    callback_key: str
    first_seen_at: datetime | None = None
    # When the route started serving a model it had hidden (ADR 0120): the
    # selector then highlights it as new, like a newly discovered model.
    visible_since: datetime | None = None

    def is_recently_added(
        self,
        *,
        now: datetime | None = None,
        max_age: timedelta = timedelta(days=7),
    ) -> bool:
        moments = [moment for moment in (self.first_seen_at, self.visible_since) if moment]
        if not moments:
            return False
        evaluated = now or datetime.now(timezone.utc)
        if evaluated.tzinfo is None:
            evaluated = evaluated.replace(tzinfo=timezone.utc)
        return evaluated - max(moments) <= max_age

    @property
    def is_new(self) -> bool:
        return self.is_recently_added()


@dataclass(frozen=True, slots=True)
class RouteCheck:
    """The last successful read of the names a provider's route serves."""

    checked_at: datetime
    rule: str
    served: frozenset[str]
    # The configured default and its effort: always selectable in the menu.
    keep: str
    keep_effort: str
    # The route file this evidence came from; other files ignore it.
    route_file: str

    def wire_name(self, model_id: str) -> str:
        return wire_name(self.rule, model_id)

    def serves(self, model_id: str) -> bool:
        return _rule_serves(self.rule, model_id, self.served)


@dataclass(frozen=True, slots=True)
class CatalogSnapshot:
    agent_id: str
    models: tuple[CachedProviderModel, ...]
    updated_at: datetime
    source_version: str | None
    last_failure_at: datetime | None
    # Discovered models the route does not serve; they are left out of `models`.
    hidden: tuple[str, ...] = ()
    route: RouteCheck | None = None


def _timestamp(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        result = datetime.fromisoformat(value)
    except ValueError:
        return None
    return result if result.tzinfo is not None else result.replace(tzinfo=timezone.utc)


def _text(value: object) -> TypeGuard[str]:
    """A nonempty string that can be hashed and written back as UTF-8."""
    if not isinstance(value, str) or not value:
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _route(raw: object) -> RouteCheck | None:
    if not isinstance(raw, dict):
        return None
    checked_at = _timestamp(raw.get("checked_at"))
    rule, served = raw.get("rule"), raw.get("served")
    keep, keep_effort, route_file = raw.get("keep"), raw.get("keep_effort"), raw.get("route_file")
    if (
        checked_at is None
        or not isinstance(rule, str)
        or rule not in WIRE_RULES
        or not all(_text(item) for item in (keep, keep_effort, route_file))
        or not isinstance(served, list)
        or len(served) > MAX_SERVED_MODELS
        or not all(isinstance(item, str) for item in served)
    ):
        return None
    assert isinstance(keep, str) and isinstance(keep_effort, str) and isinstance(route_file, str)
    return RouteCheck(checked_at, rule, frozenset(served), keep, keep_effort, route_file)


def _offers(route: RouteCheck, models: list[CachedProviderModel]) -> bool:
    """Whether a visible row already offers the configured default and its level."""
    base, level = split_selector(route.keep) if route.rule == "antigravity" else (route.keep, None)
    return any(
        model.model_id == route.keep
        or (model.model_id == base and level is not None and level in model.efforts)
        for model in models
    )


def _key(agent_id: str, model_id: str) -> str:
    return hashlib.sha256(f"{agent_id}\0{model_id}".encode()).hexdigest()[:12]


class ProviderCatalogCache:
    def __init__(self, path: Path) -> None:
        self.path = path.expanduser().resolve()

    def _read(self) -> dict[str, Any]:
        try:
            if self.path.stat().st_mode & 0o077:
                return {"schema_version": 1, "providers": {}}
            value = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {"schema_version": 1, "providers": {}}
        if not isinstance(value, dict) or value.get("schema_version") != 1:
            return {"schema_version": 1, "providers": {}}
        if not isinstance(value.get("providers"), dict):
            return {"schema_version": 1, "providers": {}}
        return value

    def _write(self, value: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(self.path.parent, 0o700)
        temporary = self.path.with_name(f".{self.path.name}.{os.getpid()}.tmp")
        try:
            temporary.write_text(
                json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            os.chmod(temporary, 0o600)
            os.replace(temporary, self.path)
        finally:
            temporary.unlink(missing_ok=True)

    def load(self, agent_id: str, *, include_hidden: bool = False) -> CatalogSnapshot | None:
        """The menu: discovered models that the last route check did not exclude.

        With a route check, the configured default is always offered, even when
        discovery did not list it (ADR 0120). `include_hidden` returns the raw
        discovery instead.
        """
        raw = self._read().get("providers", {}).get(agent_id)
        if not isinstance(raw, dict):
            return None
        updated_at = _timestamp(raw.get("updated_at"))
        rows = raw.get("models")
        if updated_at is None or not isinstance(rows, list):
            return None
        models: list[CachedProviderModel] = []
        keys: set[str] = set()
        for row in rows:
            if not isinstance(row, dict):
                return None
            model_id = row.get("model_id")
            label = row.get("label")
            efforts = row.get("efforts")
            callback_key = row.get("callback_key")
            first_seen_at = _timestamp(row.get("first_seen_at"))
            visible_since = _timestamp(row.get("visible_since"))
            if (
                not _text(model_id)
                or not isinstance(label, str)
                or not isinstance(efforts, list)
                or not efforts
                or not all(isinstance(item, str) for item in efforts)
                or not isinstance(callback_key, str)
                or callback_key != _key(agent_id, model_id)
                or callback_key in keys
            ):
                return None
            keys.add(callback_key)
            models.append(
                CachedProviderModel(
                    model_id,
                    label,
                    tuple(efforts),
                    callback_key,
                    first_seen_at=first_seen_at,
                    visible_since=visible_since,
                )
            )
        source_version = raw.get("source_version")
        route = _route(raw.get("route"))
        hidden: tuple[str, ...] = ()
        if route is not None:
            hidden = tuple(
                model.model_id
                for model in models
                if model.model_id != route.keep and not route.serves(model.model_id)
            )
            if not include_hidden:
                models = [model for model in models if model.model_id not in hidden]
                if route.keep != PROVIDER_SELECTED and not _offers(route, models):
                    models.append(
                        CachedProviderModel(
                            route.keep,
                            route.keep,
                            (route.keep_effort,),
                            _key(agent_id, route.keep),
                        )
                    )
        return CatalogSnapshot(
            agent_id,
            tuple(models),
            updated_at,
            source_version if isinstance(source_version, str) else None,
            _timestamp(raw.get("last_failure_at")),
            hidden=hidden,
            route=route,
        )

    def store(
        self,
        agent_id: str,
        models: tuple[ProviderModel, ...],
        *,
        source_version: str | None,
        observed_at: datetime | None = None,
    ) -> CatalogSnapshot:
        now = observed_at or datetime.now(timezone.utc)
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)

        with catalog_write_lock(self):
            return self._store(agent_id, models, source_version=source_version, now=now)

    def _store(
        self,
        agent_id: str,
        models: tuple[ProviderModel, ...],
        *,
        source_version: str | None,
        now: datetime,
    ) -> CatalogSnapshot:
        existing = self.load(agent_id, include_hidden=True)
        existing_first_seen: dict[str, datetime | None] = {}
        visible_since: dict[str, datetime] = {}
        if existing is not None:
            for item in existing.models:
                existing_first_seen[item.model_id] = item.first_seen_at
                if item.visible_since is not None:
                    visible_since[item.model_id] = item.visible_since

        keys: set[str] = set()
        rows: list[dict[str, object]] = []
        for model in models:
            callback_key = _key(agent_id, model.model_id)
            if callback_key in keys:
                raise ValueError("provider catalog callback-key collision")
            keys.add(callback_key)

            if existing is not None:
                if model.model_id in existing_first_seen:
                    model_first_seen = existing_first_seen[model.model_id]
                else:
                    model_first_seen = now
            else:
                model_first_seen = None

            rows.append(
                {
                    "model_id": model.model_id,
                    "label": model.label,
                    "efforts": list(model.efforts),
                    "callback_key": callback_key,
                    "first_seen_at": (
                        model_first_seen.isoformat() if model_first_seen is not None else None
                    ),
                }
            )
            if model.model_id in visible_since:
                rows[-1]["visible_since"] = visible_since[model.model_id].isoformat()
        value = self._read()
        providers = value["providers"]
        assert isinstance(providers, dict)
        previous = providers.get(agent_id)
        entry: dict[str, object] = {
            "updated_at": now.isoformat(),
            "source_version": source_version,
            "last_failure_at": None,
            "models": rows,
        }
        # Discovery and the route check are independent observations: a new
        # model list keeps the last good route result until the next check.
        if isinstance(previous, dict) and _route(previous.get("route")) is not None:
            entry["route"] = previous["route"]
        providers[agent_id] = entry
        self._write(value)
        result = self.load(agent_id)
        if result is None:
            raise RuntimeError("provider catalog cache verification failed")
        return result

    def set_route(
        self,
        agent_id: str,
        *,
        served: frozenset[str],
        rule: str,
        keep: str,
        keep_effort: str,
        route_file: str,
        checked_at: datetime,
    ) -> CatalogSnapshot | None:
        """Record a successful route read for an agent that has a discovered catalog."""
        if rule not in WIRE_RULES or len(served) > MAX_SERVED_MODELS:
            raise ValueError("invalid route check")
        if checked_at.tzinfo is None:
            checked_at = checked_at.replace(tzinfo=timezone.utc)
        with catalog_write_lock(self):
            value = self._read()
            raw = value["providers"].get(agent_id)
            if not isinstance(raw, dict):
                return None
            before = _route(raw.get("route"))
            if before is not None and isinstance(raw.get("models"), list):
                # A model the route starts serving is new to the selector.
                for row in raw["models"]:
                    model_id = row.get("model_id") if isinstance(row, dict) else None
                    if (
                        _text(model_id)
                        and model_id != keep
                        and not before.serves(model_id)
                        and _rule_serves(rule, model_id, served)
                    ):
                        row["visible_since"] = checked_at.isoformat()
            raw.pop("route_failed_at", None)
            raw["route"] = {
                "checked_at": checked_at.isoformat(),
                "rule": rule,
                "served": sorted(served),
                "keep": keep,
                "keep_effort": keep_effort,
                "route_file": route_file,
            }
            self._write(value)
            return self.load(agent_id)

    def clear_route(self, agent_id: str) -> bool:
        """Forget route evidence once the agent no longer configures a route."""
        with catalog_write_lock(self):
            value = self._read()
            raw = value["providers"].get(agent_id)
            if not isinstance(raw, dict) or not {"route", "route_failed_at"} & set(raw):
                return False
            raw.pop("route", None)
            raw.pop("route_failed_at", None)
            self._write(value)
            return True

    def request_refresh(self, agent_id: str) -> None:
        """Ask the monitor for discovery while retaining the displayed choices."""
        with catalog_write_lock(self):
            value = self._read()
            raw = value["providers"].get(agent_id)
            if isinstance(raw, dict):
                raw["refresh_requested"] = True
                self._write(value)

    def mark_failure(self, agent_id: str, *, observed_at: datetime | None = None) -> None:
        now = observed_at or datetime.now(timezone.utc)
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        with catalog_write_lock(self):
            value = self._read()
            providers = value["providers"]
            assert isinstance(providers, dict)
            raw = providers.get(agent_id)
            if not isinstance(raw, dict):
                return
            raw["last_failure_at"] = now.isoformat()
            self._write(value)

    def is_stale(
        self,
        agent_id: str,
        *,
        max_age: timedelta = DEFAULT_CATALOG_TTL,
        now: datetime | None = None,
    ) -> bool:
        raw = self._read()["providers"].get(agent_id)
        if isinstance(raw, dict) and raw.get("refresh_requested") is True:
            return True
        snapshot = self.load(agent_id)
        if snapshot is None:
            return True
        evaluated = now or datetime.now(timezone.utc)
        if evaluated.tzinfo is None:
            evaluated = evaluated.replace(tzinfo=timezone.utc)
        return evaluated - snapshot.updated_at > max_age

    def due(self, agent_id: str, *, max_age: timedelta, now: datetime) -> bool:
        """Whether discovery should run: requested, missing or old, and not just failed."""
        raw = self._read()["providers"].get(agent_id)
        if isinstance(raw, dict) and raw.get("refresh_requested") is True:
            return True
        snapshot = self.load(agent_id)
        if snapshot is None:
            return True
        failed_at = snapshot.last_failure_at
        if failed_at is not None and timedelta(0) <= now - failed_at < max_age:
            return False
        return now - snapshot.updated_at > max_age

    def route_due(self, agent_id: str, *, max_age: timedelta, now: datetime) -> bool:
        """Whether to read the route: a discovered menu exists and the evidence is old."""
        raw = self._read()["providers"].get(agent_id)
        snapshot = self.load(agent_id)
        if not isinstance(raw, dict) or snapshot is None:
            return False  # Nothing to filter yet; discovery comes first.
        failed_at = _timestamp(raw.get("route_failed_at"))
        if failed_at is not None and timedelta(0) <= now - failed_at < max_age:
            return False
        route = snapshot.route
        return route is None or not timedelta(0) <= now - route.checked_at < max_age

    def mark_route_failure(self, agent_id: str, *, observed_at: datetime) -> None:
        with catalog_write_lock(self):
            value = self._read()
            raw = value["providers"].get(agent_id)
            if isinstance(raw, dict):
                raw["route_failed_at"] = observed_at.isoformat()
                self._write(value)

    def stale_agents(
        self,
        *,
        now: datetime | None = None,
        max_age: timedelta = timedelta(hours=24),
    ) -> tuple[str, ...]:
        evaluated = now or datetime.now(timezone.utc)
        if evaluated.tzinfo is None:
            evaluated = evaluated.replace(tzinfo=timezone.utc)
        stale: list[str] = []
        providers = self._read().get("providers", {})
        if not isinstance(providers, dict):
            return ()
        for agent_id in providers:
            snapshot = self.load(str(agent_id))
            if (
                snapshot is not None
                and snapshot.last_failure_at is not None
                and evaluated - snapshot.updated_at > max_age
            ):
                stale.append(snapshot.agent_id)
        return tuple(sorted(stale))
