"""ADR 0122: Antigravity menus and launches use the route's exact model IDs."""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from hermes_codex_router.antigravity_model import (
    exact_route_id,
    group_route_ids,
    launch_arguments,
    request_served,
    serves,
    valid_route_id,
)
from hermes_codex_router.external_runtime import ExternalCliAdapter, ProviderUnavailableError
from hermes_codex_router.hub_config import AgentDefinition
from hermes_codex_router.local_transfer import local_resume_command
from hermes_codex_router.provider_catalog import ProviderModel
from hermes_codex_router.provider_catalog_cache import ProviderCatalogCache
from hermes_codex_router.served_models import (
    LaunchRoute,
    antigravity_route_models,
    launch_check,
    launch_route,
    record_route,
    route_ids,
)

# A fictional account catalog shaped like a real proxy's `antigravity` group.
SERVED = frozenset(
    {
        "gemini-4-neon-low",
        "gemini-4-neon-medium",
        "gemini-4-neon-high",
        "gemini-4-neon-xhigh",
        "gemini-4-hydrogen-high",
        "gemini-4-hydrogen-tiered-high",
        "gemini-4-hydrogen-tiered-xhigh",
        "gemini-4-hydrogen-sonar",
        "gemini-3.8-flash",
        "gemini-3.8-flash-tiered",
        "gemini-pro-orchestrator-argon",
        "claude-opus-5-5-low",
        "claude-opus-5-5-high",
        "tab_flash_lite_preview",
    }
)
TABLE = (
    ProviderModel("gemini-4-neon", "Neon", ("high", "xhigh", "medium", "low")),
    ProviderModel("gemini-4-carbon", "Carbon", ("high", "medium", "low")),
    ProviderModel("gemini-3.8-flash", "Flash", ("high", "medium", "low")),
)
ROUTE = Path("/home/example/.config/hub/route.environment")


def _agent(route: Path | None = ROUTE) -> AgentDefinition:
    return AgentDefinition(
        "antigravity",
        "Antigravity",
        "antigravity_bot",
        "antigravity",
        None,
        False,
        False,
        "provider-selected",
        "high",
        catalog_route_environment=route,
    )


def _store(cache: ProviderCatalogCache) -> None:
    # Route evidence is recorded only for an agent that already has a catalog.
    cache.store(
        "antigravity",
        antigravity_route_models(SERVED, TABLE),
        source_version="1.0",
        observed_at=datetime.now(timezone.utc),
    )


class GroupingTests(unittest.TestCase):
    def test_level_variants_become_one_model_and_other_words_stay_in_the_name(self) -> None:
        groups = group_route_ids(SERVED)
        self.assertEqual(groups["gemini-4-neon"], ("low", "medium", "high", "xhigh"))
        self.assertEqual(groups["gemini-4-hydrogen"], ("high",))
        self.assertEqual(groups["gemini-4-hydrogen-tiered"], ("high", "xhigh"))
        self.assertEqual(groups["gemini-4-hydrogen-sonar"], ("default",))
        self.assertEqual(groups["claude-opus-5-5"], ("low", "high"))
        self.assertEqual(groups["gemini-3.8-flash"], ("default",))
        self.assertEqual(groups["tab_flash_lite_preview"], ("default",))

    def test_a_bare_alias_beside_its_variants_stays_a_separate_choice(self) -> None:
        groups = group_route_ids(SERVED | {"gemini-4-neon"})
        self.assertEqual(groups["gemini-4-neon"], ("default", "low", "medium", "high", "xhigh"))

    def test_unsafe_identifiers_never_become_choices(self) -> None:
        unsafe = {
            "gemini-api://gemini-4-neon-high",
            "http://127.0.0.1:1/x",
            "../gemini-4-neon",
            "gemini 4",
            "-gemini",
            "gemini-4-neon?alt=sse",
            "x" * 129,
            "",
        }
        for value in unsafe:
            self.assertFalse(valid_route_id(value), value)
        self.assertEqual(group_route_ids(unsafe), {})
        self.assertTrue(valid_route_id("tab_flash_lite_preview"))


class LaunchTests(unittest.TestCase):
    def test_a_level_names_its_own_exact_id_and_travels_in_effort(self) -> None:
        self.assertEqual(
            launch_arguments("gemini-4-neon", "low", SERVED),
            ("--model", "gemini-api://gemini-4-neon-low", "--effort", "low"),
        )
        self.assertEqual(
            launch_arguments("gemini-4-hydrogen-tiered", "xhigh", SERVED),
            ("--model", "gemini-api://gemini-4-hydrogen-tiered-xhigh", "--effort", "xhigh"),
        )

    def test_legacy_session_keeps_its_bare_name_and_level(self) -> None:
        # Before ADR 0122 AGY sent the bare name with the level in the body;
        # the exact form of the same request keeps that meaning.
        self.assertEqual(
            launch_arguments("gemini-3.8-flash", "high", SERVED),
            ("--model", "gemini-api://gemini-3.8-flash", "--effort", "high"),
        )
        self.assertIsNone(exact_route_id("gemini-3.8-flash", "high", SERVED - {"gemini-3.8-flash"}))

    def test_default_sends_no_effort_and_a_level_agy_cannot_send_keeps_its_selector(self) -> None:
        self.assertEqual(
            launch_arguments("gemini-4-hydrogen-sonar", "default", SERVED),
            ("--model", "gemini-api://gemini-4-hydrogen-sonar"),
        )
        # `minimal` cannot travel in --effort; the built-in selector keeps its meaning.
        self.assertEqual(
            launch_arguments("gemini-3.8-flash", "minimal", SERVED),
            ("--model", "gemini-3.8-flash-minimal"),
        )
        self.assertEqual(
            launch_arguments("gemini-3.8-flash", "minimal", SERVED | {"gemini-3.8-flash-minimal"}),
            ("--model", "gemini-api://gemini-3.8-flash-minimal"),
        )

    def test_a_wire_exception_keeps_the_built_in_target_even_beside_a_bare_id(self) -> None:
        served = SERVED | {"gemini-3.1-pro", "gemini-3.1-pro-preview"}
        self.assertEqual(
            launch_arguments("gemini-3.1-pro", "high", served), ("--model", "gemini-3.1-pro-high")
        )
        self.assertTrue(request_served("gemini-3.1-pro", "high", served))
        self.assertFalse(request_served("gemini-3.1-pro", "high", SERVED))

    def test_a_request_is_judged_by_its_wire_target_not_its_family(self) -> None:
        only_high = frozenset({"gemini-4-neon-high"})
        self.assertTrue(serves("gemini-4-neon", only_high))
        self.assertTrue(request_served("gemini-4-neon", "high", only_high))
        self.assertFalse(request_served("gemini-4-neon", "low", only_high))
        self.assertFalse(request_served("gemini-4-neon", "default", only_high))

    def test_without_route_evidence_or_a_match_the_built_in_selector_stays(self) -> None:
        self.assertEqual(
            launch_arguments("gemini-4-neon", "high", None), ("--model", "gemini-4-neon-high")
        )
        self.assertEqual(
            launch_arguments("gemini-3.1-pro", "high", SERVED), ("--model", "gemini-3.1-pro-high")
        )
        self.assertEqual(launch_arguments(None, "high", SERVED), ())

    def test_a_family_with_any_served_variant_is_served(self) -> None:
        self.assertTrue(serves("gemini-4-hydrogen", SERVED))
        self.assertTrue(serves("claude-opus-5-5", SERVED))
        self.assertFalse(serves("gemini-4-carbon", SERVED))


class MenuTests(unittest.TestCase):
    def test_route_models_follow_agy_order_then_the_rest(self) -> None:
        models = antigravity_route_models(SERVED, TABLE)
        ids = [model.model_id for model in models]
        self.assertEqual(ids[:3], ["gemini-4-neon", "gemini-4-carbon", "gemini-3.8-flash"])
        self.assertEqual(
            ids[3:],
            sorted(set(group_route_ids(SERVED)) - {"gemini-4-neon", "gemini-3.8-flash"}),
        )
        by_id = {model.model_id: model for model in models}
        # A bare-only ID offers the levels AGY itself sends for that model.
        self.assertEqual(by_id["gemini-3.8-flash"].efforts, ("default", "high", "medium", "low"))
        self.assertEqual(by_id["gemini-4-neon"].efforts, ("low", "medium", "high", "xhigh"))
        self.assertEqual(by_id["gemini-pro-orchestrator-argon"].efforts, ("default",))
        self.assertEqual(
            by_id["gemini-pro-orchestrator-argon"].label, "Gemini Pro Orchestrator Argon"
        )

    def test_a_table_model_the_route_does_not_serve_is_kept_for_the_route_check(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            cache = ProviderCatalogCache(Path(directory) / "catalogs.json")
            now = datetime.now(timezone.utc)
            cache.store(
                "antigravity",
                antigravity_route_models(SERVED, TABLE),
                source_version="1.0",
                observed_at=now,
            )
            record_route(cache, _agent(), {"antigravity": SERVED}, now=now)
            snapshot = cache.load("antigravity")
            assert snapshot is not None
            self.assertEqual(snapshot.hidden, ("gemini-4-carbon",))
            shown = {model.model_id for model in snapshot.models}
            self.assertIn("claude-opus-5-5", shown)
            self.assertIn("gemini-4-hydrogen-tiered", shown)


class AdapterTests(unittest.TestCase):
    def test_turn_and_native_resume_use_the_same_exact_selector(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state = root / "state.db"
            agent = _agent(root / "route")
            cache = ProviderCatalogCache(root / "provider-model-catalogs.json")
            _store(cache)
            record_route(cache, agent, {"antigravity": SERVED}, now=datetime.now(timezone.utc))
            source = route_ids(state, agent)
            assert source is not None
            adapter = ExternalCliAdapter("antigravity", executable="/usr/bin/agy", route_ids=source)
            argv = adapter.build_argv(cwd=root, prompt="hi", model="gemini-4-neon", effort="xhigh")
            expected = ("--model", "gemini-api://gemini-4-neon-xhigh", "--effort", "xhigh")
            self.assertEqual(argv[-4:], expected)
            route = source()
            assert route is not None
            resume = local_resume_command(
                "antigravity",
                "/usr/bin/agy",
                "conv-123",
                root,
                model="gemini-4-neon",
                effort="xhigh",
                route_ids=route.served,
            )
            self.assertEqual(resume.argv[-4:], expected)

    def test_preflight_refuses_a_level_the_route_does_not_serve(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            agent = _agent(root / "route")
            cache = ProviderCatalogCache(root / "provider-model-catalogs.json")
            only_high = frozenset({"gemini-4-neon-high"})
            cache.store(
                "antigravity",
                antigravity_route_models(only_high),
                source_version="1.0",
                observed_at=datetime.now(timezone.utc),
            )
            record_route(cache, agent, {"antigravity": only_high}, now=datetime.now(timezone.utc))
            adapter = ExternalCliAdapter(
                "antigravity",
                executable="/usr/bin/agy",
                model_unserved=launch_check(root / "state.db", agent),
                route_ids=route_ids(root / "state.db", agent),
            )
            with self.assertRaises(ProviderUnavailableError) as raised:
                adapter.build_argv(cwd=root, prompt="hi", model="gemini-4-neon", effort="low")
            self.assertEqual(raised.exception.code, "external_model_unserved")
            argv = adapter.build_argv(cwd=root, prompt="hi", model="gemini-4-neon", effort="high")
            self.assertEqual(
                argv[-4:], ("--model", "gemini-api://gemini-4-neon-high", "--effort", "high")
            )
            # The provider-selected sentinel reaches the adapter as no model at all.
            argv = adapter.build_argv(cwd=root, prompt="hi", model=None, effort="high")
            self.assertNotIn("--model", argv)
            self.assertNotIn("--effort", argv)

    def test_evidence_from_another_route_file_is_not_used(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cache = ProviderCatalogCache(root / "provider-model-catalogs.json")
            _store(cache)
            now = datetime.now(timezone.utc)
            record_route(cache, _agent(root / "route"), {"antigravity": SERVED}, now=now)
            route = launch_route(cache, "antigravity", route_file=str(root / "route"))
            self.assertEqual(route, LaunchRoute(SERVED, True))
            self.assertIsNone(launch_route(cache, "antigravity", route_file="/other"))
            self.assertIsNone(route_ids(root / "state.db", _agent(None)))
            later = now + timedelta(hours=3)
            stale = launch_route(cache, "antigravity", route_file=str(root / "route"), now=later)
            self.assertEqual(stale, LaunchRoute(SERVED, False))

    def test_one_launch_reads_one_snapshot_for_refusal_and_arguments(self) -> None:
        # A refresh between two reads must not mix evidence (review round 2).
        snapshots = iter(
            (
                LaunchRoute(frozenset({"gemini-4-neon-high"}), True),
                LaunchRoute(frozenset({"gemini-4-neon-low"}), True),
            )
        )
        reads: list[LaunchRoute | None] = []

        def source() -> LaunchRoute | None:
            reads.append(next(snapshots))
            return reads[-1]

        adapter = ExternalCliAdapter("antigravity", executable="/usr/bin/agy", route_ids=source)
        with tempfile.TemporaryDirectory() as directory:
            argv = adapter.build_argv(
                cwd=Path(directory), prompt="hi", model="gemini-4-neon", effort="high"
            )
        self.assertEqual(len(reads), 1)
        self.assertEqual(
            argv[-4:], ("--model", "gemini-api://gemini-4-neon-high", "--effort", "high")
        )

    def test_stale_evidence_resolves_ids_but_never_refuses(self) -> None:
        adapter = ExternalCliAdapter(
            "antigravity",
            executable="/usr/bin/agy",
            route_ids=lambda: LaunchRoute(frozenset({"gemini-4-neon-high"}), False),
        )
        with tempfile.TemporaryDirectory() as directory:
            argv = adapter.build_argv(
                cwd=Path(directory), prompt="hi", model="gemini-4-neon", effort="low"
            )
        self.assertEqual(argv[-2:], ("--model", "gemini-4-neon-low"))


if __name__ == "__main__":
    unittest.main()
