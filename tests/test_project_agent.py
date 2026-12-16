"""Project choice, isolated topic histories and one-job transfer through real controls."""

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
        self.saved = self.state.activate_agent(self.other, "codex", "example", "high")

    def switch(self) -> None:
        self.state.activate_agent(
            self.topic_id, "claude", "example", "high", expected_session_id=self.s1.session_id
        )

    def test_switch_applies_to_sibling_and_new_topics_without_copying_threads(self):
        self.switch()
        self.assertNotEqual(self.state.get_session(self.saved.session_id).status, "active")
        from tests.test_service_integration import update

        for i, thread in enumerate((88, 89)):
            incoming = update(83 + i, "hello", chat_id=fixture.CHAT, thread_id=thread)
            self.assertTrue(self.service.handle_update(incoming))
            topic = self.state.find_topic(fixture.CHAT, thread)
            active = self.state.active_session(topic.topic_id)
            self.assertEqual(active.agent_id, "claude")
            self.assertNotEqual(
                active.session_id, self.state.active_session(self.topic_id).session_id
            )
            self.assertEqual(
                self.state.provider_jobs_for_topic(topic.topic_id)[0].session_id, active.session_id
            )

    def test_sibling_work_blocks_switch_without_retargeting(self):
        job, _ = self.state.enqueue_provider_job(
            idempotency_key="other",
            chat_id=fixture.CHAT,
            message_id=41,
            topic_id=self.other,
            agent_id="codex",
            session_id=self.saved.session_id,
            session_generation=self.saved.generation,
            model="example",
            effort="high",
            payload_text="pending",
        )
        with self.assertRaises(StateError):
            self.switch()
        self.assertEqual(self.state.get_provider_job(job.job_id).session_id, self.saved.session_id)
        self.assertEqual(self.state.active_session(self.topic_id), self.s1)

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
        self.assertTrue(action.startswith("ho:agents:"))
        self.assertTrue(self.press(mid, action))
        self.assertEqual(self.state.active_session(self.topic_id).session_id, self.s1.session_id)
        keys = json.loads(self.hub.calls[-1][1]["reply_markup"])["inline_keyboard"]
        return mid, next(row[0]["callback_data"] for row in keys if "Claude" in row[0]["text"])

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
        self.assertNotEqual(self.state.get_session(self.saved.session_id).status, "active")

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
        self.assertIn("во всех темах проекта", prompt)
        self.assertIn("только резюме этой темы", prompt)
        rows = json.loads(self.hub.calls[-1][1]["reply_markup"])["inline_keyboard"]
        self.press(mid, rows[-1][0]["callback_data"], callback_id="back")
        self.assertEqual(len(self.hub.sent), 1)
        self.assertEqual(
            [(method, params["message_id"]) for method, params in self.hub.calls],
            [("editMessageReplyMarkup", mid)] * 2,
        )
        self.assertEqual(json.loads(self.hub.calls[-1][1]["reply_markup"]), self.hub.markups[0])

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

    def test_open_wait_in_a_sibling_survives_refused_switch(self):
        from hermes_codex_router.custom_choice_wait import open_wait, pending_card

        open_wait(self.state, fixture.CHAT, 88, 44, observer="hub")
        with self.assertRaises(StateError):
            self.switch()
        self.assertEqual(pending_card(self.state, fixture.CHAT, 88), 44)
        self.assertEqual(self.state.active_session(self.other), self.saved)

    def test_mixed_upgrade_requires_an_explicit_project_selection(self):
        from tests.test_service_integration import update

        self.state.activate_agent(self.other, "claude", "old", "high")

        def send(n, text):
            return self.service.handle_update(
                update(n, text, chat_id=fixture.CHAT, thread_id=fixture.THREAD)
            )

        self.assertTrue(send(91, "do not guess"))
        self.assertFalse(self.state.provider_jobs_for_topic(self.topic_id))
        self.assertIn("/agent", self.hub.sent[-1][2])
        self.assertTrue(send(92, "/agent codex"))
        self.assertEqual(self.state.active_session(self.other).session_id, self.saved.session_id)

    def test_old_snapshot_cannot_admit_new_group_work_after_a_switch(self):
        self.switch()
        with self.assertRaises(StateError):
            self.state.enqueue_provider_job(
                idempotency_key="race",
                chat_id=fixture.CHAT,
                message_id=88,
                topic_id=self.other,
                agent_id="codex",
                session_id=self.saved.session_id,
                session_generation=self.saved.generation,
                model=self.saved.model,
                effort=self.saved.effort,
                payload_text="never send",
                telegram_ingress_identity="hub",
            )
        self.assertFalse(self.state.provider_jobs_for_topic(self.other))

    def test_inline_dispatches_share_one_project_slot(self):
        self.state.start_dispatch(
            chat_id=fixture.CHAT, message_id=19, topic_id=self.other, agent_id="codex"
        )
        with self.assertRaises(StateError):
            self.state.start_dispatch(
                chat_id=fixture.CHAT, message_id=20, topic_id=self.topic_id, agent_id="codex"
            )

    def test_topic_scoped_user_cannot_change_project_by_command_or_button(self):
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
        self.press(self.hub.next_id, token, sender=42, callback_id="owner")
        self.assertEqual(self.state.active_session(self.other).agent_id, "claude")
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

    def test_unstamped_old_effort_button_cannot_switch_project(self):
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
