"""Owner-selected handoff with an ordered project closeout (ADR 0114)."""

from __future__ import annotations

import json
import unittest
from dataclasses import replace
from typing import Any, cast

from hermes_codex_router.final_delivery import deliver_final_part
from hermes_codex_router.hub_config import AgentDefinition
from hermes_codex_router.metadata import format_agent_response
from hermes_codex_router.session_handoff import handoff_binding
from tests import test_session_handoff as fixture


class PairTests(unittest.TestCase):
    set_up_state = fixture.PressTests.setUp

    def setUp(self) -> None:
        # Exercise the writer contract of the preceding release. BridgeTests
        # separately exercise the actual artifact and inherited records.
        from unittest.mock import patch

        from hermes_codex_router import artifact_capabilities

        self.enterContext(patch.object(artifact_capabilities, "PAIRED_HANDOFF_WRITES", True))
        self.set_up_state()

    press = fixture.PressTests.press
    jobs_in = fixture.PressTests.jobs_in
    variant = fixture.PressTests.variant
    variant_message = fixture.PressTests.variant_message
    service: Any
    state: Any
    hub: Any
    topic_id: int
    s1: Any

    def legacy_card(self, suffix: str = ": Проверить | Обновить", *, deliver: bool = True) -> None:
        claude = AgentDefinition(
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
            agents=(*self.service.config.agents, claude),
            dispatch_mode="queue",
            queue_runtime="external",
            outbox_runtime="external",
            external_worker_agent_ids=("codex", "claude"),
        )
        self.s2 = self.state.ensure_satellite(self.topic_id, "claude", "claude-example", "high")
        self.source, _ = self.state.enqueue_provider_job(
            idempotency_key="fixture-source",
            chat_id=fixture.CHAT,
            message_id=10,
            topic_id=self.topic_id,
            agent_id="claude",
            session_id=self.s2.session_id,
            session_generation=self.s2.generation,
            model=self.s2.model,
            effort=self.s2.effort,
            payload_text="Source request",
        )
        self.provider = fixture.HubBot()
        self.provider.next_id = 100
        self.complete("claude", f"Visible notes.\n[[handoff{suffix}]]", deliver=deliver)
        if not deliver:
            return
        self.card_id = self.hub.next_id
        self.keys = (self.hub.markups[-1] or {})["inline_keyboard"] if any(self.hub.markups) else []
        self.assertIn("Visible notes.", self.provider.sent[0][-1])

    def card(self, suffix: str = ": Проверить | Обновить") -> None:
        self.legacy_card(suffix)
        self.assertEqual(len(self.keys), 2)
        self.assertIn("Codex", self.keys[0][0]["text"])
        self.assertIn("Claude", self.keys[1][0]["text"])
        self.assertIn("заверш", self.hub.sent[-1][-1].lower())

    def complete(self, agent: str, answer: str, *, deliver: bool = True) -> Any:
        job = self.state.lease_provider_job(agent, "fixture-worker")
        self.assertIsNotNone(job)
        self.state.mark_provider_job_executing(job.job_id, job.lease_token)
        self.state.commit_provider_result(
            job.job_id,
            job.lease_token,
            visible_response=answer,
            sender_agent_id=agent,
            telegram_html=format_agent_response(answer, {"Agent": agent}),
        )
        if deliver:
            self.deliver(agent)
        return job

    def deliver(self, agent: str) -> None:
        while (outbox := self.state.lease_telegram_outbox(agent, "fixture-sender")) is not None:
            deliver_final_part(
                self.state.delivery,
                cast(Any, self.provider),
                outbox,
                state_path=self.service.config.state_path,
                choice_telegram=self.hub,
            )

    def click(self, row: int, *, first: bool = False, **kwargs: Any) -> None:
        keys = (
            self.keys
            if first
            else json.loads(self.hub.calls[-1][1]["reply_markup"])["inline_keyboard"]
        )
        data = keys[row][0]["callback_data"]
        self.assertLessEqual(len(data.encode()), 64)
        self.press(self.card_id, data, callback_id=f"press-{len(self.hub.callbacks)}", **kwargs)

    def cycle(self) -> None:
        from hermes_codex_router.paired_handoff_controller import settle_closeouts

        settle_closeouts(self.service)

    def count(self) -> int:
        return int(
            self.state._connection.execute("SELECT COUNT(*) FROM provider_jobs").fetchone()[0]
        )

    def check_success(self, agent: str, choice: str) -> None:
        self.cycle()
        self.cycle()
        active = self.state.active_session(self.topic_id)
        self.assertEqual(active.agent_id, agent)
        self.assertEqual(self.state.get_topic(self.topic_id).active_agent_id, agent)
        for prior in (self.s1, self.s2):
            self.assertEqual(self.state.get_session(prior.session_id).status, "archived")
        self.assertEqual(self.count(), 3)
        jobs = self.jobs_in(active.session_id)
        self.assertEqual(len(jobs), 1)
        self.assertIn("Visible notes.", jobs[0][1])
        self.assertIn(choice, jobs[0][1])
        self.assertNotIn("[[handoff", jobs[0][1])
        self.assertNotIn("Saved files", jobs[0][1])
        self.click(1, first=True)
        self.assertEqual(self.count(), 3)

    def test_primary_after_report_delivery_exactly_once(self) -> None:
        self.card()
        self.click(0, first=True)
        self.assertEqual(self.count(), 1)
        self.click(1)
        self.assertEqual(self.count(), 2)
        self.assertEqual(self.state.active_session(self.topic_id).session_id, self.s1.session_id)
        self.click(1, first=True)
        job = self.complete("claude", "Saved files.\nЗавершение подтверждаю.", deliver=False)
        self.assertEqual(job.session_id, self.s2.session_id)
        self.assertNotIn("Visible notes.", job.payload_text)
        self.assertIn("правилам проекта", job.payload_text)
        self.cycle()
        self.assertEqual(self.count(), 2)
        self.deliver("claude")
        self.check_success("codex", "Проверить")

    def test_author_custom_wait_no_leak_to_other_agent(self) -> None:
        self.card()
        self.click(1, first=True)
        self.click(-1)
        self.assertEqual(self.count(), 1)
        message = self.variant_message("Do this\nverbatim!")
        self.assertTrue(self.variant(message))
        self.assertEqual(self.count(), 2)
        job = self.complete("codex", "Saved files.\nЗавершение подтверждаю.")
        self.assertNotIn("verbatim", job.payload_text)
        self.check_success("claude", message.text)

    def test_no_options_press_chooses_peer_without_an_extra_step(self) -> None:
        self.card("")
        self.click(1, first=True)
        self.complete("codex", "Saved files.\nЗавершение подтверждаю.")
        self.check_success("claude", "Visible notes.")

    def test_unconfirmed_or_recursive_report_is_a_stop(self) -> None:
        self.card("")
        self.click(0, first=True)
        self.complete("claude", "Blocked.\n[[handoff]]")
        self.cycle()
        self.assertEqual(self.count(), 2)
        self.assertEqual(len(self.hub.sent), 1)
        self.assertEqual(self.state.active_session(self.topic_id).session_id, self.s1.session_id)
        self.assertEqual(self.state.get_session(self.s2.session_id).status, "satellite")
        self.assertIn("не подтвержден", str(self.hub.calls[-1]).lower())

    def test_unauthorized_and_legacy_data_cannot_start_closeout(self) -> None:
        self.card("")
        self.click(1, first=True, sender=999)
        self.click(1, first=True, bot=998)
        self.press(self.card_id, f"ho:0:{handoff_binding(self.source.job_id)}", callback_id="old")
        self.assertEqual(self.count(), 1)
        self.assertEqual(self.hub.calls, [])

    def test_change_after_choice_refuses(self) -> None:
        self.card()
        self.click(0, first=True)
        self.state.new_active_session(self.topic_id)
        self.click(1)
        self.assertEqual(self.count(), 1)
        self.assertIn("измен", str(self.hub.calls[-1]).lower())

    def restart(self) -> None:
        self.state.close()
        self.state = self.service.state = fixture.HubState.open(
            self.service.config.state_path, codex_permission_profile=None
        )
        self.addCleanup(self.state.close)

    def test_restart_before_and_after_report_no_duplicate(self) -> None:
        self.card()
        self.click(1, first=True)
        self.restart()
        self.click(2)
        self.restart()
        self.cycle()
        self.assertEqual(self.count(), 2)
        self.complete("codex", "Saved files.\nЗавершение подтверждаю.")
        self.restart()
        self.check_success("claude", "Обновить")
        self.restart()
        self.cycle()
        self.assertEqual(self.count(), 3)

    def test_failure_is_not_success(self) -> None:
        self.card("")
        self.click(1, first=True)
        job = self.state.lease_provider_job("codex", "worker")
        self.state.mark_provider_job_executing(job.job_id, job.lease_token)
        self.state.fail_provider_job(
            job.job_id, job.lease_token, error_class="provider", error_code="fixture"
        )
        self.cycle()
        self.assertIn("прервано", self.hub.calls[-1][1]["text"])
        self.assertEqual(self.count(), 2)
        self.assertEqual(self.state.active_session(self.topic_id).session_id, self.s1.session_id)

    def test_unknown_execution_never_starts_or_replays(self) -> None:
        self.card("")
        self.click(0, first=True)
        job = self.state.lease_provider_job("claude", "worker")
        self.state.mark_provider_job_executing(job.job_id, job.lease_token)
        self.state.mark_provider_job_indeterminate(
            job.job_id, job.lease_token, error_code="fixture"
        )
        self.cycle()
        self.restart()
        self.cycle()
        self.click(0, first=True)
        self.assertIn("неизвестен", self.hub.calls[-1][1]["text"])
        self.assertEqual(self.count(), 2)
        self.assertEqual(self.state.get_session(self.s2.session_id).status, "satellite")

    def test_other_input_in_primary_after_closeout_is_not_a_successor(self) -> None:
        self.card("")
        self.click(0, first=True)
        self.complete("claude", "Saved files.\nЗавершение подтверждаю.")
        self.state.enqueue_provider_job(
            idempotency_key="new",
            chat_id=fixture.CHAT,
            message_id=888,
            topic_id=self.topic_id,
            agent_id="codex",
            session_id=self.s1.session_id,
            session_generation=self.s1.generation,
            model=self.s1.model,
            effort=self.s1.effort,
            payload_text="Later input",
        )
        self.cycle()
        self.assertEqual(self.state.active_session(self.topic_id).session_id, self.s1.session_id)
        self.assertIn("новая работа", self.hub.calls[-1][1]["text"])
        self.assertEqual(self.jobs_in(self.s1.session_id), [(888, "Later input")])

    def test_unrelated_agent_is_untouched(self) -> None:
        third = self.state.ensure_satellite(self.topic_id, "third", "offline", "low")
        self.card("")
        self.click(0, first=True)
        self.complete("claude", "Saved files.\nЗавершение подтверждаю.")
        self.check_success("codex", "Visible notes.")
        self.assertEqual(self.state.get_session(third.session_id), third)

    def test_temporary_writer_and_lost_callback_answer(self) -> None:
        from unittest.mock import patch

        from hermes_codex_router.telegram import TelegramError

        self.card("")
        db = self.state._connection
        db.execute(
            "UPDATE agent_sessions SET writer_mode='local' WHERE session_id=?",
            (self.s2.session_id,),
        )
        self.click(1, first=True)
        self.assertIn("терминал", self.hub.sent[-1][-1])
        self.assertEqual(self.count(), 1)
        db.execute(
            "UPDATE agent_sessions SET writer_mode='telegram' WHERE session_id=?",
            (self.s2.session_id,),
        )
        with patch.object(self.hub, "answer_callback", side_effect=TelegramError("lost")):
            self.click(1, first=True)
        self.click(1, first=True)
        self.assertEqual(self.count(), 2)

    def test_disabled_after_report_does_not_start_after_reenable(self) -> None:
        self.card("")
        self.click(1, first=True)
        self.complete("codex", "Saved files.\nЗавершение подтверждаю.")
        self.service.config = replace(self.service.config, session_handoff=False)
        self.cycle()
        self.service.config = replace(self.service.config, session_handoff=True)
        self.cycle()
        self.assertEqual(self.count(), 2)
        self.assertEqual(self.state.get_session(self.s2.session_id).status, "satellite")

    def test_admission_failure_rolls_back_both_archives(self) -> None:
        from unittest.mock import patch

        from hermes_codex_router.state_errors import StateError

        self.card("")
        self.click(1, first=True)
        self.complete("codex", "Saved files.\nЗавершение подтверждаю.")
        with patch(
            "hermes_codex_router.provider_admission_state.ProviderAdmissionState.admit_in_transaction",
            side_effect=StateError("fixture"),
        ):
            self.cycle()
        self.cycle()
        self.assertEqual(self.state.get_session(self.s1.session_id).status, "active")
        self.assertEqual(self.state.get_session(self.s2.session_id).status, "satellite")
        self.assertEqual(self.count(), 2)

    def test_switch_away_and_back_stales_offer(self) -> None:
        self.card("")
        self.state.activate_agent(self.topic_id, "claude", self.s2.model, self.s2.effort)
        self.state.activate_agent(self.topic_id, "codex", self.s1.model, self.s1.effort)
        self.click(0, first=True)
        self.assertEqual(self.count(), 1)
        self.assertIn("измен", self.hub.calls[-1][1]["text"])

    def test_old_satellite_control_has_no_new_authority(self) -> None:
        from unittest.mock import patch

        # Generate an actual legacy outbox, not a forged callback on a pair card.
        with patch("hermes_codex_router.state_delivery.snapshot", return_value=None):
            self.legacy_card()
        key = f"ho:0:{handoff_binding(self.source.job_id)}"
        self.press(self.card_id, key)
        self.assertIn("не основной агент", self.hub.sent[-1][-1])
        self.assertEqual(self.count(), 1)
        self.press(self.card_id, key, callback_id="again")
        self.assertEqual(len(self.hub.sent), 2)
        self.assertEqual(self.count(), 1)

    def test_unverified_closeout_receipt_not_enough(self) -> None:
        from unittest.mock import patch

        from hermes_codex_router.delivery_receipts import DeliveryReceipts

        self.card("")
        self.click(1, first=True)
        self.complete("codex", "Saved files.\nЗавершение подтверждаю.")
        with patch.object(
            DeliveryReceipts, "terminal_outbox_is_receipt_verified", side_effect=[True, False]
        ):
            self.cycle()
        self.cycle()
        self.assertEqual(self.count(), 2)
        self.assertEqual(self.state.get_session(self.s1.session_id).status, "active")

    def test_inserted_final_action_cannot_skip_recipient(self) -> None:
        self.card()
        key = self.keys[0][0]["callback_data"][:-1] + "1"
        self.press(self.card_id, key)
        self.assertEqual(self.count(), 1)
        self.click(1, first=True)
        self.press(self.card_id, key, callback_id="opposite")
        self.assertEqual(self.count(), 1)

    def test_custom_stale_does_not_route_to_primary(self) -> None:
        self.card()
        self.click(0, first=True)
        self.click(-1)
        self.state.new_active_session(self.topic_id)
        self.assertTrue(self.variant(self.variant_message("Only the intended successor")))
        self.assertEqual(self.count(), 1)
        self.assertIn("измен", self.hub.sent[-1][-1])

    def test_controller_polls_publish_one_successor_and_its_receipt(self) -> None:
        """Actual Controller tick and durable sender; fictional Telegram and providers."""
        import threading

        service = self.service
        service.ingress_identity = "hub"
        service._publishes_controller_health = True
        service.direct_messages_only = False
        service.supervisor = None
        service._publish_runtime_health = lambda *args, **kwargs: None
        service._start_embedded_queue_consumer = lambda: None
        service._start_controller_outbox_delivery = lambda: None
        self.card("")
        self.click(0, first=True)
        close = self.complete("claude", "Saved files.\nЗавершение подтверждаю.")
        self.restart()
        service._stop = threading.Event()
        polls = 0

        def updates(**kwargs: Any) -> list[Any]:
            nonlocal polls
            polls += 1
            if polls >= 3:
                service._stop.set()
            return []

        self.hub.updates = updates
        service.run_forever()
        self.assertEqual(self.count(), 3)
        first = self.complete("codex", "First result delivered.")
        self.assertEqual(first.session_generation, 2)
        self.assertIsNone(first.provider_session_id)
        self.assertEqual(self.state.get_provider_job(first.job_id).status, "completed")
        for job in (first, close):
            self.assertEqual(self.state.telegram_turn_provenance.identity(job.job_id), "hub")

    def test_lost_report_receipt_does_not_authorize_rotation(self) -> None:
        from unittest.mock import patch

        from hermes_codex_router.telegram import TelegramError

        self.card("")
        self.click(0, first=True)
        self.complete("claude", "Saved files.\nЗавершение подтверждаю.", deliver=False)
        with patch.object(self.provider, "send_html", side_effect=TelegramError("unknown")):
            self.deliver("claude")
        self.cycle()
        self.assertIn("неизвестен", self.hub.calls[-1][1]["text"])
        self.assertEqual(self.state.get_session(self.s1.session_id).status, "active")
        self.assertEqual(self.count(), 2)

    def test_other_owner_text_is_durably_refused_without_spending_wait(self) -> None:
        from hermes_codex_router.custom_choice_wait import pending_card

        self.service.config = replace(self.service.config, owner_user_ids=(42, 43))
        self.card()
        self.click(0, first=True)
        self.click(-1)
        other = replace(self.variant_message("Not the selector"), sender_id=43)
        self.assertTrue(self.variant(other))
        self.assertTrue(self.state.message_already_observed(other.chat_id, other.message_id))
        self.assertIn("не принято", self.hub.sent[-1][-1])
        self.assertEqual(pending_card(self.state, other.chat_id, other.thread_id), self.card_id)
        self.assertEqual(self.count(), 1)
        self.assertTrue(self.variant(self.variant_message("Actual decision", 701)))
        self.assertEqual(self.count(), 2)

    def test_database_failure_during_variant_requires_ingress_redelivery(self) -> None:
        import sqlite3
        from unittest.mock import patch

        from hermes_codex_router.custom_choice_wait import pending_card
        from hermes_codex_router.service import QueueAcceptanceError

        self.card()
        self.click(1, first=True)
        self.click(-1)
        msg = self.variant_message("Retry exactly once")
        with patch(
            "hermes_codex_router.provider_admission_state.ProviderAdmissionState.admit_in_transaction",
            side_effect=sqlite3.OperationalError("busy"),
        ):
            with self.assertRaises(QueueAcceptanceError):
                self.variant(msg)
        self.assertFalse(self.state.message_already_observed(msg.chat_id, msg.message_id))
        self.assertEqual(pending_card(self.state, msg.chat_id, msg.thread_id), self.card_id)
        self.assertEqual(self.count(), 1)
        self.assertTrue(self.variant(msg))
        self.assertEqual(self.count(), 2)

    def test_lost_commit_reply_keeps_one_closeout(self) -> None:
        import sqlite3
        from contextlib import contextmanager
        from unittest.mock import patch

        from hermes_codex_router.service import QueueAcceptanceError

        self.card()
        self.click(1, first=True)
        self.click(-1)
        msg = self.variant_message("Lost commit reply")
        original = self.state._immediate_transaction

        @contextmanager
        def ambiguous():
            with original():
                yield
            raise sqlite3.OperationalError("commit reply lost")

        with patch.object(self.state, "_immediate_transaction", ambiguous):
            with self.assertRaises(QueueAcceptanceError):
                self.variant(msg)
        self.restart()
        self.assertTrue(self.state.message_already_observed(msg.chat_id, msg.message_id))
        self.assertIsNone(self.variant(msg))
        self.assertEqual(self.count(), 2)
        self.complete("codex", "Saved files.\nЗавершение подтверждаю.")
        self.check_success("claude", msg.text)

    def test_stale_variant_refusal_is_atomic_across_restart(self) -> None:
        from hermes_codex_router.custom_choice_wait import pending_card
        from hermes_codex_router.service import QueueAcceptanceError

        self.card()
        self.click(1, first=True)
        self.click(-1)
        self.state.new_active_session(self.topic_id)
        msg = self.variant_message("Only for the chosen agent")
        for table in ("observed_messages", "observed_callbacks"):
            with self.subTest(failed_write=table):
                self.state._connection.execute(
                    f"CREATE TEMP TRIGGER fail_write BEFORE INSERT ON {table} "
                    "BEGIN SELECT RAISE(ABORT, 'injected failure'); END"
                )
                with self.assertRaises(QueueAcceptanceError):
                    self.variant(msg)
                self.restart()  # Drops the temporary trigger, keeps committed records.
                self.assertFalse(self.state.message_already_observed(msg.chat_id, msg.message_id))
                self.assertEqual(pending_card(self.state, msg.chat_id, msg.thread_id), self.card_id)
        self.assertTrue(self.variant(msg))
        self.assertTrue(self.state.message_already_observed(msg.chat_id, msg.message_id))
        self.assertIsNone(pending_card(self.state, msg.chat_id, msg.thread_id))
        self.assertIn("измен", self.hub.sent[-1][-1])
        self.assertEqual(self.count(), 1)
