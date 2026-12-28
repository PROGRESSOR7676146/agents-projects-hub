from __future__ import annotations

import unittest
from typing import Any, cast
from unittest.mock import Mock, patch

from hermes_codex_router.state_provider_jobs import ProviderChatActivity
from hermes_codex_router.telegram import TelegramError
from hermes_codex_router.telegram_activity import ActivityRefresh, telegram_activity


class Bot:
    def __init__(self) -> None:
        self.drafts: list[tuple[int, int, int]] = []
        self.actions: list[tuple[int, int]] = []

    def send_message_draft(self, chat_id: int, thread_id: int, *, draft_id: int) -> None:
        self.drafts.append((chat_id, thread_id, draft_id))

    def send_chat_action(self, chat_id: int, thread_id: int) -> None:
        self.actions.append((chat_id, thread_id))


class TelegramActivityTests(unittest.TestCase):
    def test_private_chat_uses_thinking_draft(self) -> None:
        bot = Bot()
        with telegram_activity(cast(Any, bot), chat_id=123456789, thread_id=1, message_id=42):
            pass
        self.assertEqual(bot.drafts, [(123456789, 1, 42)])
        self.assertEqual(bot.actions, [])

    def test_inline_waits_after_initial_and_later_failures_and_resets_on_success(self) -> None:
        bot = Mock()
        bot.send_message_draft.side_effect = [
            TelegramError("busy", status_code=429, retry_after=75),
            TimeoutError(),
            None,
        ]
        stop = Mock()
        stop.wait.side_effect = [False, False, True]
        with (
            patch("hermes_codex_router.telegram_activity.threading") as threads,
        ):
            threads.Event.return_value = stop
            with telegram_activity(bot, chat_id=123456789, thread_id=1, message_id=42):
                threads.Thread.call_args.kwargs["target"]()
        self.assertEqual([c.args[0] for c in stop.wait.call_args_list], [75, 30, 4])
        bot.send_chat_action.assert_not_called()
        stop.set.assert_called_once()

    def test_ten_minutes_of_failures_emit_two_summaries_and_restart_is_fresh(self) -> None:
        schedule = ActivityRefresh()
        pending = (ProviderChatActivity("codex", -1001234567890, 77, 42),)
        bot, event = Mock(), Mock()
        bot.send_chat_action.side_effect = TimeoutError("sensitive detail")
        for second in range(600):
            self.assertFalse(schedule.refresh(pending, {"codex": bot}, event, now_monotonic=second))
        schedule.flush(event)
        self.assertEqual(bot.send_chat_action.call_count, 20)
        self.assertEqual(event.call_count, 4)
        for warning, summary in (event.call_args_list[:2], event.call_args_list[2:]):
            self.assertEqual(warning.args[1], "chat_action_error")
            self.assertNotIn("sensitive", warning.args[2])
            self.assertEqual(summary.args[1], "chat_action_summary")
            self.assertIn("failures=10;recoveries=0", summary.args[2])
            self.assertIn("pending=1", summary.args[2])
        bot.send_chat_action.side_effect = None
        restarted = ActivityRefresh()
        restarted.refresh(pending, {"codex": bot}, event, now_monotonic=599)
        restarted.flush(event)
        self.assertEqual(bot.send_chat_action.call_count, 21)
        self.assertEqual(event.call_count, 4)

    def test_group_uses_chat_action(self) -> None:
        bot = Bot()
        with telegram_activity(cast(Any, bot), chat_id=-1001234567890, thread_id=77, message_id=42):
            pass
        self.assertEqual(bot.actions, [(-1001234567890, 77)])
        self.assertEqual(bot.drafts, [])


if __name__ == "__main__":
    unittest.main()
