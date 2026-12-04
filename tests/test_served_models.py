from __future__ import annotations

import json
import subprocess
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
ROUTE = Path("/home/example/.config/hub/route.environment")
AGY_SERVED = {
    "antigravity": frozenset(
        {
            "gemini-3.8-flash",
            "gemini-3.8-flash-tiered",
            "gemini-4-hydrogen-high",
            "gemini-4-hydrogen-low",
        }
    ),
    "openai": frozenset({"gpt-6-sol"}),
}


def _model(model_id: str, *efforts: str) -> ProviderModel:
    return ProviderModel(model_id, model_id, efforts or ("default",))


def _agent(
    agent_id: str, runtime: str, default: str, route: Path | None = ROUTE
) -> AgentDefinition:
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
        self.agy = _agent("antigravity", "antigravity", "provider-selected")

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
        everything = self.cache.load("antigravity", include_hidden=True)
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

    def test_a_model_the_route_starts_serving_is_highlighted_as_new(self) -> None:
        long_ago = NOW - timedelta(days=60)
        self._store_agy(_model("gemini-3.8-flash"), at=long_ago - timedelta(days=1))
        self._store_agy(_model("gemini-3.8-flash"), _model("gemini-4-neon"), at=long_ago)
        # The first check sets no highlight: what is visible now is not news.
        record_route(self.cache, self.agy, AGY_SERVED, now=NOW)
        first = self.cache.load("antigravity")
        assert first is not None
        self.assertFalse(any(model.is_recently_added(now=NOW) for model in first.models))
        later = NOW + timedelta(hours=2)
        widened = {"antigravity": AGY_SERVED["antigravity"] | {"gemini-4-neon"}}
        record_route(self.cache, self.agy, widened, now=later)
        # A rediscovery keeps the moment the model became available.
        self._store_agy(_model("gemini-3.8-flash"), _model("gemini-4-neon"), at=later)
        snapshot = self.cache.load("antigravity")
        assert snapshot is not None
        neon = next(model for model in snapshot.models if model.model_id == "gemini-4-neon")
        flash = next(model for model in snapshot.models if model.model_id == "gemini-3.8-flash")
        self.assertEqual(neon.visible_since, later)
        self.assertTrue(neon.is_recently_added(now=later + timedelta(days=6)))
        self.assertFalse(neon.is_recently_added(now=later + timedelta(days=8)))
        self.assertFalse(flash.is_recently_added(now=later))

    def test_codex_uses_exact_names_and_never_hides_the_default(self) -> None:
        codex = _agent("codex", "codex", "gpt-5.5")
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
        for row in (
            {"id": "a"},
            {"id": "", "owned_by": "openai"},
            {"id": " ", "owned_by": "openai"},
            {"id": "a", "owned_by": " "},
            "a",
        ):
            with self.subTest(row=row), self.assertRaises(ProviderCatalogError):
                served_by_owner([{"id": "ok", "owned_by": "openai"}, row])

    def test_corrupt_route_block_is_ignored(self) -> None:
        self._store_agy(_model("gemini-4-neon"))
        record_route(self.cache, self.agy, AGY_SERVED, now=NOW)
        value = self.cache._read()
        for field, bad in (("rule", "guess"), ("rule", []), ("checked_at", 123), ("keep", None)):
            with self.subTest(field=field, bad=bad):
                broken = self.cache._read()
                broken["providers"]["antigravity"]["route"] = dict(
                    value["providers"]["antigravity"]["route"], **{field: bad}
                )
                self.cache._write(broken)
                snapshot = self.cache.load("antigravity")
                assert snapshot is not None
                self.assertIsNone(snapshot.route)
                self.assertEqual([model.model_id for model in snapshot.models], ["gemini-4-neon"])

    def test_menu_never_loses_the_configured_default(self) -> None:
        # Nothing discovered is served and discovery does not list the default.
        codex = _agent("codex", "codex", "gpt-6-sol")
        self.cache.store(
            "codex", (_model("gpt-4", "high"),), source_version="native", observed_at=NOW
        )
        record_route(self.cache, codex, AGY_SERVED, now=NOW)
        snapshot = self.cache.load("codex")
        assert snapshot is not None
        self.assertEqual(
            [(model.model_id, model.efforts) for model in snapshot.models],
            [("gpt-6-sol", ("high",))],
        )
        raw = self.cache.load("codex", include_hidden=True)
        assert raw is not None
        self.assertEqual([model.model_id for model in raw.models], ["gpt-4"])

    def test_levelled_default_is_represented_by_its_model(self) -> None:
        agy = _agent("antigravity", "antigravity", "gemini-3.8-flash-high")
        self._store_agy(_model("gemini-3.8-flash", "high"), _model("gemini-4-neon", "high"))
        record_route(self.cache, agy, AGY_SERVED, now=NOW)
        snapshot = self.cache.load("antigravity")
        assert snapshot is not None
        self.assertEqual([model.model_id for model in snapshot.models], ["gemini-3.8-flash"])

    def test_bare_row_without_the_default_level_does_not_represent_it(self) -> None:
        agy = _agent("antigravity", "antigravity", "gemini-3.8-flash-high")
        self._store_agy(_model("gemini-3.8-flash", "low"))
        record_route(self.cache, agy, AGY_SERVED, now=NOW)
        snapshot = self.cache.load("antigravity")
        assert snapshot is not None
        self.assertEqual(
            [model.model_id for model in snapshot.models],
            ["gemini-3.8-flash", "gemini-3.8-flash-high"],
        )

    def test_unencodable_route_text_is_ignored(self) -> None:
        self._store_agy(_model("gemini-4-neon"))
        record_route(self.cache, self.agy, AGY_SERVED, now=NOW)
        value = self.cache._read()
        value["providers"]["antigravity"]["route"]["keep"] = "\ud800"
        # Escaped in the file, as another writer could leave it.
        self.cache.path.write_text(json.dumps(value), encoding="utf-8")
        snapshot = self.cache.load("antigravity")
        assert snapshot is not None
        self.assertIsNone(snapshot.route)
        self.assertEqual([model.model_id for model in snapshot.models], ["gemini-4-neon"])

    def test_shared_lock_is_reentrant_for_one_thread(self) -> None:
        from hermes_codex_router.provider_catalog_cache import catalog_write_lock

        with catalog_write_lock(self.cache), catalog_write_lock(self.cache):
            self._store_agy(_model("gemini-3.8-flash"))
            self.cache.mark_failure("antigravity", observed_at=NOW)
        snapshot = self.cache.load("antigravity")
        assert snapshot is not None
        self.assertEqual(snapshot.last_failure_at, NOW)


class LaunchCheckTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.cache = ProviderCatalogCache(self.root / "provider-model-catalogs.json")
        self.agy = _agent("antigravity", "antigravity", "gemini-4-neon", self.root / "route")
        self.route_file = str(self.root / "route")
        self.cache.store(
            "antigravity",
            (_model("gemini-3.8-flash"), _model("gemini-4-neon")),
            source_version="1.0",
            observed_at=NOW,
        )

    def tearDown(self) -> None:
        self.directory.cleanup()

    def test_refuses_only_on_a_recent_read_of_the_same_route(self) -> None:
        def unserved(model: str, at: datetime, route_file: str | None = None) -> bool:
            return model_unserved(
                self.cache, "antigravity", model, route_file=route_file or self.route_file, now=at
            )

        self.assertFalse(unserved("gemini-4-neon", NOW))
        record_route(self.cache, self.agy, AGY_SERVED, now=NOW)
        later = NOW + timedelta(minutes=30)
        # The configured default is refused too; the menu still offers it.
        self.assertTrue(unserved("gemini-4-neon", later))
        self.assertTrue(unserved("gemini-4-neon-high", later))
        self.assertFalse(unserved("gemini-3.8-flash", later))
        self.assertFalse(unserved("provider-selected", later))
        self.assertFalse(unserved("gemini-4-neon", later, "/home/example/other-route"))
        self.assertTrue(unserved("gemini-4-neon", NOW + timedelta(hours=1, minutes=30)))
        self.assertFalse(unserved("gemini-4-neon", NOW + timedelta(hours=2)))
        self.assertFalse(unserved("gemini-4-neon", NOW - timedelta(minutes=1)))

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

            read_path = "hermes_codex_router.catalog_refresh.read_served_models"
            # Within the interval nothing is read again, and the results hold.
            with patch(read_path, side_effect=AssertionError("read twice")):
                quiet = refresh_provider_catalogs(config, now=NOW + timedelta(minutes=5))
            self.assertEqual(
                (quiet.hidden, quiet.default_unserved, quiet.route_failed),
                ({"antigravity": ("gemini-4-neon",)}, ("codex",), ()),
            )

            def failing(argv: tuple[str, ...], **_: object) -> subprocess.CompletedProcess[str]:
                return subprocess.CompletedProcess(argv, 1, "", "down")

            later = NOW + timedelta(hours=2)
            with (
                patch(read_path, side_effect=ProviderCatalogError("down")),
                patch(
                    "hermes_codex_router.catalog_refresh.native_codex_models",
                    side_effect=OSError("no socket"),
                ),
            ):
                failed = refresh_provider_catalogs(config, now=later, run=failing)
            self.assertEqual(failed.route_failed, ("antigravity", "codex"))
            snapshot = cache.load("antigravity")
            assert snapshot is not None and snapshot.route is not None
            self.assertEqual(snapshot.route.checked_at, NOW)
            self.assertEqual(snapshot.hidden, ("gemini-4-neon",))
            # Neither the failed read nor the failed discovery is retried every cycle.
            with (
                patch(read_path, side_effect=AssertionError("route retried at once")),
                patch(
                    "hermes_codex_router.catalog_refresh.native_codex_models",
                    side_effect=AssertionError("discovery retried at once"),
                ),
            ):
                again = refresh_provider_catalogs(
                    config, now=later + timedelta(minutes=5), run=failing
                )
            self.assertEqual((again.route_failed, again.failed), ((), ()))

    def test_refresh_interval_follows_hub_activity(self) -> None:
        from hermes_codex_router.catalog_refresh import refresh_interval
        from hermes_codex_router.monitoring import _last_inbound_update

        self.assertEqual(refresh_interval(None, NOW), timedelta(hours=1))
        self.assertEqual(refresh_interval(NOW - timedelta(hours=2), NOW), timedelta(hours=1))
        self.assertEqual(refresh_interval(NOW - timedelta(hours=4), NOW), timedelta(hours=12))
        snapshot: dict[str, object] = {
            "bot_offsets": [
                {"agent_id": "hub", "updated_at": "2026-12-02T09:00:00+00:00"},
                {"agent_id": "codex", "updated_at": "2026-12-02T11:30:00+00:00"},
                {"agent_id": "broken", "updated_at": "yesterday"},
            ]
        }
        self.assertEqual(_last_inbound_update(snapshot), NOW - timedelta(minutes=30))
        self.assertIsNone(_last_inbound_update({}))

    def test_removed_route_setting_clears_the_filter(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            agy = _agent("antigravity", "antigravity", "provider-selected", root / "route")
            cache = ProviderCatalogCache(root / "provider-model-catalogs.json")
            cache.store(
                "antigravity", (_model("gemini-4-neon"),), source_version="1.0", observed_at=NOW
            )
            record_route(cache, agy, AGY_SERVED, now=NOW)
            config = self._config(root, replace(agy, catalog_route_environment=None))
            refresh_provider_catalogs(config, now=NOW)
            snapshot = cache.load("antigravity")
            assert snapshot is not None
            self.assertIsNone(snapshot.route)
            self.assertEqual([model.model_id for model in snapshot.models], ["gemini-4-neon"])

    def test_only_visible_new_models_are_reported(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            agy = _agent("antigravity", "antigravity", "provider-selected", root / "route")
            cache = ProviderCatalogCache(root / "provider-model-catalogs.json")
            cache.store(
                "antigravity",
                (_model("gemini-3.8-flash", "high"),),
                source_version="1.0",
                observed_at=NOW - timedelta(days=1),
            )
            output = (
                "gemini-3.8-flash-high\tFlash\n"
                "gemini-4-carbon-high\tCarbon\n"
                "gemini-4-neon-high\tNeon\n"
            )
            served = {"antigravity": AGY_SERVED["antigravity"] | {"gemini-4-neon"}}

            def run(argv: tuple[str, ...], **_: object) -> subprocess.CompletedProcess[str]:
                return subprocess.CompletedProcess(argv, 0, output, "")

            with patch(
                "hermes_codex_router.catalog_refresh.read_served_models",
                return_value=served,
            ):
                result = refresh_provider_catalogs(self._config(root, agy), now=NOW, run=run)
            # ADR 0122: the route's own models join the menu; AGY's table only
            # orders it, and a table model the route does not serve is hidden.
            self.assertEqual(
                result.added,
                {"antigravity": ("gemini-4-neon", "gemini-3.8-flash-tiered", "gemini-4-hydrogen")},
            )
            self.assertEqual(result.hidden, {"antigravity": ("gemini-4-carbon",)})

    def test_one_route_read_shapes_both_the_menu_and_the_launch_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            agy = _agent("antigravity", "antigravity", "provider-selected", root / "route")
            first = {"antigravity": frozenset({"gemini-4-neon-low", "gemini-4-neon-high"})}
            second = {"antigravity": frozenset({"gemini-4-neon-high"})}

            def run(argv: tuple[str, ...], **_: object) -> subprocess.CompletedProcess[str]:
                return subprocess.CompletedProcess(argv, 0, "gemini-4-neon-high\tNeon\n", "")

            with patch(
                "hermes_codex_router.catalog_refresh.read_served_models",
                side_effect=[first, second],
            ) as read:
                refresh_provider_catalogs(self._config(root, agy), now=NOW, run=run)
            self.assertEqual(read.call_count, 1)
            snapshot = ProviderCatalogCache(root / "provider-model-catalogs.json").load(
                "antigravity"
            )
            assert snapshot is not None and snapshot.route is not None
            self.assertEqual(snapshot.route.served, first["antigravity"])
            self.assertEqual(snapshot.models[0].efforts, ("low", "high"))

    def test_cache_write_failures_do_not_stop_the_refresh(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            agy = _agent("antigravity", "antigravity", "provider-selected", None)
            codex = _agent("codex", "codex", "gpt-6-sol", root / "route")
            cache = ProviderCatalogCache(root / "provider-model-catalogs.json")
            cache.store(
                "codex",
                (_model("gpt-6-sol", "high"),),
                source_version="codex model/list openai-only",
                observed_at=NOW,
            )

            def failing(argv: tuple[str, ...], **_: object) -> subprocess.CompletedProcess[str]:
                return subprocess.CompletedProcess(argv, 1, "", "down")

            with (
                patch.object(ProviderCatalogCache, "mark_failure", side_effect=OSError("lock")),
                patch(
                    "hermes_codex_router.catalog_refresh.read_served_models",
                    return_value=AGY_SERVED,
                ),
            ):
                result = refresh_provider_catalogs(
                    self._config(root, agy, codex), now=NOW, run=failing
                )
            self.assertEqual(result.failed, ("antigravity",))
            self.assertEqual(result.route_failed, ())

    def test_retired_built_in_list_is_replaced_when_discovery_fails(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            agy = _agent("antigravity", "antigravity", "provider-selected", None)
            cache = ProviderCatalogCache(root / "provider-model-catalogs.json")
            cache.store(
                "antigravity",
                (_model("gemini-3.5-flash", "high"),),
                source_version="built-in fallback",
                observed_at=NOW,
            )

            def failing(argv: tuple[str, ...], **_: object) -> subprocess.CompletedProcess[str]:
                return subprocess.CompletedProcess(argv, 1, "", "down")

            result = refresh_provider_catalogs(self._config(root, agy), now=NOW, run=failing)
            self.assertEqual(result.failed, ("antigravity",))
            snapshot = cache.load("antigravity")
            assert snapshot is not None
            self.assertEqual(snapshot.source_version, "configured fallback")
            self.assertEqual([model.model_id for model in snapshot.models], ["provider-selected"])

    def test_replaced_route_file_drops_old_evidence_even_if_unreadable(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            agy = _agent("antigravity", "antigravity", "provider-selected", root / "old")
            cache = ProviderCatalogCache(root / "provider-model-catalogs.json")
            cache.store(
                "antigravity", (_model("gemini-4-neon"),), source_version="1.0", observed_at=NOW
            )
            record_route(cache, agy, AGY_SERVED, now=NOW)
            moved = replace(agy, catalog_route_environment=root / "new")
            with patch(
                "hermes_codex_router.catalog_refresh.read_served_models",
                side_effect=ProviderCatalogError("down"),
            ):
                result = refresh_provider_catalogs(self._config(root, moved), now=NOW)
            self.assertEqual(result.route_failed, ("antigravity",))
            snapshot = cache.load("antigravity")
            assert snapshot is not None
            self.assertIsNone(snapshot.route)
            self.assertEqual([model.model_id for model in snapshot.models], ["gemini-4-neon"])

    def test_deeply_nested_route_answer_is_route_unknown(self) -> None:
        from hermes_codex_router.served_models import read_served_models

        with (
            patch(
                "hermes_codex_router.served_models.fetch_route_model_rows",
                side_effect=RecursionError,
            ),
            self.assertRaises(ProviderCatalogError),
        ):
            read_served_models(ROUTE)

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
