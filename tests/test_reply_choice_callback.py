"""A pressed reply choice becomes one ordinary reply; fictional Telegram only."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from typing import Any, cast
from unittest import mock

from hermes_codex_router.custom_choice_wait import open_wait, pending_card
from hermes_codex_router.hub_config import (
    AgentDefinition,
    HubConfig,
    ProjectBinding,
    TerminalSettings,
)
from hermes_codex_router.models import Project, ProjectRegistry
from hermes_codex_router.reply_choices import session_binding
from hermes_codex_router.service import ProjectHubService
from hermes_codex_router.state import HubState
from hermes_codex_router.telegram import TelegramError, parse_topic_callback
from tests.git_fixtures import init_git_root
from tests.test_service_integration import (
    FakeClient,
    FakeSupervisor,
    FakeTelegram,
    persist_registry,
)

CHAT = -1001234567890


class CallTelegram(FakeTelegram):
    def __init__(self) -> None:
        super().__init__()
        self.calls: list[tuple[str, dict[str, object]]] = []

    def call(self, method: str, **params: object) -> object:
        self.calls.append((method, params))
        return True


def choice_callback(
    callback_id: str, data: str, *, sender_id: int = 42, binding: str = "0123456789ab"
) -> dict[str, object]:
    return {
        "update_id": 900,
        "callback_query": {
            "id": callback_id,
            "from": {"id": sender_id, "is_bot": False},
            "data": data,
            "message": {
                "message_id": 555,
                "message_thread_id": 77,
                "is_topic_message": True,
                "from": {"id": 9001, "is_bot": True, "username": "example_hub_bot"},
                "chat": {"id": CHAT, "type": "supergroup", "title": "Private"},
                "reply_markup": {
                    "inline_keyboard": [
                        [{"text": "Yes", "callback_data": f"ch:0:{binding}"}],
                        [{"text": "No", "callback_data": f"ch:1:{binding}"}],
                    ]
                },
            },
        },
    }


class ReplyChoiceCallbackTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        base = Path(directory.name)
        root = base / "Project"
        init_git_root(root)
        config = HubConfig(
            schema_version=1,
            owner_user_ids=(42,),
            registry_path=base / "projects.json",
            state_path=base / "state.db",
            codex_socket_path=base / "codex.sock",
            manage_codex_server=False,
            terminal=TerminalSettings("tmux-only", None, "Ubuntu"),
            projects=(ProjectBinding("project", CHAT),),
            agents=(
                AgentDefinition(
                    "codex",
                    "Codex",
                    "project_codex_bot",
                    "codex",
                    None,
                    True,
                    False,
                    "gpt-5.6-sol",
                    "high",
                ),
            ),
        )
        service = ProjectHubService.__new__(ProjectHubService)
        service.config = config
        service.registry = ProjectRegistry(
            1, (base,), (Project("project", "Project", "Project", root),)
        )
        persist_registry(config.registry_path, service.registry)
        service.state = HubState.open(config.state_path, codex_permission_profile=None)
        self.addCleanup(service.state.close)
        service.agent = config.agents[0]
        self.telegram = CallTelegram()
        service.telegram = cast(Any, self.telegram)
        service.usernames = {"codex": "project_codex_bot"}
        self.forwarded: list[dict[str, Any]] = []
        self.service = service
        topic = service.state.observe_topic(
            project_id="project", chat_id=CHAT, thread_id=77, title="Topic 77", execution_root=root
        )
        session = service.state.active_session(topic.topic_id) or service.state.activate_agent(
            topic.topic_id, "codex", "gpt-5.6-sol", "high"
        )
        self.topic_id = topic.topic_id
        self.binding = session_binding(session.session_id)

    def press(
        self,
        callback_id: str,
        data: str,
        *,
        sender_id: int = 42,
        keyboard_binding: str | None = None,
        forward: Any = None,
    ) -> bool:
        if data.startswith("ch:") and data != "ch:done":
            data = f"{data}:{self.binding}"
        parsed = parse_topic_callback(
            choice_callback(
                callback_id, data, sender_id=sender_id, binding=keyboard_binding or self.binding
            )
        )
        assert parsed is not None
        service = cast(Any, self.service)
        service.handle_update = forward or (
            lambda update: self.forwarded.append(dict(update)) or True
        )
        return bool(service._handle_callback(parsed))

    def test_first_press_becomes_the_owner_reply_and_marks_the_choice(self) -> None:
        self.assertTrue(self.press("cb-1", "ch:1"))
        self.assertEqual(len(self.forwarded), 1)
        message = self.forwarded[0]["message"]
        self.assertEqual(message["text"], "No")
        self.assertEqual(message["from"], {"id": 42, "is_bot": False})
        self.assertEqual(message["message_id"], 555)
        self.assertEqual(message["message_thread_id"], 77)
        method, params = self.telegram.calls[-1]
        self.assertEqual(method, "editMessageReplyMarkup")
        self.assertEqual(
            json.loads(str(params["reply_markup"])),
            {"inline_keyboard": [[{"text": "✓ No", "callback_data": "ch:done"}]]},
        )
        self.assertEqual(self.telegram.callbacks[-1], ("cb-1", "Отправлено: No"))

    def press_custom(self, callback_id: str = "cb-custom") -> bool:
        data = f"ch:2:{self.binding}"
        update = choice_callback(callback_id, data, binding=self.binding)
        keyboard = update["callback_query"]["message"]["reply_markup"]["inline_keyboard"]  # type: ignore[index]
        keyboard.append([{"text": "Свой вариант", "callback_data": data}])
        parsed = parse_topic_callback(update)
        assert parsed is not None
        service = cast(Any, self.service)
        service.handle_update = lambda update: self.forwarded.append(dict(update)) or True
        return bool(service._handle_callback(parsed))

    def test_custom_choice_asks_for_text_and_never_reaches_the_agent(self) -> None:
        self.assertTrue(self.press_custom())
        self.assertEqual(self.forwarded, [])
        self.assertEqual(self.telegram.callbacks[-1], ("cb-custom", "Напишите ваш вариант"))
        self.assertIn("Напишите ваш вариант", self.telegram.sent[-1][2])
        method, params = self.telegram.calls[-1]
        self.assertEqual(
            json.loads(str(params["reply_markup"])),
            {"inline_keyboard": [[{"text": "✓ Свой вариант", "callback_data": "ch:done"}]]},
        )
        # Stateless: no wait mark; the next text is ordinary input, a repeat press is spent.
        self.assertIsNone(pending_card(self.service.state, CHAT, 77))
        self.assertTrue(self.press_custom("cb-again"))
        self.assertEqual(self.telegram.callbacks[-1], ("cb-again", "Выбор уже сделан"))
        self.assertEqual(self.forwarded, [])

    def test_custom_press_after_a_crash_that_admitted_a_numbered_answer_reports_it(self) -> None:
        # The numbered press was admitted but the card was never marked: the custom press
        # must not overwrite that choice.
        self.assertTrue(self.press("cb-1", "ch:1"))
        with self.service.state._connection:
            self.service.state._connection.execute(
                "DELETE FROM observed_callbacks WHERE callback_id LIKE 'choice:%'"
            )
        with mock.patch(
            "hermes_codex_router.reply_choice_callback._admitted_label", return_value="No"
        ):
            self.assertTrue(self.press_custom("cb-late"))
        self.assertNotIn("Напишите", " ".join(text for _, _, text in self.telegram.sent))
        # Ingress deduplicates by the pressed message id; the mark shows the admitted label.
        method, params = self.telegram.calls[-1]
        self.assertIn("✓ No", str(params["reply_markup"]))

    def test_custom_choice_prompt_survives_an_expired_callback_query(self) -> None:
        def expired(callback_id: str, text: str = "") -> None:
            raise TelegramError("query is too old")

        cast(Any, self.telegram).answer_callback = expired
        self.assertTrue(self.press_custom())
        self.assertIn("Напишите ваш вариант", self.telegram.sent[-1][2])

    def test_any_button_press_withdraws_a_pending_handoff_variant(self) -> None:
        open_wait(self.service.state, CHAT, 77, 4242, observer="hub")
        self.assertTrue(self.press("cb-1", "ch:0"))
        self.assertIsNone(pending_card(self.service.state, CHAT, 77))

    def test_second_press_and_duplicate_delivery_send_nothing(self) -> None:
        self.assertTrue(self.press("cb-1", "ch:0"))
        self.assertTrue(self.press("cb-2", "ch:1"))
        self.assertFalse(self.press("cb-1", "ch:0"))
        self.assertEqual(len(self.forwarded), 1)
        self.assertEqual(self.telegram.callbacks[-2], ("cb-2", "Выбор уже сделан"))

    def test_done_and_out_of_range_buttons_are_refused(self) -> None:
        self.assertTrue(self.press("cb-1", "ch:done"))
        self.assertTrue(self.press("cb-2", "ch:7"))
        self.assertEqual(self.forwarded, [])

    def test_failed_forwarding_keeps_the_choice_available(self) -> None:
        def failing(update: object) -> bool:
            raise RuntimeError("ingress failed before admission")

        with self.assertRaises(RuntimeError):
            self.press("cb-1", "ch:0", forward=failing)
        self.assertEqual(self.telegram.calls, [])
        self.assertTrue(self.press("cb-2", "ch:1"))
        self.assertEqual([update["message"]["text"] for update in self.forwarded], ["No"])

    def test_rejected_forwarding_keeps_the_choice_available(self) -> None:
        self.assertFalse(self.press("cb-1", "ch:0", forward=lambda update: False))
        self.assertTrue(self.press("cb-2", "ch:0"))
        self.assertEqual(len(self.forwarded), 1)

    def test_telegram_failure_after_acceptance_keeps_one_reply(self) -> None:
        def broken_answer(callback_id: str, text: str = "") -> None:
            raise TelegramError("fictional acknowledgement failure")

        cast(Any, self.telegram).answer_callback = broken_answer
        self.assertTrue(self.press("cb-1", "ch:0"))
        cast(Any, self.telegram).answer_callback = FakeTelegram.answer_callback.__get__(
            self.telegram
        )
        self.assertTrue(self.press("cb-2", "ch:1"))
        self.assertEqual([update["message"]["text"] for update in self.forwarded], ["Yes"])
        self.assertEqual(self.telegram.callbacks[-1], ("cb-2", "Выбор уже сделан"))

    def test_expired_query_on_a_refused_press_is_survived(self) -> None:
        def expired(callback_id: str, text: str = "") -> None:
            raise TelegramError("fictional query is too old")

        cast(Any, self.telegram).answer_callback = expired
        self.assertTrue(self.press("cb-1", "ch:done"))
        self.service.state.new_active_session(self.topic_id)
        self.assertTrue(self.press("cb-2", "ch:0"))
        self.assertEqual(self.forwarded, [])

    def test_mark_shows_the_label_admitted_before_a_crash(self) -> None:
        # Admission of "Yes" committed, then a crash before the claim: a later
        # press of "No" is deduplicated by admission and must mark "Yes".
        session = self.service.state.active_session(self.topic_id)
        assert session is not None
        self.service.state.enqueue_or_append_provider_job(
            idempotency_key="choice-crash:555",
            chat_id=CHAT,
            message_id=555,
            topic_id=self.topic_id,
            agent_id=session.agent_id,
            session_id=session.session_id,
            session_generation=session.generation,
            model=session.model,
            effort=session.effort,
            payload_text="Yes",
            appended_user_text="Yes",
            quiet_ms=1000,
            max_ms=2000,
        )
        self.assertTrue(self.press("cb-2", "ch:1"))
        _, params = self.telegram.calls[-1]
        self.assertEqual(
            json.loads(str(params["reply_markup"]))["inline_keyboard"][0][0]["text"], "✓ Yes"
        )
        self.assertEqual(self.telegram.callbacks[-1], ("cb-2", "Отправлено: Yes"))

    def test_current_binding_cannot_reuse_an_old_keyboard(self) -> None:
        self.assertTrue(self.press("cb-1", "ch:0", keyboard_binding="0123456789ab"))
        self.assertEqual(self.forwarded, [])
        self.assertEqual(self.telegram.callbacks[-1], ("cb-1", "Выбор уже сделан"))

    def test_choices_from_an_earlier_session_are_refused(self) -> None:
        self.service.state.new_active_session(self.topic_id)
        self.assertTrue(self.press("cb-1", "ch:0"))
        self.assertEqual(self.forwarded, [])
        self.assertEqual(
            self.telegram.callbacks[-1], ("cb-1", "Эти варианты относятся к прошлой сессии")
        )
        self.assertEqual(self.telegram.calls, [])

    def test_unauthorized_sender_cannot_choose(self) -> None:
        self.assertFalse(self.press("cb-1", "ch:0", sender_id=777))
        self.assertEqual(self.forwarded, [])

    def test_choice_runs_as_an_ordinary_provider_turn(self) -> None:
        client = FakeClient()
        service = cast(Any, self.service)
        service.supervisor = FakeSupervisor(client)
        service._codex_client = None
        self.assertTrue(
            service.handle_update(
                choice_callback("cb-1", f"ch:0:{self.binding}", binding=self.binding)
            )
        )
        self.assertEqual(len(client.prompts), 1)
        self.assertIn("CURRENT USER TURN:\nYes", client.prompts[0])


if __name__ == "__main__":
    unittest.main()
