from __future__ import annotations

import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from hermes_codex_router.catalog_refresh import refresh_provider_catalogs
from hermes_codex_router.external_runtime import ExternalCliAdapter, ProviderUnavailableError
from hermes_codex_router.hub_config import AgentDefinition, HubConfig
from hermes_codex_router.provider_catalog import ProviderCatalogError, ProviderModel
from hermes_codex_router.provider_catalog_cache import ProviderCatalogCache
from hermes_codex_router.served_models import (
    launch_check,
    model_unserved,
    record_route,
    served_by_owner,
)

NOW = datetime(2026, 12, 2, 12, tzinfo=timezone.utc)
AGY_SERVED = {
    "antigravity": frozenset(
        {"gemini-3.8-flash", "gemini-3.8-flash-tiered", "gemini-4-neon-high", "gemini-4-neon-low"}
    ),
    "openai": frozenset({"gpt-6-sol"}),
}


def _model(model_id: str, *efforts: str) -> ProviderModel:
    return ProviderModel(model_id, model_id, efforts or ("default",))


def _agent(agent_id: str, runtime: str, default: str, route: Path | None) -> AgentDefinition:
    return AgentDefinition(
        agent_id,
        agent_id.title(),
        f"{agent_id}_bot",
        runtime,
        None,
        False,
        False,
        default,
        "high",
        catalog_route_environment=route,
    )


class RouteCacheTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.cache = ProviderCatalogCache(Path(self.directory.name) / "catalogs.json")
        self.agy = _agent("antigravity", "antigravity", "provider-selected", None)

    def tearDown(self) -> None:
        self.directory.cleanup()

    def _store_agy(self, *models: ProviderModel, at: datetime = NOW) -> None:
        self.cache.store("antigravity", models, source_version="1.0", observed_at=at)

    def test_menu_keeps_only_models_whose_wire_name_is_served(self) -> None:
        self._store_agy(
            _model("gemini-3.8-flash", "high", "low"),
            _model("gemini-4-neon", "high", "xhigh", "low"),
            _model("gemini-3.1-pro", "high", "low"),
            _model("provider-selected"),
        )
        outcome = record_route(self.cache, self.agy, AGY_SERVED, now=NOW)
        snapshot = self.cache.load("antigravity")
        assert snapshot is not None
        # Neon is listed only with level suffixes, but AGY sends the bare name.
        self.assertEqual(snapshot.hidden, ("gemini-4-neon", "gemini-3.1-pro"))
        self.assertEqual(
            [model.model_id for model in snapshot.models],
            ["gemini-3.8-flash", "provider-selected"],
        )
        self.assertTrue(outcome.default_served)

    def test_new_discovery_keeps_route_result_and_first_seen(self) -> None:
        self._store_agy(_model("gemini-3.8-flash"), at=NOW - timedelta(days=30))
        self._store_agy(
            _model("gemini-3.8-flash"), _model("gemini-4-neon"), at=NOW - timedelta(days=20)
        )
        record_route(self.cache, self.agy, AGY_SERVED, now=NOW)
        self._store_agy(
            _model("gemini-3.8-flash"), _model("gemini-4-neon"), _model("gemini-4-carbon")
        )
        snapshot = self.cache.load("antigravity")
        assert snapshot is not None and snapshot.route is not None
        self.assertEqual(snapshot.hidden, ("gemini-4-neon", "gemini-4-carbon"))
        # A model hidden earlier keeps its first sighting; it is not "new" when it returns.
        everything = self.cache._load("antigravity", filtered=False)
        assert everything is not None
        neon = next(item for item in everything.models if item.model_id == "gemini-4-neon")
        self.assertEqual(neon.first_seen_at, NOW - timedelta(days=20))

    def test_served_alias_makes_a_hidden_model_return(self) -> None:
        self._store_agy(_model("gemini-4-neon", "high", "low"))
        record_route(self.cache, self.agy, AGY_SERVED, now=NOW)
        widened = {"antigravity": AGY_SERVED["antigravity"] | {"gemini-4-neon"}}
        record_route(self.cache, self.agy, widened, now=NOW + timedelta(minutes=5))
        snapshot = self.cache.load("antigravity")
        assert snapshot is not None
        self.assertEqual([model.model_id for model in snapshot.models], ["gemini-4-neon"])
        self.assertEqual(snapshot.hidden, ())

    def test_codex_uses_exact_names_and_never_hides_the_default(self) -> None:
        codex = _agent("codex", "codex", "gpt-5.5", None)
        self.cache.store(
            "codex",
            (_model("gpt-6-sol", "high"), _model("gpt-5.5", "high"), _model("gpt-4", "high")),
            source_version="native",
            observed_at=NOW,
        )
        outcome = record_route(self.cache, codex, AGY_SERVED, now=NOW)
        snapshot = self.cache.load("codex")
        assert snapshot is not None
        self.assertEqual([model.model_id for model in snapshot.models], ["gpt-6-sol", "gpt-5.5"])
        self.assertEqual(snapshot.hidden, ("gpt-4",))
        self.assertFalse(outcome.default_served)

    def test_route_without_the_owner_is_unknown_and_changes_nothing(self) -> None:
        self._store_agy(_model("gemini-4-neon"))
        record_route(self.cache, self.agy, AGY_SERVED, now=NOW)
        with self.assertRaises(ProviderCatalogError):
            record_route(self.cache, self.agy, {"openai": frozenset({"gpt-6-sol"})}, now=NOW)
        snapshot = self.cache.load("antigravity")
        assert snapshot is not None and snapshot.route is not None
        self.assertEqual(snapshot.hidden, ("gemini-4-neon",))
        self.assertEqual(snapshot.route.checked_at, NOW)

    def test_malformed_route_rows_reject_the_whole_read(self) -> None:
        self.assertEqual(
            served_by_owner([{"id": "a", "owned_by": "openai"}, {"id": "b", "owned_by": "x"}]),
            {"openai": frozenset({"a"}), "x": frozenset({"b"})},
        )
        for row in ({"id": "a"}, {"id": "", "owned_by": "openai"}, "a"):
            with self.subTest(row=row), self.assertRaises(ProviderCatalogError):
                served_by_owner([{"id": "ok", "owned_by": "openai"}, row])

    def test_corrupt_route_block_is_ignored(self) -> None:
        self._store_agy(_model("gemini-4-neon"))
        record_route(self.cache, self.agy, AGY_SERVED, now=NOW)
        value = self.cache._read()
        value["providers"]["antigravity"]["route"]["rule"] = "guess"
        self.cache._write(value)
        snapshot = self.cache.load("antigravity")
        assert snapshot is not None
        self.assertIsNone(snapshot.route)
        self.assertEqual([model.model_id for model in snapshot.models], ["gemini-4-neon"])


class LaunchCheckTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.cache = ProviderCatalogCache(self.root / "provider-model-catalogs.json")
        self.agy = _agent("antigravity", "antigravity", "provider-selected", self.root / "route")
        self.cache.store(
            "antigravity",
            (_model("gemini-3.8-flash"), _model("gemini-4-neon")),
            source_version="1.0",
            observed_at=NOW,
        )

    def tearDown(self) -> None:
        self.directory.cleanup()

    def test_refuses_only_on_a_recent_successful_read(self) -> None:
        self.assertFalse(model_unserved(self.cache, "antigravity", "gemini-4-neon", now=NOW))
        record_route(self.cache, self.agy, AGY_SERVED, now=NOW)
        later = NOW + timedelta(minutes=30)
        self.assertTrue(model_unserved(self.cache, "antigravity", "gemini-4-neon", now=later))
        self.assertTrue(model_unserved(self.cache, "antigravity", "gemini-4-neon-high", now=later))
        self.assertFalse(model_unserved(self.cache, "antigravity", "gemini-3.8-flash", now=later))
        self.assertFalse(model_unserved(self.cache, "antigravity", "provider-selected", now=later))
        stale = NOW + timedelta(hours=2)
        self.assertFalse(model_unserved(self.cache, "antigravity", "gemini-4-neon", now=stale))

    def test_adapter_refuses_an_unserved_model_before_launch(self) -> None:
        check = launch_check(self.root / "state.db", self.agy)
        assert check is not None
        adapter = ExternalCliAdapter("antigravity", executable="/usr/bin/agy", model_unserved=check)
        record_route(self.cache, self.agy, AGY_SERVED, now=datetime.now(timezone.utc))
        with self.assertRaises(ProviderUnavailableError) as raised:
            adapter.build_argv(cwd=self.root, prompt="hi", model="gemini-4-neon", effort="high")
        self.assertEqual(raised.exception.code, "external_model_unserved")
        argv = adapter.build_argv(
            cwd=self.root, prompt="hi", model="gemini-3.8-flash", effort="high"
        )
        self.assertEqual(argv[-2:], ("--model", "gemini-3.8-flash-high"))

    def test_direct_message_shows_the_plain_refusal(self) -> None:
        from hermes_codex_router.external_service import direct_failure_html

        text = direct_failure_html(
            "Antigravity",
            ProviderUnavailableError("external_model_unserved", "The selected model is unserved."),
        )
        self.assertIn("не обслуживает маршрут", text)
        self.assertIn("/model", text)
        self.assertEqual(
            direct_failure_html("Antigravity", RuntimeError("x")),
            "Antigravity failed safely (RuntimeError).",
        )

    def test_only_route_checked_antigravity_agents_get_a_check(self) -> None:
        self.assertIsNone(launch_check(self.root / "state.db", replace(self.agy, runtime="codex")))
        self.assertIsNone(
            launch_check(self.root / "state.db", replace(self.agy, catalog_route_environment=None))
        )


class RefreshRouteTests(unittest.TestCase):
    def _config(self, root: Path, *agents: AgentDefinition) -> HubConfig:
        return HubConfig(
            schema_version=1,
            owner_user_ids=(1,),
            registry_path=root / "registry.json",
            state_path=root / "state.db",
            codex_socket_path=root / "codex.sock",
            manage_codex_server=False,
            terminal=None,  # type: ignore[arg-type]
            projects=(),
            agents=agents,
        )

    def test_monitor_reads_each_route_once_and_reports_results(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            route = root / "route.environment"
            config = self._config(
                root,
                _agent("antigravity", "antigravity", "provider-selected", route),
                _agent("codex", "codex", "gpt-5.5", route),
            )
            cache = ProviderCatalogCache(root / "provider-model-catalogs.json")
            cache.store(
                "antigravity",
                (_model("gemini-3.8-flash"), _model("gemini-4-neon")),
                source_version="1.0",
                observed_at=NOW,
            )
            # The native Codex source is fresh, so no app-server call is needed.
            cache.store(
                "codex",
                (_model("gpt-6-sol", "high"), _model("gpt-5.5", "high")),
                source_version="codex model/list openai-only",
                observed_at=NOW,
            )
            with patch(
                "hermes_codex_router.catalog_refresh.read_served_models",
                return_value=AGY_SERVED,
            ) as read:
                result = refresh_provider_catalogs(config, now=NOW)
            read.assert_called_once_with(route)
            self.assertEqual(result.hidden, {"antigravity": ("gemini-4-neon",)})
            self.assertEqual(result.default_unserved, ("codex",))
            self.assertEqual(result.route_failed, ())

            with patch(
                "hermes_codex_router.catalog_refresh.read_served_models",
                side_effect=ProviderCatalogError("down"),
            ):
                failed = refresh_provider_catalogs(config, now=NOW + timedelta(minutes=5))
            self.assertEqual(failed.route_failed, ("antigravity", "codex"))
            snapshot = cache.load("antigravity")
            assert snapshot is not None and snapshot.route is not None
            self.assertEqual(snapshot.route.checked_at, NOW)
            self.assertEqual(snapshot.hidden, ("gemini-4-neon",))

    def test_unconfigured_route_is_never_read(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = self._config(root, _agent("codex", "codex", "gpt-6-sol", None))
            ProviderCatalogCache(root / "provider-model-catalogs.json").store(
                "codex",
                (_model("gpt-6-sol", "high"),),
                source_version="codex model/list openai-only",
                observed_at=NOW,
            )
            with patch("hermes_codex_router.catalog_refresh.read_served_models") as read:
                result = refresh_provider_catalogs(config, now=NOW)
            read.assert_not_called()
            self.assertEqual((result.hidden, result.route_failed), ({}, ()))

    def test_monitor_alerts_when_the_default_model_is_unserved(self) -> None:
        from hermes_codex_router.catalog_refresh import CatalogRefreshResult
        from hermes_codex_router.monitoring import _catalog_alerts

        with tempfile.TemporaryDirectory() as directory:
            config = self._config(Path(directory))
            result = CatalogRefreshResult((), (), {}, default_unserved=("codex",))
            alerts = _catalog_alerts(config, result)
        self.assertEqual(
            [(alert.key, alert.code) for alert in alerts],
            [("catalog:codex:default-unserved", "provider_default_model_unserved")],
        )


if __name__ == "__main__":
    unittest.main()
