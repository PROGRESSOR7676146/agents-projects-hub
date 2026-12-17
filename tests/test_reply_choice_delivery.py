"""Choice buttons through the real outbox and final sender; fictional Telegram."""

from __future__ import annotations

import unittest
from typing import Any

from hermes_codex_router.metadata import format_agent_response
from hermes_codex_router.reply_choices import (
    CHOICE_PART_MARKER,
    CHOICE_PROMPT_HTML,
    session_binding,
)
from tests import test_outbox_sender as fixtures


class MarkupBot(fixtures.Bot):
    def __init__(self) -> None:
        super().__init__()
        self.markups: list[object] = []
        self.next_id = 500

    def send_html(self, *args: Any, **kwargs: Any) -> int:
        super().send_html(*args, **{k: v for k, v in kwargs.items() if k != "reply_markup"})
        self.markups.append(kwargs.get("reply_markup"))
        self.next_id += 1
        return self.next_id


class ReplyChoiceDeliveryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fixture = fixtures.TelegramOutboxSenderTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)

    def test_answer_is_sent_first_then_buttons_without_the_marker(self) -> None:
        html = format_agent_response("Which option?\n[[choices: Yes | No]]", {"Agent": "Example"})
        job_id = self.fixture.ready_outbox("opencode", 81, telegram_html=html)
        bot = MarkupBot()
        hub = MarkupBot()
        sender = self.fixture.sender(opencode=bot, antigravity=fixtures.Bot(), hub=hub)
        try:
            self.assertTrue(sender._deliver_one("opencode"))
            self.assertTrue(sender._deliver_one("opencode"))
            self.assertFalse(sender._deliver_one("opencode"))
            # The answer comes from the provider bot; the buttons come from the
            # Hub bot, whose callbacks the Controller receives.
            self.assertEqual(len(bot.sent), 1)
            self.assertIn("Which option?", bot.sent[0][2])
            self.assertNotIn("choices", bot.sent[0][2])
            self.assertNotIn(CHOICE_PART_MARKER, bot.sent[0][2])
            self.assertEqual(bot.markups, [None])
            self.assertEqual([text for _, _, text in hub.sent], [CHOICE_PROMPT_HTML])
            session_id = sender.state._connection.execute(
                "SELECT session_id FROM provider_jobs WHERE job_id = ?", (job_id,)
            ).fetchone()[0]
            binding = session_binding(session_id)
            self.assertEqual(
                hub.markups[0],
                {
                    "inline_keyboard": [
                        [{"text": "1. Yes", "callback_data": f"ch:0:{binding}"}],
                        [{"text": "2. No", "callback_data": f"ch:1:{binding}"}],
                        [{"text": "Свой вариант", "callback_data": f"ch:2:{binding}"}],
                    ]
                },
            )
            outbox = sender.state.get_telegram_outbox_for_job(job_id)
            self.assertEqual(outbox.status, "delivered")
        finally:
            sender.close()

    def test_multipart_answer_sends_buttons_only_after_every_part(self) -> None:
        answer = "".join(f"Line {n}\n" for n in range(1500)) + "[[choices: Yes | No]]"
        job_id = self.fixture.ready_outbox(
            "opencode", 83, telegram_html=format_agent_response(answer, {})
        )
        bot = MarkupBot()
        hub = MarkupBot()
        sender = self.fixture.sender(opencode=bot, antigravity=fixtures.Bot(), hub=hub)
        try:
            while sender._deliver_one("opencode"):
                pass
            self.assertGreater(len(bot.sent), 1)
            self.assertEqual(len(hub.sent), 1)
            parts = sender.state.get_telegram_outbox_parts(
                sender.state.get_telegram_outbox_for_job(job_id).outbox_id
            )
            self.assertTrue(parts[-1].telegram_html.startswith("[[hub-choices:v1:"))
            self.assertTrue(all(part.telegram_message_id for part in parts))
            self.assertFalse(any("hub-choices" in text for _, _, text in bot.sent))
        finally:
            sender.close()

    def test_late_receipt_cannot_revive_choices_after_session_change(self) -> None:
        html = format_agent_response("Which option?\n[[choices: Yes | No]]", {})
        job_id = self.fixture.ready_outbox("opencode", 84, telegram_html=html)
        bot, hub = fixtures.Bot(fail=True), MarkupBot()
        sender = self.fixture.sender(opencode=bot, antigravity=fixtures.Bot(), hub=hub)
        self.addCleanup(sender.close)
        state = sender.state
        job = state.get_provider_job(job_id)
        state.set_topic_delivery_policy(job.topic_id, enabled=True)
        self.assertTrue(sender._deliver_one("opencode"))
        outbox = state.get_telegram_outbox_for_job(job_id)
        self.assertEqual(outbox.status, "unknown")
        attempt = state._connection.execute(
            "SELECT attempt_id FROM telegram_send_attempts"
        ).fetchone()[0]
        state.new_active_session(job.topic_id, expected_session_id=job.session_id)
        state.delivery.mark_outbox_delivered(
            outbox.outbox_id, attempt, part_index=1, telegram_message_id=777
        )
        self.assertTrue(sender._deliver_one("opencode"))
        self.assertEqual(hub.markups, [None])
        self.assertIn("прошлой сессии", hub.sent[0][2])
        self.assertEqual(len(bot.sent), 1)

    def test_answer_without_choices_is_one_unchanged_part(self) -> None:
        html = format_agent_response("Plain answer", {"Agent": "Example"})
        self.fixture.ready_outbox("opencode", 82, telegram_html=html)
        bot = MarkupBot()
        sender = self.fixture.sender(opencode=bot, antigravity=fixtures.Bot())
        try:
            self.assertTrue(sender._deliver_one("opencode"))
            self.assertFalse(sender._deliver_one("opencode"))
            self.assertEqual(bot.markups, [None])
        finally:
            sender.close()


if __name__ == "__main__":
    unittest.main()
