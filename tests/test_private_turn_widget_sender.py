"""Private widget delivery through the external sender with a fictional Bot API."""

from __future__ import annotations

import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import patch

from hermes_codex_router.hub_config import HubTelegramBot
from hermes_codex_router.private_turn_widget_state import PrivateWidgetStore
from hermes_codex_router.telegram import TelegramError
from tests import test_outbox_sender as fixtures


class WidgetBot(fixtures.Bot):
    def __init__(self) -> None:
        super().__init__()
        self.widget_calls: list[tuple[str, dict[str, Any]]] = []
        self.error: Exception | None = None
        self.receipt_owner = 42

    def call(self, method: str, **params: object) -> object:
        if method not in {
            "sendWidget",
            "pinChatMessage",
            "editMessageWidgetData",
            "editMessageCaption",
        }:
            return super().call(method, **params)
        self.widget_calls.append((method, params))
        if self.error is not None:
            raise self.error
        if method in {"sendWidget", "editMessageCaption"}:
            return {
                "message_id": 123,
                "chat": {"type": "private", "id": self.receipt_owner},
                "from": {"id": 9001, "is_bot": True},
            }
        return True


class PrivateWidgetSenderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fixture = fixtures.TelegramOutboxSenderTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.fixture.config = replace(
            self.fixture.config,
            hub_bot=HubTelegramBot("example_hub_bot", self.fixture.base / "unused", 9001),
        )
        self.chat = -1001234567890
        self.fixture.add_dynamic_binding("example-project", self.chat)
        self.bot = WidgetBot()
        self.provider = fixtures.Bot()
        self.sender = self.fixture.sender(
            hub=self.bot, opencode=self.provider, antigravity=fixtures.Bot()
        )
        self.addCleanup(self.sender.close)
        self.store = PrivateWidgetStore(self.sender.state)
        self.now = datetime.now(timezone.utc) + timedelta(seconds=2)
        # Complete the fixture's onboarding command scopes before opting in.
        for _ in range(10):
            if not self.sender.run_cycle(now=self.now):
                break

    def cycle(self) -> None:
        self.now += timedelta(minutes=2)
        self.sender.run_cycle(now=self.now)

    def select(self, *, owner: int = 42, bot: int = 9001) -> None:
        self.store.select(owner, "example-project", self.chat, bot_id=bot, now=self.now)

    def test_final_precedes_widget_then_create_pin_update_caption(self) -> None:
        self.select()
        self.fixture.ready_outbox("opencode", 601)
        self.cycle()
        self.assertEqual(len(self.provider.sent), 1)
        self.assertEqual(self.bot.widget_calls, [])
        for _ in range(5):
            self.cycle()
        self.assertEqual(
            [name for name, _ in self.bot.widget_calls], ["sendWidget", "pinChatMessage"]
        )
        create = self.bot.widget_calls[0][1]
        self.assertEqual(create["chat_id"], 42)
        self.assertTrue(create["caption"])
        self.assertIn("t.me/c/", create["chat_data"])
        self.assertNotIn("public_data", create)
        self.assertNotIn("allow_queries", create)
        self.assertEqual(self.bot.widget_calls[1][1]["message_id"], 123)

        self.fixture.ready_outbox("opencode", 602, telegram_html="Второй результат проверен.")
        for _ in range(5):
            self.cycle()
        self.assertEqual(
            [name for name, _ in self.bot.widget_calls[2:]],
            ["editMessageWidgetData", "editMessageCaption"],
        )
        for _, params in self.bot.widget_calls[2:]:
            self.assertEqual((params["chat_id"], params["message_id"]), (42, 123))
        self.assertIn("Второй результат", self.bot.widget_calls[-1][1]["caption"])
        self.assertEqual(len(self.provider.sent), 2)

    def test_unchanged_scans_do_not_resolve_git_roots_or_write_to_sqlite(self) -> None:
        self.select()
        for _ in range(3):
            self.cycle()
        widget = self.sender.private_widgets
        assert widget is not None
        before = self.sender.state._connection.total_changes
        with patch.object(widget, "_registered", wraps=widget._registered) as registered:
            for _ in range(3):
                self.now += timedelta(minutes=2)
                self.assertFalse(widget.deliver_one(now=self.now))
            registered.assert_not_called()
        self.assertEqual(self.sender.state._connection.total_changes, before)
        self.assertEqual(len(self.bot.widget_calls), 2)

    def test_wrong_recipient_in_create_receipt_never_pins_or_replays(self) -> None:
        self.select()
        self.bot.receipt_owner = 77
        for _ in range(5):
            self.cycle()
        self.assertEqual([name for name, _ in self.bot.widget_calls], ["sendWidget"])

    def test_ambiguous_create_never_pins_or_replays(self) -> None:
        self.select()
        self.bot.error = TelegramError("unknown", failure_class="network_timeout")
        for _ in range(2):
            self.cycle()
        self.bot.error = None
        for _ in range(5):
            self.cycle()
        self.assertEqual([name for name, _ in self.bot.widget_calls], ["sendWidget"])

    def test_wrong_owner_bot_and_revoked_project_never_send(self) -> None:
        self.select(owner=77)
        self.select(bot=9002)
        for _ in range(5):
            self.cycle()
        self.assertEqual(self.bot.widget_calls, [])
        self.select()
        self.fixture.config.registry_path.unlink()
        self.cycle()
        self.assertEqual(self.bot.widget_calls, [])

    def events(self) -> list[str]:
        rows = self.sender.state._connection.execute(
            "SELECT detail FROM runtime_events WHERE code='private_widget_stopped'"
        ).fetchall()
        return [str(row[0]) for row in rows]

    def test_rejected_create_tells_the_owner_once_and_never_retries(self) -> None:
        for blocked, expected, detail in (
            (True, "не разрешает ботам", "create/api_400/widget_not_allowed"),
            (False, "отклонил запрос (HTTP 400)", "create/api_400"),
        ):
            with self.subTest(blocked=blocked):
                self.setUp()
                self.select()
                self.bot.error = TelegramError(
                    "rejected",
                    failure_class="api_rejection",
                    status_code=400,
                    widget_not_allowed=blocked,
                )
                for _ in range(5):
                    self.cycle()
                self.assertEqual([name for name, _ in self.bot.widget_calls], ["sendWidget"])
                notices = [sent for sent in self.bot.sent if sent[0] == 42]
                self.assertEqual(len(notices), 1, self.bot.sent)
                self.assertIn(expected, notices[0][2])
                self.assertIn("/widget", notices[0][2])
                self.assertEqual(self.events(), [detail])

    def test_notice_failure_is_not_retried_and_keeps_the_card_stopped(self) -> None:
        self.select()
        self.bot.error = TelegramError("rejected", failure_class="api_rejection", status_code=400)
        self.bot.send_error = TelegramError("unknown", failure_class="network_timeout")
        for _ in range(5):
            self.cycle()
        self.assertEqual([name for name, _ in self.bot.widget_calls], ["sendWidget"])
        self.assertEqual(self.events(), ["create/api_400"])
