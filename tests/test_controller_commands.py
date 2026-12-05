from __future__ import annotations

import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import cast
from unittest.mock import patch

from hermes_codex_router.codex_appserver import LimitWindow, RateLimits
from hermes_codex_router.controller_commands import (
    ControllerCommandOrchestrator,
    HtmlCommandDecision,
    TextCommandDecision,
)
from hermes_codex_router.hub_config import (
    AgentDefinition,
    HubConfig,
    HubTelegramBot,
    ProjectBinding,
    TerminalSettings,
)
from hermes_codex_router.model_selection import ModelSelectionError
from hermes_codex_router.provider_catalog_cache import CachedProviderModel, CatalogSnapshot
from hermes_codex_router.provider_limits import ProviderLimit
from hermes_codex_router.state import HubState, StateError


class ControllerCommandTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory()
        self.base = Path(self.tempdir.name)
        self.config = HubConfig(
            schema_version=1,
            owner_user_ids=(101,),
            registry_path=self.base / "projects.json",
            state_path=self.base / "state.db",
            codex_socket_path=self.base / "codex.sock",
            manage_codex_server=False,
            terminal=TerminalSettings("tmux-only", None, "Example Linux"),
            projects=(ProjectBinding("example-project", -1001234567890),),
            agents=(
                AgentDefinition(
                    "codex",
                    "Codex",
                    "example_codex_bot",
                    "codex",
                    None,
                    True,
                    False,
                    "gpt-example",
                    "high",
                ),
                AgentDefinition(
                    "opencode",
                    "OpenCode",
                    "example_opencode_bot",
                    "opencode",
                    None,
                    True,
                    False,
                    "opencode-example",
                    "default",
                ),
            ),
        )
        self.state = HubState.open(self.config.state_path, codex_permission_profile=None)
        self.addCleanup(self.state.close)
        self.addCleanup(self.tempdir.cleanup)
        self.topic = self.state.observe_topic(
            project_id="example-project",
            chat_id=-1001234567890,
            thread_id=7,
            title="Example topic",
        )
        self.orchestrator = ControllerCommandOrchestrator(self.config, self.state)

    @staticmethod
    def _catalog(agent_id: str = "codex") -> CatalogSnapshot:
        return CatalogSnapshot(
            agent_id,
            (
                CachedProviderModel("gpt-example", "GPT Example", ("low", "high"), "key-one"),
                CachedProviderModel("gpt-next", "GPT Next", ("medium", "high"), "key-two"),
            ),
            datetime(2026, 9, 21, tzinfo=timezone.utc),
            "fictional-source",
            None,
        )

    @staticmethod
    def _buttons(decision: HtmlCommandDecision) -> list[dict[str, str]]:
        rows = cast(list[list[dict[str, str]]], decision.reply_markup["inline_keyboard"])
        return [button for row in rows for button in row]

    def test_topic_menu_offers_only_the_applicable_writer_transfer(self) -> None:
        session = self.state.activate_agent(self.topic.topic_id, "codex", "gpt-example", "high")
        self.state.bind_provider_session(session.session_id, "fictional-thread", None)

        def actions(config: HubConfig) -> set[str]:
            menu = ControllerCommandOrchestrator(config, self.state).control_menu(self.topic)
            return {button["callback_data"] for button in self._buttons(menu)}

        self.assertIn("menu:local", actions(self.config))
        self.assertNotIn("menu:return", actions(self.config))
        self.assertNotIn(
            "menu:local", actions(replace(self.config, codex_permission_profile="full"))
        )
        self.state.set_writer_mode(session.session_id, "local")
        self.assertIn("menu:return", actions(self.config))
        self.assertNotIn("menu:local", actions(self.config))
        self.assertNotIn("menu:new", actions(self.config))
        removed_agent = replace(self.config, agents=self.config.agents[1:])
        self.assertEqual(actions(removed_agent), {"menu:model", "menu:accounts"})

    def test_empty_status_is_deterministic_and_has_no_sender_identity(self) -> None:
        decision = self.orchestrator.status(self.topic, RateLimits(None, None))
        self.assertIsInstance(decision, TextCommandDecision)
        self.assertEqual(decision.text, "No active agent session has been created yet.")
        self.assertIsNone(decision.response_agent_id)

    def test_status_names_local_blocker_action_in_owner_context(self) -> None:
        owner = self.state.activate_agent(self.topic.topic_id, "codex", "gpt-example", "high")
        other_topic = self.state.observe_topic(
            project_id="example-project",
            chat_id=self.topic.chat_id,
            thread_id=8,
            title="Fictional other topic",
        )
        self.state.activate_agent(other_topic.topic_id, "opencode", "opencode-example", "default")
        self.state.set_writer_mode(owner.session_id, "local")
        owner_status = self.orchestrator.status(self.topic, None)
        other_status = self.orchestrator.status(other_topic, None)
        self.assertIn("/return here", owner_status.text)
        self.assertIn("owner topic", other_status.text)
        self.assertNotIn(str(self.base), other_status.text)

    def test_status_shows_held_job_for_non_codex_topic(self) -> None:
        owner = self.state.activate_agent(self.topic.topic_id, "codex", "gpt-example", "high")
        other_topic = self.state.observe_topic(
            project_id="example-project",
            chat_id=self.topic.chat_id,
            thread_id=9,
            title="Fictional other topic",
        )
        selected = self.state.activate_agent(
            other_topic.topic_id, "opencode", "opencode-example", "default"
        )
        self.state.enqueue_provider_job(
            idempotency_key="fictional-held-status",
            chat_id=other_topic.chat_id,
            message_id=901,
            topic_id=other_topic.topic_id,
            agent_id=selected.agent_id,
            session_id=selected.session_id,
            session_generation=selected.generation,
            model=selected.model,
            effort=selected.effort,
            payload_text="Fictional queued work",
        )
        with self.state._connection:
            self.state._connection.execute(
                "UPDATE agent_sessions SET writer_mode='local' WHERE session_id=?",
                (owner.session_id,),
            )
        self.state.set_writer_mode(owner.session_id, "telegram")
        status = self.orchestrator.status(other_topic, None)
        self.assertIn("held before provider execution: 1", status.text)
        self.assertIn("confirm or cancel", status.text)

    def test_status_uses_supplied_limits_without_provider_access(self) -> None:
        session = self.state.activate_agent(self.topic.topic_id, "codex", "gpt-example", "high")
        self.state.set_context_remaining(session.session_id, 73.25)
        decision = self.orchestrator.status(
            self.topic,
            RateLimits(LimitWindow(83, 1_800_000_000, 300), LimitWindow(64, 1_800_100_000, 10080)),
        )
        self.assertEqual(decision.response_agent_id, "codex")
        self.assertIn("Codex · Gpt Example · High", decision.text)
        self.assertIn("Context 73.2%", decision.text)
        self.assertNotIn("Account", decision.text)
        self.assertIn("5h 83%", decision.text)

    def test_codex_status_without_reported_limits_shows_no_window(self) -> None:
        self.state.activate_agent(self.topic.topic_id, "codex", "gpt-example", "high")
        decision = self.orchestrator.status(self.topic, None)
        self.assertIn("Codex · Gpt Example · High", decision.text)
        self.assertNotIn("window", decision.text)
        self.assertNotIn("%", decision.text)
        self.assertNotIn("Account", decision.text)

    def test_status_advertises_hub_delivery_recovery_only_when_that_path_is_configured(
        self,
    ) -> None:
        self.state.activate_agent(self.topic.topic_id, "codex", "gpt-example", "high")
        controls = {
            "saved_results_awaiting_delivery": 0,
            "nonblocking_notices": 0,
            "outstanding": 1,
            "queue_only": 0,
            "final_reconciled": 0,
            "progress_reconciled": 0,
        }
        with patch.object(self.state.delivery, "topic_delivery_controls", return_value=controls):
            local_only = self.orchestrator.status(self.topic, None)
        self.assertNotIn("/delivery", local_only.text)
        self.assertIn("local delivery-hold preview", local_only.text)

        hub_config = replace(
            self.config,
            hub_bot=HubTelegramBot(
                "example_hub_bot", self.base / "hub-token", telegram_user_id=700
            ),
            dispatch_mode="queue",
            queue_runtime="external",
            outbox_runtime="external",
            external_worker_agent_ids=("codex",),
        )
        hub_commands = ControllerCommandOrchestrator(hub_config, self.state)
        with patch.object(self.state.delivery, "topic_delivery_controls", return_value=controls):
            hub_status = hub_commands.status(self.topic, None)
        self.assertIn("reply /delivery to the exact Hub warning", hub_status.text)
        self.assertIn("local delivery-hold preview", hub_status.text)
        with (
            patch("hermes_codex_router.artifact_capabilities.REMOTE_DELIVERY_HOLD_RECOVERY", False),
            patch.object(self.state.delivery, "topic_delivery_controls", return_value=controls),
        ):
            disabled_status = hub_commands.status(self.topic, None)
        self.assertNotIn("/delivery", disabled_status.text)
        self.assertIn("local delivery-hold preview", disabled_status.text)

    def test_accounts_ignores_a_retired_codex_pool_snapshot(self) -> None:
        # State written by a release with multi-auth may still hold its last snapshot.
        self.state.record_runtime_event(
            "codex", "info", "account_pool_snapshot", '{"available": true, "accounts": []}'
        )
        decision = self.orchestrator.accounts()
        self.assertIsInstance(decision, TextCommandDecision)
        self.assertNotIn("Codex", decision.text)
        self.assertIn("OpenCode Go", decision.text)

    def test_accounts_uses_one_injected_time_for_cached_limit_expiry(self) -> None:
        self.state.record_runtime_event(
            "opencode",
            "warning",
            "provider_limit",
            ProviderLimit("opencode-go", "5-hour", 0, 2_000).to_json(),
        )
        current = self.orchestrator.accounts(now=1_000)
        expired = self.orchestrator.accounts(now=3_000)
        self.assertIn("5h 0%", current.text)
        self.assertNotIn("5h 0%", expired.text)

    def test_provider_model_and_effort_callbacks_are_exact(self) -> None:
        active = self.state.activate_agent(self.topic.topic_id, "codex", "gpt-example", "high")
        providers = self.orchestrator.provider_menu(self.topic)
        self.assertEqual(
            [button["callback_data"] for button in self._buttons(providers)],
            ["provider:codex", "provider:opencode"],
        )
        self.assertTrue(self._buttons(providers)[0]["text"].startswith("✓ "))

        catalog = self._catalog()
        models = self.orchestrator.model_menu(self.topic, "codex", catalog)
        self.assertEqual(
            [button["callback_data"] for button in self._buttons(models)],
            ["choose:codex:key-one", "choose:codex:key-two", "modelrefresh:codex:0"],
        )
        efforts = self.orchestrator.effort_menu(self.topic, "codex", "key-two", catalog)
        self.assertEqual(
            [button["callback_data"] for button in self._buttons(efforts)],
            ["use:codex:key-two:medium", "use:codex:key-two:high"],
        )
        current = self.state.active_session(self.topic.topic_id)
        assert current is not None
        self.assertEqual(current.session_id, active.session_id)

    def _job_outcome(
        self,
        session_id: str,
        model: str,
        status: str,
        *,
        at: datetime,
        error_code: str | None = None,
        error_detail: str | None = None,
        actual_model: str | None = None,
        result_at: datetime | None = None,
    ) -> None:
        self._job_count = getattr(self, "_job_count", 0) + 1
        job_id = f"job-{self._job_count}"
        connection = self.state._connection
        with connection:
            connection.execute(
                """INSERT INTO provider_jobs (
                       job_id, idempotency_key, chat_id, message_id, topic_id, topic_sequence,
                       agent_id, session_id, session_generation, model, effort, payload_text,
                       status, error_class, error_code, error_detail, created_at, updated_at)
                   VALUES (?, ?, -1001234567890, ?, ?, ?, 'codex', ?, 1, ?, 'high', 'example',
                           ?, ?, ?, ?, ?, ?)""",
                (
                    job_id,
                    job_id,
                    self._job_count,
                    self.topic.topic_id,
                    self._job_count,
                    session_id,
                    model,
                    status,
                    "provider_terminal" if error_code else None,
                    error_code,
                    error_detail,
                    at.isoformat(),
                    at.isoformat(),
                ),
            )
            if actual_model is not None:
                connection.execute(
                    """INSERT INTO provider_job_results
                           (result_id, job_id, visible_response, actual_model, created_at)
                       VALUES (?, ?, 'example answer', ?, ?)""",
                    (f"result-{job_id}", job_id, actual_model, (result_at or at).isoformat()),
                )

    def test_model_menu_ranks_by_recent_real_turns_without_hiding(self) -> None:
        session = self.state.activate_agent(self.topic.topic_id, "codex", "gpt-next", "high")
        now = datetime.now(timezone.utc)
        catalog = replace(
            self._catalog(),
            models=tuple(
                CachedProviderModel(model_id, label, ("high",), f"key-{model_id}")
                for model_id, label in (
                    ("gpt-refused", "GPT Refused"),
                    ("gpt-unknown", "GPT Unknown"),
                    ("gpt-working", "GPT Working"),
                    ("gpt-old", "GPT Old"),
                    ("gpt-example", "GPT Example"),
                    ("gpt-next", "GPT Next"),
                )
            ),
        )
        self._job_outcome(
            session.session_id,
            "gpt-refused",
            "failed",
            at=now - timedelta(hours=1),
            error_code="claude_model_unavailable",
            error_detail="Usage credits are required for this model.",
        )
        self._job_outcome(
            session.session_id, "gpt-working", "completed", at=now, actual_model="gpt-working"
        )
        # Outside the evidence window: the model is unverified again.
        self._job_outcome(
            session.session_id,
            "gpt-old",
            "failed",
            at=now - timedelta(days=8),
            error_code="claude_model_unavailable",
        )
        # A success delivered late is dated by its answer, so a newer refusal stays.
        self._job_outcome(
            session.session_id,
            "gpt-refused",
            "completed",
            at=now,
            actual_model="gpt-refused",
            result_at=now - timedelta(hours=2),
        )
        menu = self.orchestrator.model_menu(self.topic, "codex", catalog)
        labels = [button["text"] for button in self._buttons(menu)][:-1]
        # Current choice, then the default, working, unverified, and refused last.
        self.assertEqual(
            labels,
            [
                "✓ GPT Next",
                "GPT Example",
                "GPT Working",
                "GPT Unknown",
                "GPT Old",
                "⚠️ GPT Refused",
            ],
        )
        self.assertIn(
            "GPT Refused — provider refused on "
            f"{(now - timedelta(hours=1)):%Y-%m-%d}: "
            "Usage credits are required for this model.",
            menu.html,
        )
        # Ranking never removes a choice from the snapshot that selection validates.
        self.orchestrator.apply_model_selection(
            self.topic, "codex", "key-gpt-refused", "high", catalog
        )

    def test_model_buttons_take_a_full_row_each(self) -> None:
        # Long names differ at the end ("... Lite Preview"); two per row cut them off.
        menu = self.orchestrator.model_menu(self.topic, "codex", self._catalog())
        rows = cast(list[list[dict[str, str]]], menu.reply_markup["inline_keyboard"])
        self.assertEqual([len(row) for row in rows], [1, 1, 1])
        self.assertEqual(rows[-1][0]["callback_data"], "modelrefresh:codex:0")
        long_catalog = replace(
            self._catalog(),
            models=tuple(
                CachedProviderModel(f"gpt-{n}", f"GPT {n}", ("high",), f"key-{n}")
                for n in range(20)
            ),
        )
        middle = self.orchestrator.model_menu(self.topic, "codex", long_catalog, page=1)
        rows = cast(list[list[dict[str, str]]], middle.reply_markup["inline_keyboard"])
        # Back, refresh and forward stay together on one row.
        self.assertEqual([len(row) for row in rows], [1] * 8 + [3])

    def test_apply_uses_the_displayed_catalog_snapshot_exactly(self) -> None:
        old = self.state.activate_agent(self.topic.topic_id, "codex", "gpt-example", "high")
        result = self.orchestrator.apply_model_selection(
            self.topic,
            "codex",
            "key-two",
            "medium",
            self._catalog(),
            expected_session_id=old.session_id,
        )
        self.assertIsInstance(result, TextCommandDecision)
        current = self.state.active_session(self.topic.topic_id)
        self.assertIsNotNone(current)
        assert current is not None
        self.assertEqual((current.model, current.effort), ("gpt-next", "medium"))
        self.assertEqual(self.state.get_session(old.session_id).status, "archived")

    def test_claude_selection_and_switch_back_keep_exact_native_binding(self) -> None:
        claude = replace(
            self.config.agents[1], agent_id="claude", runtime="claude", display_name="Claude"
        )
        self.config = replace(self.config, agents=(self.config.agents[0], claude))
        self.orchestrator = ControllerCommandOrchestrator(self.config, self.state)
        active = self.state.activate_agent(self.topic.topic_id, "claude", "gpt-example", "high")
        active = self.state.bind_provider_session(
            active.session_id, "00000000-0000-4000-8000-000000000001", None
        )
        self.orchestrator.apply_model_selection(
            self.topic,
            "claude",
            "key-two",
            "medium",
            self._catalog("claude"),
            expected_session_id=active.session_id,
        )
        selected = self.state.active_session(self.topic.topic_id)
        assert selected is not None
        self.assertEqual(selected.session_id, active.session_id)
        self.assertEqual(selected.provider_session_id, active.provider_session_id)
        self.assertEqual((selected.model, selected.effort), ("gpt-next", "medium"))
        other = self.state.activate_agent(
            self.topic.topic_id,
            "codex",
            "gpt-example",
            "high",
            expected_session_id=selected.session_id,
        )
        self.orchestrator.apply_model_selection(
            self.topic,
            "claude",
            "key-one",
            "high",
            self._catalog("claude"),
            expected_session_id=other.session_id,
        )
        returned = self.state.active_session(self.topic.topic_id)
        assert returned is not None
        self.assertEqual(returned.session_id, active.session_id)
        self.assertEqual(returned.generation, active.generation)
        self.assertEqual(returned.provider_session_id, active.provider_session_id)
        self.assertEqual((returned.model, returned.effort), ("gpt-example", "high"))

    def test_unknown_key_and_stale_session_are_rejected_before_mutation(self) -> None:
        old = self.state.activate_agent(self.topic.topic_id, "codex", "gpt-example", "high")
        with self.assertRaises(ModelSelectionError):
            self.orchestrator.apply_model_selection(
                self.topic,
                "codex",
                "unknown-key",
                "high",
                self._catalog(),
                expected_session_id=old.session_id,
            )
        with self.assertRaises(StateError):
            self.orchestrator.apply_model_selection(
                self.topic,
                "codex",
                "key-two",
                "medium",
                self._catalog(),
                expected_session_id="stale-session",
            )
        current = self.state.active_session(self.topic.topic_id)
        assert current is not None
        self.assertEqual(current.session_id, old.session_id)

    def test_local_writer_rejects_model_change(self) -> None:
        active = self.state.activate_agent(self.topic.topic_id, "codex", "gpt-example", "high")
        self.state.set_writer_mode(active.session_id, "local")
        with self.assertRaises(StateError):
            self.orchestrator.apply_model_selection(
                self.topic,
                "codex",
                "key-two",
                "medium",
                self._catalog(),
                expected_session_id=active.session_id,
            )


if __name__ == "__main__":
    unittest.main()
