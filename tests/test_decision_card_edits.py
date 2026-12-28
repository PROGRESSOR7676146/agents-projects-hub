"""A Telegram edit can be visible even when its acknowledgement never arrives."""

import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from hermes_codex_router.decision_cards import deliver_card
from hermes_codex_router.telegram import TelegramError, TopicCallback
from tests import test_uncertain_decision as fixtures


class CardEditTests(unittest.TestCase):
    def setUp(self):
        self.f = f = fixtures.CallbackHandlerTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        self.enterContext(fixtures.enabled())
        self.state = f.state
        self.service = f.service()
        self.bot = self.service.telegram
        self.now = datetime.now(timezone.utc)

    def prompt(self):
        self.job = self.f.uncertain(70)
        self.snapshot = self.f.deliver_prompt(self.job.job_id)

    def edit(self, seconds=0, **kwargs):
        return deliver_card(
            self.state, self.bot, now=self.now + timedelta(seconds=seconds), **kwargs
        )

    def set_session(self, status="active", writer="telegram"):
        with self.state._connection:
            self.state._connection.execute(
                "UPDATE agent_sessions SET status=?,writer_mode=? WHERE session_id=?",
                (status, writer, self.f.session.session_id),
            )

    def test_ack_lost_after_edit_and_return_to_preceding_view(self):
        job = self.f.uncertain(71, follower=72)
        self.state.materialize_held_provider_jobs()
        notice = self.state.lease_root_blocker_notice("fixture")
        assert notice
        self.state.complete_root_blocker_notice(notice, 901)
        self.state.resolve_indeterminate_job(job.job_id, "acknowledged")
        self.assertTrue(self.edit())
        initial = self.bot.calls[-1]
        self.assertIn("bh:c:", initial[1]["reply_markup"])
        self.set_session(writer="local")
        call = self.bot.call

        def lost(*args, **kwargs):
            call(*args, **kwargs)
            raise TelegramError("timeout", failure_class="network_timeout")

        with patch.object(self.bot, "call", side_effect=lost):
            self.assertTrue(self.edit(11))
        self.assertNotIn("bh:c:", self.bot.calls[-1][1]["reply_markup"])
        self.set_session()
        self.assertTrue(self.edit(30))
        self.assertEqual(self.bot.calls[-1], initial)
        self.assertFalse(self.edit(50))
        self.assertEqual(len(self.bot.calls), 3)

    def test_same_snapshot_reactivated_restores_keyboard_after_temporary_staleness(self):
        self.prompt()
        self.assertFalse(self.edit())
        self.set_session("satellite")
        self.assertTrue(self.edit(11))
        self.assertNotIn("callback_data", self.bot.calls[-1][1]["reply_markup"])
        self.set_session()
        self.assertTrue(self.edit(22))
        self.assertIn("ud:c:" + self.snapshot, self.bot.calls[-1][1]["reply_markup"])
        self.assertIn("ud:x:" + self.snapshot, self.bot.calls[-1][1]["reply_markup"])
        self.assertFalse(self.edit(33))
        self.f.press(self.service, "ud:x:" + self.snapshot)
        self.assertNotIn("callback_data", self.bot.calls[-1][1]["reply_markup"])

    def test_sender_crash_after_reservation_and_stale_keyboard_removal(self):
        self.prompt()
        self.set_session("satellite")
        with (
            patch.object(self.bot, "call", side_effect=SystemExit(1)),
            self.assertRaises(SystemExit),
        ):
            self.edit()
        self.set_session()
        self.assertFalse(self.edit(60))
        self.assertTrue(self.edit(95))
        self.assertIn("ud:c:" + self.snapshot, self.bot.calls[-1][1]["reply_markup"])
        self.assertEqual(self.state.get_provider_job(self.job.job_id).status, "indeterminate")

    def test_owner_press_during_sender_edit_reconciles_after_lease(self):
        self.prompt()
        self.set_session("satellite")
        call = self.bot.call

        def close(*args, **kwargs):
            self.assertFalse(self.state._connection.in_transaction)
            self.set_session()
            self.f.press(self.service, "ud:x:" + self.snapshot)
            return call(*args, **kwargs)

        with patch.object(self.bot, "call", side_effect=close):
            self.assertTrue(self.edit())
        self.assertEqual(len(self.bot.calls), 1)
        self.assertIn("устарели", self.bot.calls[-1][1]["text"])
        self.assertTrue(self.edit(1))
        self.assertIn("Закрыто", self.bot.calls[-1][1]["text"])
        self.assertFalse(self.edit(120))
        self.assertEqual(len(self.bot.calls), 2)

    def test_refusals_stay_on_the_exact_message_without_starting_work(self):
        self.prompt()
        callback = TopicCallback(
            callback_id="decision",
            message_id=900,
            chat_id=fixtures.CHAT,
            thread_id=fixtures.THREAD,
            sender_id=fixtures.OWNER,
            data="ud:c:" + self.snapshot,
            message_sender_id=self.f.HUB_BOT,
        )
        for code, why in (
            ("control", "управления"),
            ("busy", "занята"),
            ("binding", "папку"),
            ("tail", "подтверждённые"),
        ):
            self.assertTrue(self.edit(callback=callback, refusal=code))
            self.assertIn(why, self.bot.calls[-1][1]["text"])
            self.assertEqual(self.bot.calls[-1][1]["message_id"], 900)
        self.assertNotIn("ud:c:", self.bot.calls[-1][1]["reply_markup"])
        self.assertEqual(self.state.get_provider_job(self.job.job_id).status, "indeterminate")

    def test_reactivation_does_not_offer_a_disabled_or_changed_snapshot(self):
        self.prompt()
        self.set_session("satellite")
        self.assertTrue(self.edit())
        self.set_session()
        self.assertTrue(self.edit(20, prompts_enabled=False))
        self.assertNotIn("callback_data", self.bot.calls[-1][1]["reply_markup"])
        with self.state._connection:
            self.state._connection.execute(
                "UPDATE agent_sessions SET generation=generation+1 WHERE session_id=?",
                (self.f.session.session_id,),
            )
        self.assertTrue(self.edit(40))
        self.assertNotIn("callback_data", self.bot.calls[-1][1]["reply_markup"])
        self.assertIn("устарели", self.bot.calls[-1][1]["text"])
