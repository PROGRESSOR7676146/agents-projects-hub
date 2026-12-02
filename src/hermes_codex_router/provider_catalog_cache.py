from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .antigravity_model import wire_model
from .provider_catalog import ProviderModel

# How a menu model becomes the name its route must serve (ADR 0120).
WIRE_RULES = frozenset({"exact", "antigravity"})
MAX_SERVED_MODELS = 1024


@dataclass(frozen=True, slots=True)
class CachedProviderModel:
    model_id: str
    label: str
    efforts: tuple[str, ...]
    callback_key: str
    first_seen_at: datetime | None = None

    def is_recently_added(
        self,
        *,
        now: datetime | None = None,
        max_age: timedelta = timedelta(days=7),
    ) -> bool:
        if self.first_seen_at is None:
            return False
        evaluated = now or datetime.now(timezone.utc)
        if evaluated.tzinfo is None:
            evaluated = evaluated.replace(tzinfo=timezone.utc)
        return evaluated - self.first_seen_at <= max_age

    @property
    def is_new(self) -> bool:
        return self.is_recently_added()


@dataclass(frozen=True, slots=True)
class RouteCheck:
    """The last successful read of the names a provider's route serves."""

    checked_at: datetime
    rule: str
    served: frozenset[str]
    keep: str

    def wire_name(self, model_id: str) -> str:
        return wire_model(model_id) if self.rule == "antigravity" else model_id

    def serves(self, model_id: str) -> bool:
        """The configured default stays selectable; Hub never rewrites it."""
        return model_id == self.keep or self.wire_name(model_id) in self.served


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


def _timestamp(value: str | None) -> datetime | None:
    if value is None:
        return None
    try:
        result = datetime.fromisoformat(value)
    except ValueError:
        return None
    return result if result.tzinfo is not None else result.replace(tzinfo=timezone.utc)


def _route(raw: object) -> RouteCheck | None:
    if not isinstance(raw, dict):
        return None
    checked_at = _timestamp(raw.get("checked_at"))
    rule, served, keep = raw.get("rule"), raw.get("served"), raw.get("keep")
    if (
        checked_at is None
        or rule not in WIRE_RULES
        or not isinstance(keep, str)
        or not isinstance(served, list)
        or len(served) > MAX_SERVED_MODELS
        or not all(isinstance(item, str) for item in served)
    ):
        return None
    return RouteCheck(checked_at, rule, frozenset(served), keep)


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

    def load(self, agent_id: str) -> CatalogSnapshot | None:
        """The menu: discovered models that the last route check did not exclude."""
        return self._load(agent_id, filtered=True)

    def _load(self, agent_id: str, *, filtered: bool) -> CatalogSnapshot | None:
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
            if (
                not isinstance(model_id, str)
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
                )
            )
        source_version = raw.get("source_version")
        route = _route(raw.get("route"))
        hidden = (
            tuple(model.model_id for model in models if not route.serves(model.model_id))
            if route is not None
            else ()
        )
        return CatalogSnapshot(
            agent_id,
            tuple(model for model in models if not filtered or model.model_id not in hidden),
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

        existing = self._load(agent_id, filtered=False)
        existing_first_seen: dict[str, datetime | None] = {}
        if existing is not None:
            for item in existing.models:
                existing_first_seen[item.model_id] = item.first_seen_at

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
        checked_at: datetime,
    ) -> CatalogSnapshot | None:
        """Record a successful route read; the caller holds the catalog write lock."""
        if rule not in WIRE_RULES or len(served) > MAX_SERVED_MODELS:
            raise ValueError("invalid route check")
        if checked_at.tzinfo is None:
            checked_at = checked_at.replace(tzinfo=timezone.utc)
        value = self._read()
        raw = value["providers"].get(agent_id)
        if not isinstance(raw, dict):
            return None
        raw["route"] = {
            "checked_at": checked_at.isoformat(),
            "rule": rule,
            "served": sorted(served),
            "keep": keep,
        }
        self._write(value)
        return self.load(agent_id)

    def request_refresh(self, agent_id: str) -> None:
        """Ask the monitor for discovery while retaining the displayed choices."""
        value = self._read()
        raw = value["providers"].get(agent_id)
        if isinstance(raw, dict):
            raw["refresh_requested"] = True
            self._write(value)

    def mark_failure(self, agent_id: str, *, observed_at: datetime | None = None) -> None:
        value = self._read()
        providers = value["providers"]
        assert isinstance(providers, dict)
        raw = providers.get(agent_id)
        if not isinstance(raw, dict):
            return
        now = observed_at or datetime.now(timezone.utc)
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        raw["last_failure_at"] = now.isoformat()
        self._write(value)

    def is_stale(
        self,
        agent_id: str,
        *,
        max_age: timedelta = timedelta(hours=12),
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
