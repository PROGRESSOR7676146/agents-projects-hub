"""The standing topic policy keeps the gap visible and the saved answer retrievable."""

from __future__ import annotations

import html
import unittest
from datetime import datetime, timezone
from unittest.mock import Mock, patch

from hermes_codex_router.task_notice_sender import deliver_task_notice
from tests import test_telegram_delivery_hold_ux as ux
from tests.hub_service_harness import CODEX, OWNER_ID


class TopicDeliveryPolicyNoticeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fixture = ux.TelegramDeliveryHoldUXTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.state = self.fixture.state
        self.now = datetime.now(timezone.utc)

    def prepare(self) -> int:
        return self.state.delivery.prepare_delivery_wait_notices(
            self.state.task_notices,
            sender_agent_ids=(CODEX.agent_id,),
            now=self.now,
            hub_owner_recovery_enabled=True,
        )

    def deliver(self, message_id: int):
        bot = Mock()
        bot.send_html.return_value = message_id
        result = deliver_task_notice(self.state.task_notices, bot, "example-sender", now=self.now)
        return result, bot

    def enable(self) -> None:
        self.state.set_topic_delivery_policy(self.fixture.topic.topic_id, enabled=True)

    def notice_keys(self) -> list[str]:
        return [
            str(row[0])
            for row in self.state._connection.execute(
                "SELECT event_key FROM task_lifecycle_notices WHERE kind='delivery_wait' "
                "ORDER BY created_at,event_key"
            )
        ]

    def test_enabling_the_policy_adds_one_visible_gap_notice_and_never_duplicates(self) -> None:
        self.assertEqual(self.prepare(), 0)
        self.enable()
        self.assertEqual(self.prepare(), 1)
        self.assertEqual(self.prepare(), 0)
        sent, bot = self.deliver(902)
        self.assertTrue(sent.delivered)
        text = bot.send_html.call_args.args[2]
        for fragment in ("не подтверждена", "продолжается", "не повторяем", "/delivery"):
            self.assertIn(fragment, text)
        self.assertNotIn("следующие запросы в этой теме ждут", text)
        self.assertEqual(
            self.notice_keys(),
            [
                f"delivery-wait:{self.fixture.outbox.outbox_id}",
                f"delivery-gap:{self.fixture.outbox.outbox_id}",
            ],
        )
        self.assertEqual(self.prepare(), 0)

    def test_disabling_before_send_suppresses_the_unattempted_gap_notice(self) -> None:
        self.enable()
        self.assertEqual(self.prepare(), 1)
        self.state.set_topic_delivery_policy(self.fixture.topic.topic_id, enabled=False)
        sent, bot = self.deliver(903)
        bot.send_html.assert_not_called()
        self.assertFalse(sent.delivered)

    def test_suppressed_gap_notice_serves_again_after_a_later_enable(self) -> None:
        topic = self.fixture.topic.topic_id
        self.enable()
        self.assertEqual(self.prepare(), 1)
        self.state.set_topic_delivery_policy(topic, enabled=False)
        sent, bot = self.deliver(903)
        bot.send_html.assert_not_called()
        self.assertFalse(sent.delivered)
        self.enable()
        self.assertEqual(self.prepare(), 0)
        sent, bot = self.deliver(904)
        self.assertTrue(sent.delivered)
        self.assertIn("продолжается", bot.send_html.call_args.args[2])
        self.assertEqual(self.prepare(), 0)

    def test_suppressed_wait_notice_serves_again_when_the_barrier_returns(self) -> None:
        topic = self.fixture.topic.topic_id
        with self.state._connection:
            self.state._connection.execute("DELETE FROM task_lifecycle_notices")
        self.assertEqual(self.prepare(), 1)
        self.enable()
        sent, bot = self.deliver(905)
        bot.send_html.assert_not_called()
        self.assertFalse(sent.delivered)
        self.state.set_topic_delivery_policy(topic, enabled=False)
        self.assertEqual(self.prepare(), 0)
        sent, bot = self.deliver(906)
        self.assertTrue(sent.delivered)
        self.assertIn("ждут", bot.send_html.call_args.args[2])

    def test_revived_gap_notice_uses_the_current_recovery_wording(self) -> None:
        topic = self.fixture.topic.topic_id
        self.enable()
        self.assertEqual(self.prepare(), 1)
        self.state.set_topic_delivery_policy(topic, enabled=False)
        self.deliver(908)
        self.enable()
        self.state.delivery.prepare_delivery_wait_notices(
            self.state.task_notices,
            sender_agent_ids=(CODEX.agent_id,),
            now=self.now,
            hub_owner_recovery_enabled=False,
        )
        sent, bot = self.deliver(909)
        self.assertTrue(sent.delivered)
        text = bot.send_html.call_args.args[2]
        self.assertNotIn("/delivery", text)
        self.assertIn("delivery-hold", text)

    def test_an_attempted_gap_notice_is_never_revived(self) -> None:
        topic = self.fixture.topic.topic_id
        self.enable()
        self.assertEqual(self.prepare(), 1)
        bot = Mock()
        bot.send_html.side_effect = OSError("fictional network ambiguity")
        deliver_task_notice(self.state.task_notices, bot, "example-sender", now=self.now)
        self.state.set_topic_delivery_policy(topic, enabled=False)
        self.enable()
        self.assertEqual(self.prepare(), 0)
        sent, bot = self.deliver(907)
        bot.send_html.assert_not_called()
        self.assertFalse(sent.delivered)

    def test_copy_button_is_issued_for_the_non_blocking_gap_and_changes_nothing(self) -> None:
        self.enable()
        self.assertEqual(self.prepare(), 1)
        self.assertTrue(self.deliver(902)[0].delivered)
        self.fixture.hub.telegram.sent.clear()
        self.fixture.hub.telegram.markups.clear()
        tail = self.fixture._enqueue_tail()
        self.assertTrue(
            self.fixture.hub.service.handle_update(
                ux._topic_update(50, "/delivery", reply_to_message_id=902)
            )
        )
        markup = self.fixture.hub.telegram.markups[-1]
        assert isinstance(markup, dict)
        copy = markup["inline_keyboard"][1][0]["callback_data"]
        before = self.fixture._protected_evidence()
        with patch.object(self.fixture.hub.telegram, "send_html", return_value=22) as send:
            self.assertTrue(self.fixture.hub.service.handle_update(ux._callback_update(1, copy)))
        self.assertEqual(send.call_args.args[:2], (OWNER_ID, 1))
        text = send.call_args.args[2]
        self.assertIn("Fictional saved result", text)
        self.assertIn(html.escape(self.fixture.topic.title), text)
        self.assertEqual(self.fixture._protected_evidence(), before)
        self.assertEqual(
            self.state.get_telegram_outbox_for_job(self.fixture.outbox.job_id).status, "unknown"
        )
        lease = self.state.lease_provider_job(CODEX.agent_id, "example-worker")
        assert lease is not None
        self.assertEqual(lease.job_id, tail.job_id)


if __name__ == "__main__":
    unittest.main()
