"""Topic choice, isolated topic histories and one-job transfer through real controls."""

from __future__ import annotations

import json
import unittest
from dataclasses import replace
from typing import Any
from unittest.mock import patch

from hermes_codex_router.hub_config import AgentDefinition
from hermes_codex_router.state import StateError
from tests import test_session_handoff as fixture


class ProjectAgentTests(unittest.TestCase):
    press = fixture.PressTests.press
    answer = fixture.PressTests.answer
    jobs_in = fixture.PressTests.jobs_in
    state: Any
    service: Any
    s1: Any
    topic_id: int
    hub: Any

    def setUp(self) -> None:
        fixture.PressTests.setUp(self)  # type: ignore[arg-type]
        agent = AgentDefinition(
            "claude",
            "Claude",
            "example_claude_bot",
            "claude",
            None,
            True,
            False,
            "claude-example",
            "high",
        )
        self.service.config = replace(
            self.service.config,
            agents=(*self.service.config.agents, agent),
            dispatch_mode="queue",
            queue_runtime="external",
            outbox_runtime="external",
            external_worker_agent_ids=("codex", "claude"),
        )
        self.service.usernames["claude"] = agent.telegram_username
        self.other = self.state.observe_topic(
            project_id="project", chat_id=fixture.CHAT, thread_id=88, title="Other"
        ).topic_id
        self.saved = self.state.activate_agent(self.other, "codex", "example", "low")

    def switch(self) -> None:
        self.state.activate_agent(
            self.topic_id, "claude", "example", "high", expected_session_id=self.s1.session_id
        )

    def send(self, n, text, thread=fixture.THREAD, *, reply=False):
        from tests.test_service_integration import update

        incoming = update(n, text, chat_id=fixture.CHAT, thread_id=thread)
        if reply:
            message = incoming["message"]
            assert isinstance(message, dict)
            message["reply_to_message"] = {
                "message_id": 51,
                "text": "earlier answer",
                "from": {"id": 999, "is_bot": True, "username": "project_codex_bot"},
            }
        self.assertTrue(self.service.handle_update(incoming))

    def test_command_reply_and_new_topic_do_not_inherit_another_selection(self):
        self.send(82, "/agent claude")
        self.assertEqual(self.state.active_session(self.other), self.saved)
        self.send(83, "continue here", reply=True)
        self.send(84, "continue there", 88)
        self.send(85, "start here", 89)
        (first,) = self.state.provider_jobs_for_topic(self.topic_id)
        (other,) = self.state.provider_jobs_for_topic(self.other)
        (fresh,) = self.state.provider_jobs_for_topic(
            self.state.find_topic(fixture.CHAT, 89).topic_id
        )
        self.assertEqual(
            (first.agent_id, first.model, first.effort), ("claude", "claude-example", "high")
        )
        self.assertIn("earlier answer", first.payload_text)
        self.assertNotIn("earlier answer", other.payload_text)
        self.assertEqual(
            (other.session_id, other.model, other.effort), (self.saved.session_id, "example", "low")
        )
        self.assertEqual(fresh.agent_id, "codex")
        self.assertNotIn(fresh.session_id, {self.s1.session_id, self.saved.session_id})
        self.assertIsNotNone(self.state.lease_provider_job("claude", "first-worker"))
        self.assertIsNone(self.state.lease_provider_job("codex", "other-worker"))

    def test_only_selected_topic_resumes_its_saved_session_and_settings(self):
        self.send(82, "/agent claude")
        self.send(83, "/agent codex")
        self.assertEqual(self.state.active_session(self.topic_id), self.s1)
        self.assertEqual(self.state.active_session(self.other), self.saved)
        self.assertIsNone(self.state.retained_session(self.other, "claude"))

    def test_sibling_work_is_not_retargeted_and_does_not_block_local_selection(self):
        job, _ = self.state.enqueue_provider_job(
            idempotency_key="other",
            chat_id=fixture.CHAT,
            message_id=41,
            topic_id=self.other,
            agent_id="codex",
            session_id=self.saved.session_id,
            session_generation=self.saved.generation,
            model=self.saved.model,
            effort=self.saved.effort,
            payload_text="pending",
        )
        self.switch()
        self.assertEqual(self.state.get_provider_job(job.job_id).session_id, self.saved.session_id)
        self.assertEqual(self.state.active_session(self.topic_id).agent_id, "claude")
        self.assertEqual(self.state.active_session(self.other), self.saved)

    def test_another_project_is_unchanged(self):
        third = self.state.observe_topic(
            project_id="another", chat_id=fixture.CHAT - 1, thread_id=1, title="Separate"
        )
        saved = self.state.activate_agent(third.topic_id, "codex", "example", "high")
        self.switch()
        self.assertEqual(self.state.active_session(third.topic_id), saved)

    def offer(self):
        _, mid = self.answer("Visible notes.\n[[handoff]]")
        action = self.hub.markups[-1]["inline_keyboard"][-1][0]["callback_data"]
        self.assertTrue(action.startswith("ho:topic-agents:"))
        self.assertTrue(self.press(mid, action))
        self.assertEqual(self.state.active_session(self.topic_id).session_id, self.s1.session_id)
        keys = json.loads(self.hub.calls[-1][1]["reply_markup"])["inline_keyboard"]
        return mid, next(row[0]["callback_data"] for row in keys if "Claude" in row[0]["text"])

    def test_handoff_suggests_topic_then_project_and_rechecks_catalog_before_commit(self):
        from datetime import datetime, timezone

        from hermes_codex_router.provider_catalog_cache import CachedProviderModel, CatalogSnapshot

        self.state.ensure_satellite(self.topic_id, "claude", "topic-model", "low")
        self.state.activate_agent(self.other, "claude", "project-model", "high")
        snapshot = CatalogSnapshot(
            "claude",
            tuple(
                CachedProviderModel(m, m, (e,), str(i))
                for i, (m, e) in enumerate(
                    (("topic-model", "low"), ("project-model", "high"), ("claude-example", "high"))
                )
            ),
            datetime.now(timezone.utc),
            "route",
            None,
        )

        def buttons():
            return [
                b
                for row in json.loads(self.hub.calls[-1][1]["reply_markup"])["inline_keyboard"]
                for b in row
            ]

        with (
            patch.object(self.service, "_cached_provider_catalog", return_value=snapshot) as read,
            patch(
                "hermes_codex_router.provider_catalog_cache.ProviderCatalogCache.is_stale",
                return_value=False,
            ),
        ):
            mid, choose = self.offer()
            self.assertIn("topic-model", buttons()[0]["text"])
            self.press(mid, choose, callback_id="review")
            self.assertIn("Оставить topic-model", buttons()[0]["text"])
            self.assertEqual(self.state.active_session(self.topic_id), self.s1)
            confirm = buttons()[0]["callback_data"]
            self.assertLessEqual(len(confirm.encode()), 64)
            back = buttons()[-1]["callback_data"]
            self.press(mid, back, callback_id="back-to-agent")
            self.assertIn("topic-model", buttons()[0]["text"])
            read.return_value = replace(snapshot, models=snapshot.models[1:])
            self.press(mid, confirm, callback_id="stale")
            self.assertEqual(self.state.active_session(self.topic_id), self.s1)
            self.press(mid, back, callback_id="refresh")
            self.assertIn("project-model", buttons()[0]["text"])
            self.press(mid, buttons()[0]["callback_data"], callback_id="options")
            change = next(b for b in buttons() if "claude-example" in b["text"])
            self.press(mid, change["callback_data"], callback_id="select")
            job = self.state.provider_jobs_for_topic(self.topic_id)[-1]
            self.assertEqual(
                (job.agent_id, job.model, job.effort), ("claude", "claude-example", "high")
            )
            self.assertEqual(len(self.state.provider_jobs_for_topic(self.topic_id)), 2)

    def test_handoff_paging_does_not_let_a_picker_token_start_a_turn(self):
        from datetime import datetime, timezone

        from hermes_codex_router.provider_catalog_cache import CachedProviderModel, CatalogSnapshot

        snapshot = CatalogSnapshot(
            "claude",
            tuple(CachedProviderModel(f"model-{i}", "model", ("high",), str(i)) for i in range(10)),
            datetime.now(timezone.utc),
            "route",
            None,
        )

        def keys():
            return [
                b
                for row in json.loads(self.hub.calls[-1][1]["reply_markup"])["inline_keyboard"]
                for b in row
            ]

        with (
            patch.object(self.service, "_cached_provider_catalog", return_value=snapshot),
            patch(
                "hermes_codex_router.provider_catalog_cache.ProviderCatalogCache.is_stale",
                return_value=False,
            ),
        ):
            mid, choose = self.offer()
            self.press(mid, choose.replace("ho:models:", "ho:use:") + ":9", callback_id="forged")
            self.assertEqual(self.state.active_session(self.topic_id), self.s1)
            self.press(mid, choose, callback_id="open")
            self.press(
                mid,
                next(b["callback_data"] for b in keys() if b["text"] == "›"),
                callback_id="page",
            )
            self.assertTrue(all(len(b["callback_data"].encode()) <= 64 for b in keys()))
            self.assertEqual(self.state.active_session(self.topic_id), self.s1)
            self.press(
                mid,
                next(b["callback_data"] for b in keys() if "model-9" in b["text"]),
                callback_id="model",
            )
            self.assertEqual(self.state.active_session(self.topic_id).model, "model-9")

    def test_handoff_keeps_the_previous_effort_in_a_fresh_session(self):
        from datetime import datetime, timezone

        from hermes_codex_router.provider_catalog_cache import CachedProviderModel, CatalogSnapshot

        self.state.ensure_satellite(self.topic_id, "claude", "topic-model", "low")
        snapshot = CatalogSnapshot(
            "claude",
            (
                CachedProviderModel("topic-model", "topic-model", ("low", "high"), "new"),
                CachedProviderModel("claude-example", "default", ("high",), "old"),
            ),
            datetime.now(timezone.utc),
            "route",
            None,
        )
        with (
            patch.object(self.service, "_cached_provider_catalog", return_value=snapshot),
            patch(
                "hermes_codex_router.provider_catalog_cache.ProviderCatalogCache.is_stale",
                return_value=False,
            ),
        ):
            mid, choose = self.offer()
            self.press(mid, choose, callback_id="show")
            keys = json.loads(self.hub.calls[-1][1]["reply_markup"])["inline_keyboard"]
            self.press(mid, keys[0][0]["callback_data"], callback_id="keep")
        target = self.state.active_session(self.topic_id)
        self.assertEqual(
            (target.agent_id, target.model, target.effort), ("claude", "topic-model", "low")
        )

    def test_transfer_is_one_fresh_job_no_closeout_no_second_use(self):
        dormant = self.state.ensure_satellite(self.topic_id, "claude", "old", "low")
        mid, data = self.offer()
        for n in range(2):
            self.press(mid, data, callback_id=f"select-{n}")
        jobs = self.state.provider_jobs_for_topic(self.topic_id)
        self.assertEqual([j.agent_id for j in jobs], ["codex", "claude"])
        self.assertNotEqual(jobs[-1].session_id, dormant.session_id)
        self.assertIn("notes", jobs[-1].payload_text.lower())
        self.assertEqual(self.state.active_session(self.topic_id).session_id, jobs[-1].session_id)
        self.assertEqual(self.state.get_session(self.s1.session_id).status, "archived")
        self.assertEqual(self.state.active_session(self.other), self.saved)
        self.assertFalse(self.state.provider_jobs_for_topic(self.other))

    def test_unsuccessful_transfer_restores_both_topics(self):
        mid, data = self.offer()
        with patch.object(
            self.state.telegram_turn_provenance,
            "record_new_job_in_transaction",
            side_effect=StateError("fixture"),
        ):
            self.press(mid, data, callback_id="fail")
        self.assertEqual(self.state.active_session(self.topic_id).session_id, self.s1.session_id)
        self.assertEqual(self.state.active_session(self.other), self.saved)
        self.assertEqual(len(self.state.provider_jobs_for_topic(self.topic_id)), 1)

    def test_transfer_scope_stays_on_the_card_while_choosing_an_agent(self):
        mid, _ = self.offer()
        # The callback toast expires. The disclosure must stay on the card itself.
        prompt = self.hub.sent[0][2]
        self.assertIn("«Передать»", prompt)
        self.assertIn("только в этой теме", prompt)
        self.assertIn("только резюме этой темы", prompt)
        rows = json.loads(self.hub.calls[-1][1]["reply_markup"])["inline_keyboard"]
        self.press(mid, rows[-1][0]["callback_data"], callback_id="back")
        self.assertEqual(len(self.hub.sent), 1)
        self.assertEqual(
            [(method, params["message_id"]) for method, params in self.hub.calls],
            [("editMessageReplyMarkup", mid)] * 2,
        )
        self.assertEqual(json.loads(self.hub.calls[-1][1]["reply_markup"]), self.hub.markups[0])

    def test_project_reader_cannot_reopen_a_topic_only_picker_after_rollback(self):
        job, mid = self.answer("Visible notes.\n[[handoff]]")
        action = self.hub.markups[-1]["inline_keyboard"][-1][0]["callback_data"]
        self.press(mid, action)
        rows = json.loads(self.hub.calls[-1][1]["reply_markup"])["inline_keyboard"]
        back = rows[-1][0]["callback_data"]
        # The old reader recognizes these two prefixes and rebuilds a project picker.
        for current in (action, back):
            self.assertFalse(current.startswith(("ho:agents:", "ho:back:")))
            self.assertIsNone(fixture.parse_handoff_callback(current))
        for previous in ("ho:agents:", "ho:back:"):
            self.press(mid, previous + fixture.handoff_binding(job), callback_id=previous)
        self.assertEqual(len(self.hub.calls), 1)
        self.assertEqual(self.state.active_session(self.other), self.saved)
        self.assertEqual(self.state.active_session(self.topic_id), self.s1)

    def test_picker_back_and_changed_defaults_never_start_work(self):
        mid, data = self.offer()
        rows = json.loads(self.hub.calls[-1][1]["reply_markup"])["inline_keyboard"]
        self.press(mid, rows[-1][0]["callback_data"], callback_id="back")
        self.assertIn("ho:0:", self.hub.calls[-1][1]["reply_markup"])
        config = self.service.config
        self.service.config = replace(
            config,
            agents=(*config.agents[:-1], replace(config.agents[-1], default_model="changed")),
        )
        self.press(mid, data, callback_id="expired")
        self.assertEqual(self.state.active_session(self.topic_id), self.s1)
        self.assertEqual(len(self.state.provider_jobs_for_topic(self.topic_id)), 1)

    def test_open_wait_in_a_sibling_survives_successful_switch(self):
        from hermes_codex_router.custom_choice_wait import open_wait, pending_card

        open_wait(self.state, fixture.CHAT, 88, 44, observer="hub")
        self.switch()
        self.assertEqual(pending_card(self.state, fixture.CHAT, 88), 44)
        self.assertEqual(self.state.active_session(self.other), self.saved)

    def test_typed_handoff_still_continues_after_another_topic_switches(self):
        job, mid = self.answer("Useful notes.\n[[handoff: One]]")
        self.press(mid, f"ho:2:{fixture.handoff_binding(job)}")
        self.send(680, "/agent claude", 88)
        self.assertEqual(self.state.active_session(self.other).agent_id, "claude")
        self.send(681, "my typed choice")
        result = self.state.provider_jobs_for_topic(self.topic_id)[-1]
        self.assertNotEqual(result.session_id, self.s1.session_id)
        self.assertEqual(result.agent_id, "codex")
        self.assertIn("my typed choice", result.payload_text)
        self.assertIn("Useful notes.", result.payload_text)
        self.assertFalse(self.state.provider_jobs_for_topic(self.other))

    def test_mixed_selections_survive_reopen_and_do_not_block_handoff(self):
        from hermes_codex_router.state import HubState

        peer = self.state.activate_agent(self.other, "claude", "other-model", "low")
        self.state.close()
        self.state = self.service.state = HubState.open(
            self.service.config.state_path, codex_permission_profile=None
        )
        self.addCleanup(self.state.close)
        mid, data = self.offer()
        self.press(mid, data, callback_id="local-only")
        self.assertEqual(self.state.active_session(self.other), peer)
        target = self.state.active_session(self.topic_id)
        self.assertEqual(
            (target.agent_id, target.model, target.effort), ("claude", "claude-example", "high")
        )
        self.assertNotEqual(target.session_id, peer.session_id)

    def test_old_snapshot_cannot_admit_new_group_work_after_a_switch(self):
        self.switch()
        with self.assertRaises(StateError):
            self.state.enqueue_provider_job(
                idempotency_key="race",
                chat_id=fixture.CHAT,
                message_id=88,
                topic_id=self.topic_id,
                agent_id="codex",
                session_id=self.s1.session_id,
                session_generation=self.s1.generation,
                model=self.s1.model,
                effort=self.s1.effort,
                payload_text="never send",
                telegram_ingress_identity="hub",
            )
        self.assertFalse(self.state.provider_jobs_for_topic(self.topic_id))

    def test_inline_dispatches_share_one_project_slot(self):
        self.state.start_dispatch(
            chat_id=fixture.CHAT, message_id=19, topic_id=self.other, agent_id="codex"
        )
        with self.assertRaises(StateError):
            self.state.start_dispatch(
                chat_id=fixture.CHAT, message_id=20, topic_id=self.topic_id, agent_id="codex"
            )

    def test_topic_scoped_user_cannot_change_recipient_by_command_or_button(self):
        from hermes_codex_router.hub_config import AcceptanceActor
        from tests.test_service_integration import update

        self.service.config = replace(
            self.service.config,
            acceptance_actors=(AcceptanceActor(49, fixture.CHAT, fixture.THREAD),),
        )
        self.service.handle_update(
            update(71, "/agent", chat_id=fixture.CHAT, thread_id=fixture.THREAD)
        )
        token = next(
            button["callback_data"]
            for row in self.hub.markups[-1]["inline_keyboard"]
            for button in row
            if button["text"] == "Claude"
        )
        self.press(self.hub.next_id, token, sender=49, callback_id="scoped")
        self.assertEqual(self.state.active_session(self.other), self.saved)
        self.service.handle_update(
            update(
                72, "/agent claude", chat_id=fixture.CHAT, thread_id=fixture.THREAD, sender_id=49
            )
        )
        self.assertEqual(self.state.active_session(self.other), self.saved)
        self.assertEqual(self.state.active_session(self.topic_id), self.s1)
        self.press(self.hub.next_id, token, sender=42, callback_id="owner")
        self.assertEqual(self.state.active_session(self.topic_id).agent_id, "claude")
        self.assertEqual(self.state.active_session(self.other), self.saved)
        self.assertFalse(self.state.provider_jobs_for_topic(self.topic_id))

    def test_picker_cannot_transfer_without_complete_source_receipt(self):
        mid, data = self.offer()
        with self.state._connection:
            self.state._connection.execute(
                "UPDATE telegram_outbox_parts SET receipt_validation_version=0 WHERE part_index=1"
            )
        self.press(mid, data, callback_id="damaged")
        self.assertEqual(self.state.active_session(self.topic_id), self.s1)
        self.assertEqual(len(self.state.provider_jobs_for_topic(self.topic_id)), 1)

    def test_unstamped_old_effort_button_cannot_switch_topic(self):
        from hermes_codex_router.session_controls import bind_controls, validate_control

        action = "use:claude:fixture:high"
        with self.assertRaises(StateError):
            validate_control(self.state, self.topic_id, action)
        encoded = bind_controls(self.state, self.topic_id, [("High", action)])[0][1]
        self.assertEqual(
            validate_control(self.state, self.topic_id, encoded), (action, self.s1.session_id)
        )
        self.switch()
        with self.assertRaises(StateError):
            validate_control(self.state, self.topic_id, encoded)

    def test_model_picker_switch_preserves_sibling_settings_and_controls(self):
        from datetime import datetime, timezone

        from hermes_codex_router.session_controls import bind_controls, validate_control

        old = bind_controls(self.state, self.other, [("Claude", "agent:claude")])[0][1]
        action = bind_controls(self.state, self.topic_id, [("Medium", "use:claude:next:medium")])[
            0
        ][1]
        catalog = fixture.CatalogSnapshot(
            "claude",
            (fixture.CachedProviderModel("new-example", "Next", ("medium",), "next"),),
            datetime.now(timezone.utc),
            None,
            None,
        )
        with patch.object(self.service, "_cached_provider_catalog", return_value=catalog):
            self.press(800, action, callback_id="choose-model")
        active = self.state.active_session(self.topic_id)
        self.assertEqual(
            (active.agent_id, active.model, active.effort), ("claude", "new-example", "medium")
        )
        self.assertEqual(self.state.active_session(self.other), self.saved)
        self.assertEqual(
            validate_control(self.state, self.other, old), ("agent:claude", self.saved.session_id)
        )
        with self.assertRaises(StateError):
            validate_control(self.state, self.topic_id, old)
        self.assertFalse(self.state.provider_jobs_for_topic(self.topic_id))

    def test_project_scope_button_is_stale_even_when_the_session_matches(self):
        import hashlib

        from hermes_codex_router.session_controls import validate_control

        stamp = hashlib.sha256(f"{self.topic_id}:{self.s1.session_id}".encode()).hexdigest()[:16]
        with self.assertRaises(StateError):
            validate_control(self.state, self.topic_id, f"agent:claude~{stamp}")

    def test_delivered_closeout_only_fences_its_own_topic(self):
        job, _ = self.answer("Done.")
        with self.state._connection:
            self.state._connection.execute(
                "INSERT INTO runtime_checkpoints VALUES (?,1,'now')", ("handoff-close:" + job,)
            )
        self.state.activate_agent(
            self.other, "claude", "example", "medium", expected_session_id=self.saved.session_id
        )
        with self.assertRaisesRegex(StateError, "передачу"):
            self.switch()

    def test_expired_unstarted_lease_does_not_block_inline_writer(self):
        self.state.enqueue_provider_job(
            idempotency_key="expired",
            chat_id=fixture.CHAT,
            message_id=52,
            topic_id=self.other,
            agent_id="codex",
            session_id=self.saved.session_id,
            session_generation=self.saved.generation,
            model=self.saved.model,
            effort=self.saved.effort,
            payload_text="waiting",
        )
        leased = self.state.lease_provider_job("codex", "expired-worker")
        self.assertIsNotNone(leased)
        with self.state._connection:
            self.state._connection.execute(
                "UPDATE provider_jobs SET lease_expires_at='2000-01-01T00:00:00+00:00' WHERE job_id=?",
                (leased.job_id,),
            )
        self.state.start_dispatch(
            chat_id=fixture.CHAT, message_id=53, topic_id=self.topic_id, agent_id="codex"
        )
        self.assertIsNone(self.state.lease_provider_job("codex", "next-worker"))
