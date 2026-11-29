"""Private widget selection through actual Telegram Controller dispatch."""

import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from typing import Any, cast

from hermes_codex_router.command_menu import DIRECT_HUB_COMMANDS, DIRECT_PROVIDER_COMMANDS
from hermes_codex_router.outbox_sender import TelegramOutboxSender
from tests.test_outbox_sender import Bot
from tests.test_private_turn_widget_sender import WidgetBot
from tests.test_project_onboarding import direct_update
from tests.test_topic_panel_controller import (
    CHAT,
    HUB_BOT_ID,
    HubPanelControllerCase,
    message_update,
)


class PrivateWidgetCommandTests(HubPanelControllerCase):
    def test_listing_choose_disable_and_duplicate_are_control_only(self) -> None:
        self.assertIn("widget", dict(DIRECT_HUB_COMMANDS))
        self.assertNotIn("widget", dict(DIRECT_PROVIDER_COMMANDS))
        self.assertTrue(self.handle(direct_update(1, "/widget")))
        self.assertIn("/widget project", self.telegram.sent[-1][2])
        update = direct_update(2, "/widget@example_hub_bot project")
        self.assertTrue(self.handle(update))
        self.assertFalse(self.handle(update))
        row = self.db.execute(
            "SELECT owner_id,project_id,chat_id,bot_id,generation FROM private_turn_widgets"
        ).fetchone()
        self.assertEqual(tuple(row), (42, "project", CHAT, HUB_BOT_ID, 1))
        self.assertTrue(self.handle(direct_update(3, "/widget off")))
        row = self.db.execute("SELECT stopped_reason FROM private_turn_widgets").fetchone()
        self.assertEqual(row[0], "disabled")
        self.assertEqual(self.jobs(), 0)

    def test_foreign_scope_and_non_owner_cannot_select(self) -> None:
        self.assertTrue(self.handle(message_update(1, "/widget project")))
        self.assertNotIn("project", self.telegram.sent[-1][2])
        for index, sender in enumerate((77, 20), 2):
            update = direct_update(index, "/widget project")
            raw = cast(dict[str, Any], update["message"])
            raw["from"]["id"] = sender
            raw["chat"]["id"] = sender
            self.assertFalse(self.handle(update))
        for index, field in enumerate(
            (
                "forward_origin",
                "via_bot",
                "sender_chat",
                "business_connection_id",
                "guest_query_id",
            ),
            10,
        ):
            update = direct_update(index, "/widget project")
            cast(dict[str, Any], update["message"])[field] = {"id": 700}
            self.assertFalse(self.handle(update))
        self.assertIsNone(self.db.execute("SELECT 1 FROM private_turn_widgets").fetchone())
        self.assertEqual(self.jobs(), 0)

    def test_invalid_malformed_and_revoked_selections_do_not_leak(self) -> None:
        for index, command in enumerate(
            ("/widget /private/example", "/widget unknown", "/widget a b"), 1
        ):
            self.assertTrue(self.handle(direct_update(index, command)))
            self.assertNotIn("/private", self.telegram.sent[-1][2])
        self.service.config = replace(self.config, projects=())
        self.assertTrue(self.handle(direct_update(5, "/widget project")))
        self.assertIn("недоступен", self.telegram.sent[-1][2])
        self.service.config = replace(self.config, outbox_runtime="controller")
        self.assertTrue(self.handle(direct_update(6, "/widget project")))
        self.assertIn("отправки", self.telegram.sent[-1][2])
        self.assertIsNone(self.db.execute("SELECT 1 FROM private_turn_widgets").fetchone())
        self.assertEqual(self.jobs(), 0)

    def test_private_command_is_silent_in_unregistered_group(self) -> None:
        self.assertFalse(self.handle(message_update(19, "/widget", chat_id=-1002222222222)))
        self.assertEqual(self.jobs(), 0)

    def test_owner_follows_one_card_from_queue_to_delivered_result(self) -> None:
        class ProjectBot(Bot):
            def send_html(self, *args, **kwargs) -> int:
                return 800 + super().send_html(*args, **kwargs)

        hub, provider = WidgetBot(), ProjectBot()
        sender = TelegramOutboxSender(
            self.config, telegram_bots=cast(Any, {"hub": hub, "codex": provider})
        )
        self.addCleanup(sender.close)
        self.service.telegram = cast(Any, hub)
        now = datetime.now(timezone.utc)

        def advance(cycles: int) -> None:
            nonlocal now
            for _ in range(cycles):
                now += timedelta(minutes=2)
                sender.run_cycle(now=now)

        topic = self.state.observe_topic(
            project_id="project",
            chat_id=CHAT,
            thread_id=7,
            title="Example",
            execution_root=self.service.registry.require_project("project").root,
        )
        session = self.state.activate_agent(topic.topic_id, "codex", "example-model", "high")
        job, _ = self.state.enqueue_provider_job(
            idempotency_key="example-turn",
            chat_id=CHAT,
            message_id=41,
            topic_id=topic.topic_id,
            agent_id="codex",
            session_id=session.session_id,
            session_generation=session.generation,
            model=session.model,
            effort=session.effort,
            payload_text="Example request",
        )
        self.assertTrue(self.handle(direct_update(1, "/widget project")))
        advance(3)
        self.assertEqual(
            [method for method, _ in hub.widget_calls], ["sendWidget", "pinChatMessage"]
        )
        create, pin = [params for _, params in hub.widget_calls]
        queued = json.loads(create["chat_data"])
        self.assertEqual(
            (queued["status"], queued["url"]), ("В очереди", "https://t.me/c/1234567890/7")
        )
        self.assertEqual((pin["chat_id"], pin["message_id"]), (42, 123))

        lease = self.state.lease_provider_job("codex", "example-worker")
        assert lease is not None and lease.lease_token is not None
        self.state.mark_provider_job_executing(job.job_id, lease.lease_token)
        answer = "Проверки пройдены."
        self.state.commit_provider_result(
            job.job_id,
            lease.lease_token,
            visible_response=answer,
            sender_agent_id="codex",
            telegram_html=answer,
        )
        advance(4)
        self.assertEqual(provider.sent, [(CHAT, 7, answer)])
        names = [name for name, _ in hub.widget_calls]
        self.assertEqual(
            names, ["sendWidget", "pinChatMessage", "editMessageWidgetData", "editMessageCaption"]
        )
        edit = hub.widget_calls[2][1]
        self.assertEqual((edit["chat_id"], edit["message_id"]), (42, 123))
        delivered = json.loads(edit["chat_data"])
        self.assertEqual(delivered["label"], "Открыть результат")
        self.assertEqual(delivered["url"], "https://t.me/c/1234567890/7/801")
        self.assertIn(answer, delivered["detail"])
        self.assertTrue(self.handle(direct_update(2, "/widget off")))
        advance(3)
        self.assertEqual(len(hub.widget_calls), 4)
        self.assertEqual(self.jobs(), 1)
        self.assertEqual(len(provider.sent), 1)
