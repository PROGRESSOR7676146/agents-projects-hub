"""Tests for Bot API 10.5 private-chat topics, Antigravity usage, and personal session widget."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
import zlib
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

from hermes_codex_router.antigravity_stream import VisibleStream
from hermes_codex_router.antigravity_usage import (
    AntigravityUsageStatus,
    TranscriptBoundary,
    antigravity_usage_footer_details,
    antigravity_usage_from_metadata,
    antigravity_usage_metadata_json,
    read_transcript_usage,
)
from hermes_codex_router.hub_config import load_provider_service_config
from hermes_codex_router.outbox_sender import TelegramOutboxSender
from hermes_codex_router.personal_session_widget import (
    PERSONAL_WIDGET_HTML,
    PersonalWidgetSnapshot,
    build_personal_widget_snapshot,
    personal_widget_caption,
    personal_widget_chat_data,
    render_personal_widget_fallback_html,
)
from hermes_codex_router.service import ProjectHubService
from hermes_codex_router.telegram import (
    TelegramBotApi,
    TelegramError,
    parse_direct_message,
    parse_topic_rename,
)
from tests.git_fixtures import init_git_root
from tests.test_controller_identity import FakeTelegram


class PrivateTopicsBotApiTests(unittest.TestCase):
    def test_parse_direct_message_captures_private_topic_name_without_polluting_replies(
        self,
    ) -> None:
        update = {
            "update_id": 101,
            "message": {
                "message_id": 55,
                "message_thread_id": 17,
                "is_topic_message": True,
                "chat": {"id": 42, "type": "private"},
                "from": {"id": 42, "is_bot": False},
                "text": "Собери сводку по архитектуре",
                "reply_to_message": {
                    "message_id": 17,
                    "message_thread_id": 17,
                    "chat": {"id": 42, "type": "private"},
                    "from": {"id": 42, "is_bot": False},
                    "forum_topic_created": {"name": "Архитектура API"},
                },
            },
        }
        msg = parse_direct_message(update)
        assert msg is not None
        self.assertEqual(msg.thread_id, 17)
        self.assertEqual(msg.topic_name, "Архитектура API")
        self.assertIsNone(msg.reply_to_message_id)

    def test_parse_topic_rename_supports_private_chat_only_when_personal_enabled(self) -> None:
        update = {
            "update_id": 102,
            "message": {
                "message_id": 56,
                "message_thread_id": 17,
                "chat": {"id": 42, "type": "private"},
                "from": {"id": 42, "is_bot": False},
                "forum_topic_edited": {"name": "Релиз 10.5"},
            },
        }
        self.assertIsNone(parse_topic_rename(update))
        rename = parse_topic_rename(update, personal=True)
        assert rename is not None
        self.assertEqual((rename.chat_id, rename.thread_id, rename.sender_id), (42, 17, 42))
        self.assertEqual(rename.title, "Релиз 10.5")

    def test_create_forum_topic_allows_positive_private_chat_id_and_set_my_settings(self) -> None:
        api = TelegramBotApi("123456:example-token")
        calls: list[tuple[str, dict[str, Any]]] = []

        def fake_call(method: str, **params: Any) -> Any:
            calls.append((method, params))
            if method == "createForumTopic":
                return {"message_thread_id": 19, "name": params["name"]}
            if method == "setMySettings":
                return True
            raise AssertionError(method)

        with patch.object(api, "call", side_effect=fake_call):
            thread_id = api.create_forum_topic(42, "  Новая   тема  ")
            self.assertEqual(thread_id, 19)
            api.set_my_settings(
                has_topics_enabled=True,
                allows_users_to_create_topics=True,
                has_topic_sidebar=True,
            )
        self.assertEqual(calls[0], ("createForumTopic", {"chat_id": 42, "name": "Новая тема"}))
        self.assertEqual(
            calls[1],
            (
                "setMySettings",
                {
                    "has_topics_enabled": "true",
                    "allows_users_to_create_topics": "true",
                    "has_topic_sidebar": "true",
                },
            ),
        )
        with self.assertRaises(TelegramError):
            api.create_forum_topic(0, "Bad")
        with self.assertRaises(TelegramError):
            api.set_my_settings()


class AntigravityUsageTests(unittest.TestCase):
    def test_missing_final_step_and_untrusted_fields_do_not_become_telemetry(self) -> None:
        from hermes_codex_router.antigravity_usage import AntigravityUsageObserver

        observer = AntigravityUsageObserver()
        observer.observe_step(1, {"step_type": "agent_response", "usage": {"input_tokens": 13}})
        observer.observe_step(2, {"step_type": "agent_response", "state": "DONE"})
        observer.observe_result({"usage": {"input_tokens": 999}})
        self.assertIsNone(observer.summary())
        raw = antigravity_usage_metadata_json(
            {"last_context": 12, "last_output": True, "response": "private"}
        )
        self.assertEqual(antigravity_usage_from_metadata(raw), {"last_context": 12})
        self.assertIsNone(antigravity_usage_metadata_json({"last_context": False}))

    def test_chat_data_always_terminates_and_fits_utf8(self) -> None:
        from dataclasses import replace

        snap = PersonalWidgetSnapshot(
            1,
            1,
            "я" * 70,
            "Занят",
            "executing",
            "model",
            0,
            "н/д",
            None,
            "н/д",
            None,
            ("🚀" * 700,),
        )
        # A stalled reduction must fail immediately, never hang test discovery.
        dumps = json.dumps
        seen = set()

        def encode(*args: Any, **kwargs: Any) -> str:
            data = dumps(*args, **kwargs)
            if len(data.encode()) > 1024:
                self.assertNotIn(data, seen)
                seen.add(data)
            return data

        with patch("hermes_codex_router.personal_session_widget.json.dumps", side_effect=encode):
            data = personal_widget_chat_data(snap)
        self.assertLessEqual(len(data.encode()), 1024)
        self.assertEqual(json.loads(data)["s"], "Занят")
        worst = "\x00" * 300
        data = personal_widget_chat_data(
            replace(
                snap,
                topic_title="A",
                state_label=worst,
                agent_line=worst,
                context_label=worst,
                quota_label=worst,
                badges=(),
            )
        )
        self.assertLessEqual(len(data.encode()), 1024)
        self.assertIsInstance(json.loads(data)["b"], list)

    def test_visible_stream_captures_last_step_usage_without_summing_turns(self) -> None:
        stream = VisibleStream("conv-1", None)
        events = [
            {"event": "init", "conversation_id": "conv-1"},
            {
                "event": "step_update",
                "step_update": {
                    "conversation_id": "conv-1",
                    "step_index": 1,
                    "step_type": "agent_response",
                    "state": "DONE",
                    "text_delta": "Проверяю",
                    "usage": {
                        "input_tokens": 12000,
                        "cache_read_tokens": 4000,
                        "output_tokens": 300,
                    },
                },
            },
            {
                "event": "step_update",
                "step_update": {
                    "conversation_id": "conv-1",
                    "step_index": 2,
                    "step_type": "tool",
                    "state": "DONE",
                },
            },
            {
                "event": "step_update",
                "step_update": {
                    "conversation_id": "conv-1",
                    "step_index": 3,
                    "step_type": "agent_response",
                    "state": "DONE",
                    "text_delta": "Готово",
                    "usage": {
                        "input_tokens": 3200,
                        "cache_read_tokens": 18800,
                        "output_tokens": 450,
                    },
                },
            },
            {
                "event": "result",
                "result": {
                    "conversation_id": "conv-1",
                    "status": "SUCCESS",
                    "response": "Проверяю\nГотово",
                },
            },
        ]
        for item in events:
            stream.accept(json.dumps(item).encode("utf-8"))
        assert stream.result is not None
        usage = stream.usage
        assert isinstance(usage, dict)
        self.assertEqual(usage["last_context"], 22000)
        self.assertEqual(usage["last_output"], 450)
        self.assertEqual(usage["requests"], 2)
        meta = antigravity_usage_metadata_json(usage)
        parsed = antigravity_usage_from_metadata(meta)
        self.assertEqual(parsed, usage)
        footer = antigravity_usage_footer_details(usage)
        self.assertEqual(footer["Context"], "22k (last request)")

    def test_read_transcript_usage_reads_bounded_tail_from_runtime_home(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            conv = "00000000-0000-4000-8000-000000000001"
            logs = (
                home / ".gemini" / "antigravity-cli" / "brain" / conv / ".system_generated" / "logs"
            )
            logs.mkdir(parents=True)
            transcript = logs / "transcript.jsonl"
            lines = [
                json.dumps(
                    {
                        "step_index": 1,
                        "type": "PLANNER_RESPONSE",
                        "status": "DONE",
                        "input_tokens": 15000,
                        "cache_read_tokens": 0,
                        "output_tokens": 500,
                    }
                ),
                json.dumps(
                    {
                        "step_index": 4,
                        "type": "PLANNER_RESPONSE",
                        "status": "DONE",
                        "input_tokens": 2800,
                        "cache_read_tokens": 54200,
                        "output_tokens": 700,
                    }
                ),
            ]
            transcript.write_text("\n".join(lines) + "\n", encoding="utf-8")
            boundary = TranscriptBoundary.before(home, conv)
            assert boundary is not None
            self.assertIsNone(read_transcript_usage(home, conv, boundary))
            with transcript.open("a") as handle:
                handle.write(lines[0] + "\n")
            os.utime(transcript, ns=(boundary.started_ns, boundary.started_ns + 1))
            appended = read_transcript_usage(home, conv, boundary)
            assert appended is not None
            self.assertEqual(appended["last_context"], 15000)
            self.assertIsNone(read_transcript_usage(home, "other", boundary))
            transcript.write_text("\n".join(lines) + "\n", encoding="utf-8")
            summary = read_transcript_usage(home, conv)
            assert summary is not None
            self.assertEqual(summary["last_context"], 57000)
            self.assertEqual(summary["last_output"], 700)
            self.assertIsNone(read_transcript_usage(home, "../escape"))
            transcript.write_text(
                lines[-1] + "\n" + '{"type":"PLANNER_RESPONSE","status":"DONE"}\n'
            )
            self.assertIsNone(read_transcript_usage(home, conv))
            transcript.unlink()
            transcript.symlink_to(home / "unrelated")
            (home / "unrelated").write_text(lines[-1] + "\n")
            self.assertIsNone(read_transcript_usage(home, conv))
            transcript.unlink()
            os.mkfifo(transcript)
            self.assertIsNone(read_transcript_usage(home, conv))


class PersonalWidgetFakeTelegram(FakeTelegram):
    def __init__(self, *, bot_id: int, allow_widget: bool = True) -> None:
        super().__init__()
        self.bot_id = bot_id
        self.allow_widget = allow_widget
        self.api_calls: list[tuple[str, dict[str, Any]]] = []

    def call(self, method: str, **params: Any) -> Any:
        self.api_calls.append((method, dict(params)))
        if method == "sendMessage":
            self.sent.append(
                (
                    params["chat_id"],
                    params.get("message_thread_id", 1),
                    params["text"],
                    json.loads(params["reply_markup"]),
                )
            )
            return {
                "message_id": 1,
                "message_thread_id": params.get("message_thread_id", 1),
                "chat": {"type": "private", "id": params["chat_id"]},
                "from": {"id": self.bot_id, "is_bot": True},
            }
        if method == "sendWidget":
            if not self.allow_widget:
                raise TelegramError(
                    "Telegram API HTTP 400: Bad Request: INPUT_MEDIA_WIDGET_NOT_ALLOWED",
                    operation="api_call",
                    failure_class="api_rejection",
                    status_code=400,
                    widget_not_allowed=True,
                )
            return {
                "message_id": 501,
                "message_thread_id": params.get("message_thread_id", 1),
                "chat": {"type": "private", "id": int(params["chat_id"])},
                "from": {"id": self.bot_id, "is_bot": True},
            }
        if method in {"editMessageWidgetData", "pinChatMessage"}:
            return True
        if method == "editMessageCaption":
            return {
                "message_id": int(params["message_id"]),
                "chat": {"type": "private", "id": int(params["chat_id"])},
                "from": {"id": self.bot_id, "is_bot": True},
            }
        if method == "editMessageText":
            return {
                "message_id": params["message_id"],
                "message_thread_id": self.sent[-1][1],
                "chat": {"type": "private", "id": params["chat_id"]},
                "from": {"id": self.bot_id, "is_bot": True},
            }
        raise AssertionError(f"unexpected Telegram API method: {method}")


class PersonalSessionWidgetEndToEndTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.path = self.base / "hub.json"
        project = self.base / "project"
        init_git_root(project)
        registry = self.base / "registry.json"
        registry.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "allowed_roots": [str(project)],
                    "projects": [
                        {
                            "project_id": "example",
                            "root": str(project),
                            "display_name": "Example",
                            "topic_name": "Example",
                        }
                    ],
                }
            )
        )
        hub_token = self.base / "hub-token"
        hub_token.write_text("9001:example-hub-secret")
        hub_token.chmod(0o600)
        agy_token = self.base / "agy-token"
        agy_token.write_text("777001:example-agy-secret")
        agy_token.chmod(0o600)
        agy_root = self.base / "antigravity"
        init_git_root(agy_root)
        agy_root.chmod(0o700)
        self.quota_cache = self.base / "quota-cache.json"
        self.status_state = self.base / "status-state.json"
        now_ts = datetime.now(timezone.utc).timestamp()
        reset_ts = int(now_ts + 3 * 3600)
        self.quota_cache.write_text(
            json.dumps(
                {
                    "timestamp": now_ts,
                    "scope": {"email": "acct@example.com"},
                    "models": {
                        "gemini-3.8-flash": {
                            "remaining_percentage": 80,
                            "reset_time": datetime.fromtimestamp(
                                reset_ts, timezone.utc
                            ).isoformat(),
                        }
                    },
                }
            )
        )
        self.status_state.write_text(
            json.dumps({"timestamp": now_ts, "model": "gemini-3.8-flash (low)"})
        )
        self.quota_cache.chmod(0o600)
        self.status_state.chmod(0o600)
        acp_exe = self.base / "fake-acp"
        acp_exe.write_bytes(b"\x7fELFstub")
        acp_exe.chmod(0o700)
        acp_env = self.base / "acp.env"
        acp_env.write_text("ANTHROPIC_BASE_URL=http://127.0.0.1:8317\nANTHROPIC_AUTH_TOKEN=test\n")
        acp_env.chmod(0o600)
        runtime_home = self.base / "agy-home"
        runtime_home.mkdir()
        runtime_home.chmod(0o700)
        self.doc: dict[str, Any] = {
            "schema_version": 1,
            "owner_user_ids": [42],
            "registry_path": str(registry),
            "state_path": str(self.base / "state.db"),
            "projects": [{"project_id": "example", "telegram_chat_id": -1001234567890}],
            "direct_message_project_id": "example",
            "dispatch_mode": "queue",
            "queue_runtime": "external",
            "outbox_runtime": "external",
            "session_handoff": True,
            "external_worker_agent_ids": ["antigravity"],
            "hub_bot": {
                "telegram_username": "example_hub_bot",
                "token_file": str(hub_token),
                "telegram_user_id": 9001,
            },
            "provider_telemetry": {
                "antigravity": {
                    "quota_cache": str(self.quota_cache),
                    "status_state": str(self.status_state),
                }
            },
            "agents": [
                {
                    "agent_id": "antigravity",
                    "display_name": "Antigravity",
                    "runtime": "antigravity",
                    "telegram_username": "example_agy_bot",
                    "token_file": str(agy_token),
                    "default_model": "gemini-3.8-flash",
                    "default_effort": "low",
                    "runtime_home": str(runtime_home),
                    "acp_executable": str(acp_exe),
                    "acp_route_environment": str(acp_env),
                    "acp_questions": True,
                }
            ],
            "personal_chats": [
                {
                    "agent_id": "antigravity",
                    "owner_user_id": 42,
                    "bot_user_id": 777001,
                    "root": str(agy_root),
                    "device": agy_root.stat().st_dev,
                    "inode": agy_root.stat().st_ino,
                }
            ],
        }
        self.path.write_text(json.dumps(self.doc))

    def open_service(self) -> ProjectHubService:
        config = load_provider_service_config(self.path, "antigravity")
        with patch("hermes_codex_router.service.TelegramBotApi", FakeTelegram):
            service = ProjectHubService(
                config, ingress_identity="antigravity", direct_messages_only=True
            )
        self.addCleanup(service.close)
        return service

    def test_profile1_html_and_chat_data_respect_telegram_widget_limits_and_omit_fake_fast(
        self,
    ) -> None:
        raw_html = PERSONAL_WIDGET_HTML.encode("utf-8")
        compressed = zlib.compress(raw_html, level=9)
        self.assertLessEqual(len(raw_html), 32768)
        self.assertLessEqual(len(compressed), 4096)
        for forbidden in ("<input", "<select", "<progress", "<meter", "100vh", "position:sticky"):
            self.assertNotIn(forbidden, PERSONAL_WIDGET_HTML.replace(" ", ""))

        service = self.open_service()
        assert service.personal is not None
        # Send message in private-chat topic #17 with forum_topic_created anchor
        self.assertTrue(
            service.handle_update(
                {
                    "update_id": 1,
                    "message": {
                        "message_id": 10,
                        "message_thread_id": 17,
                        "is_topic_message": True,
                        "chat": {"id": 42, "type": "private"},
                        "from": {"id": 42, "is_bot": False},
                        "text": "Подготовь спецификацию виджета",
                        "reply_to_message": {
                            "message_id": 17,
                            "message_thread_id": 17,
                            "chat": {"id": 42, "type": "private"},
                            "from": {"id": 42, "is_bot": False},
                            "forum_topic_created": {"name": "Виджет сессии"},
                        },
                    },
                }
            )
        )
        topic = service.state.find_topic(service.personal.chat_id, 17)
        assert topic is not None
        self.assertEqual(topic.title, "Виджет сессии")

        # Rename private-chat topic #17 via Bot API 10.5 forum_topic_edited
        self.assertTrue(
            service.handle_update(
                {
                    "update_id": 2,
                    "message": {
                        "message_id": 11,
                        "message_thread_id": 17,
                        "chat": {"id": 42, "type": "private"},
                        "from": {"id": 42, "is_bot": False},
                        "forum_topic_edited": {"name": "Пульс сессии 10.5"},
                    },
                }
            )
        )
        renamed = service.state.find_topic(service.personal.chat_id, 17)
        assert renamed is not None
        self.assertEqual(renamed.title, "Пульс сессии 10.5")

        # Complete the turn with passive Antigravity usage metadata
        job = service.state.lease_provider_job("antigravity", "worker-1")
        assert job is not None and job.lease_token is not None
        service.state.mark_provider_job_executing(job.job_id, job.lease_token)
        usage_json = antigravity_usage_metadata_json(
            {"requests": 2, "last_context": 48200, "last_output": 610}
        )
        service.state.commit_provider_result(
            job.job_id,
            job.lease_token,
            visible_response="Готово.",
            sender_agent_id="antigravity",
            telegram_html="Готово.",
            safe_metadata_json=usage_json,
        )
        active = service.state.active_session(renamed.topic_id)
        assert active is not None
        self.assertEqual(
            AntigravityUsageStatus(service.state).last_usage(active.session_id),
            {"requests": 2, "last_context": 48200, "last_output": 610},
        )
        status_decision = service._command_orchestrator().status(renamed, None)
        self.assertIn("Context 48k (last request)", status_decision.text)

        now = datetime.now(timezone.utc)
        snap = build_personal_widget_snapshot(
            service.config, service.state, topic_id=renamed.topic_id, now=now
        )
        self.assertEqual(snap.topic_title, "Пульс сессии 10.5")
        self.assertIn("48k", snap.context_label)
        self.assertEqual(snap.quota_percent, 80)
        self.assertIn("ACP Steer", snap.badges)
        self.assertIn("Вопросы", snap.badges)
        self.assertIn("PDF·XLSX·IMG", snap.badges)
        self.assertIn("Handoff", snap.badges)
        for badge in snap.badges:
            self.assertNotIn("/fast", badge.casefold())
            self.assertNotIn("fast", badge.casefold())

        chat_data = personal_widget_chat_data(snap)
        self.assertLessEqual(len(chat_data.encode("utf-8")), 1024)
        caption = personal_widget_caption(snap)
        self.assertIn("Пульс сессии 10.5", caption)
        fallback_html = render_personal_widget_fallback_html(snap, prepared_at=now)
        self.assertIn("Пульс сессии 10.5", fallback_html)
        self.assertIn("ACP Steer", fallback_html)
        self.assertNotIn("/fast", fallback_html.casefold())

    def _request(self, service: ProjectHubService, mid: int, thread: int, command: str) -> bool:
        return service.handle_update(
            {
                "update_id": mid,
                "message": {
                    "message_id": mid,
                    "message_thread_id": thread,
                    "chat": {"id": 42, "type": "private"},
                    "from": {"id": 42, "is_bot": False},
                    "text": command,
                },
            }
        )

    def test_widget_rejects_wrong_address_and_delegated_chat_without_model(self) -> None:
        service = self.open_service()
        assert service.personal
        for mid, extra in enumerate(
            (
                {"business_connection_id": "example"},
                {"via_bot": {}},
                {"text": "/widget@someoneelse"},
                {"guest_query_id": "example"},
            ),
            start=17,
        ):
            self.assertFalse(
                service.handle_update(
                    {
                        "update_id": mid,
                        "message": {
                            "message_id": mid,
                            "message_thread_id": 29,
                            "from": {"id": 42, "is_bot": False},
                            "chat": {"id": 42, "type": "private"},
                            "text": "/widget",
                            **extra,
                        },
                    }
                )
            )
        self.assertIsNone(
            service.state._connection.execute("SELECT 1 FROM topic_panels").fetchone()
        )
        self.assertIsNone(
            service.state._connection.execute("SELECT 1 FROM provider_jobs").fetchone()
        )

    def test_ambiguous_widget_send_is_not_replayed_after_restart(self) -> None:
        service = self.open_service()
        bot = PersonalWidgetFakeTelegram(bot_id=777001)
        self.assertTrue(self._request(service, 10, 17, "/widget pin"))
        now = datetime.now(timezone.utc) + timedelta(seconds=5)
        with patch.object(
            bot, "call", side_effect=TelegramError("unknown", failure_class="invalid_response")
        ) as call:
            for _ in range(2):
                sender = TelegramOutboxSender(
                    service.config,
                    telegram_bots=cast(Any, {"antigravity": bot, "hub": FakeTelegram()}),
                )
                try:
                    sender.run_cycle(now=now)
                    now += timedelta(minutes=10)
                finally:
                    sender.close()
            self.assertEqual(call.call_count, 1)
        self.assertEqual(bot.sent, [])
        row = service.state._connection.execute(
            "SELECT state FROM topic_panel_operations"
        ).fetchone()
        self.assertEqual(row[0], "unknown")

    def test_late_receipt_cannot_pin_an_old_card_or_consume_new_pin(self) -> None:
        service = self.open_service()
        bot = PersonalWidgetFakeTelegram(bot_id=777001)
        sender = TelegramOutboxSender(
            service.config, telegram_bots=cast(Any, {"antigravity": bot, "hub": FakeTelegram()})
        )
        self.addCleanup(sender.close)
        self.assertTrue(self._request(service, 10, 17, "/widget pin"))
        call = bot.call

        def replace_in_flight(method: str, **params: Any) -> Any:
            result = call(method, **params)
            if method == "sendWidget":
                self.assertTrue(self._request(service, 11, 17, "/widget off"))
                self.assertTrue(self._request(service, 12, 17, "/widget pin"))
            return result

        now = datetime.now(timezone.utc) + timedelta(seconds=5)
        with patch.object(bot, "call", side_effect=replace_in_flight):
            sender.run_cycle(now=now)
        self.assertEqual([c[0] for c in bot.api_calls], ["sendWidget"])
        for _ in range(4):
            now += timedelta(seconds=2)
            sender.run_cycle(now=now)
        self.assertEqual(
            [c[0] for c in bot.api_calls], ["sendWidget", "sendWidget", "pinChatMessage"]
        )
        self.assertFalse(self._request(service, 12, 17, "/widget pin"))

    def test_fallback_scoped_to_instance_and_wrong_thread_receipt_never_replayed(self) -> None:
        service = self.open_service()
        bot = PersonalWidgetFakeTelegram(bot_id=777001, allow_widget=False)
        sender = TelegramOutboxSender(
            service.config, telegram_bots=cast(Any, {"antigravity": bot, "hub": FakeTelegram()})
        )
        self.addCleanup(sender.close)
        self.assertTrue(self._request(service, 10, 17, "/widget"))
        now = datetime.now(timezone.utc) + timedelta(seconds=5)
        for _ in range(3):
            sender.run_cycle(now=now)
            now += timedelta(seconds=2)
        self.assertEqual(len(bot.sent), 1)
        bot.allow_widget = True
        self.assertTrue(self._request(service, 11, 18, "/widget pin"))
        call = bot.call

        def wrong_thread(method: str, **params: Any) -> Any:
            result = call(method, **params)
            if method == "sendWidget":
                result["message_thread_id"] = 17
            return result

        with patch.object(bot, "call", side_effect=wrong_thread):
            for _ in range(5):
                sender.run_cycle(now=now)
                now += timedelta(minutes=2)
        self.assertEqual([c[0] for c in bot.api_calls], ["sendWidget", "sendMessage", "sendWidget"])
        self.assertEqual(len(bot.sent), 1)

    def test_personal_widget_command_sends_native_widget_and_falls_back_to_html_card(self) -> None:
        service = self.open_service()
        assert service.personal is not None
        # Open widget in private topic #23 via /widget
        self.assertTrue(
            service.handle_update(
                {
                    "update_id": 10,
                    "message": {
                        "message_id": 20,
                        "message_thread_id": 23,
                        "chat": {"id": 42, "type": "private"},
                        "from": {"id": 42, "is_bot": False},
                        "text": "/widget",
                    },
                }
            )
        )
        # First test native sendWidget success in private topic #23
        agy_bot = PersonalWidgetFakeTelegram(bot_id=777001, allow_widget=True)
        hub_bot = FakeTelegram()
        sender = TelegramOutboxSender(
            service.config,
            telegram_bots=cast(Any, {"antigravity": agy_bot, "hub": hub_bot}),
        )
        self.addCleanup(sender.close)
        now = datetime.now(timezone.utc) + timedelta(seconds=5)
        for _ in range(5):
            sender.run_cycle(now=now)
            now += timedelta(seconds=2)
        widget_sends = [c for c in agy_bot.api_calls if c[0] == "sendWidget"]
        self.assertEqual(len(widget_sends), 1)
        self.assertEqual(widget_sends[0][1]["chat_id"], 42)
        self.assertEqual(widget_sends[0][1]["message_thread_id"], 23)
        self.assertEqual([c for c in agy_bot.api_calls if c[0] == "pinChatMessage"], [])

        # Enqueue work in topic #23 so the next cycle edits the existing widget in place
        self.assertTrue(
            service.handle_update(
                {
                    "update_id": 100,
                    "message": {
                        "message_id": 120,
                        "message_thread_id": 23,
                        "chat": {"id": 42, "type": "private"},
                        "from": {"id": 42, "is_bot": False},
                        "text": "Продолжай задачу в теме 23",
                    },
                }
            )
        )
        now += timedelta(minutes=2)
        for _ in range(4):
            sender.run_cycle(now=now)
            now += timedelta(seconds=2)
        edits = [c for c in agy_bot.api_calls if c[0] == "editMessageWidgetData"]
        self.assertEqual(len(edits), 1)
        self.assertEqual((edits[0][1]["chat_id"], edits[0][1]["message_id"]), (42, 501))

        # /widget off stops updates in topic #23 without affecting other topics
        self.assertTrue(
            service.handle_update(
                {
                    "update_id": 101,
                    "message": {
                        "message_id": 121,
                        "message_thread_id": 23,
                        "chat": {"id": 42, "type": "private"},
                        "from": {"id": 42, "is_bot": False},
                        "text": "/widget off",
                    },
                }
            )
        )

        # Now test automatic fallback to HTML card when Telegram rejects sendWidget
        self.assertTrue(
            service.handle_update(
                {
                    "update_id": 11,
                    "message": {
                        "message_id": 21,
                        "message_thread_id": 29,
                        "chat": {"id": 42, "type": "private"},
                        "from": {"id": 42, "is_bot": False},
                        "text": "/widget",
                    },
                }
            )
        )
        fallback_bot = PersonalWidgetFakeTelegram(bot_id=777001, allow_widget=False)
        sender2 = TelegramOutboxSender(
            service.config,
            telegram_bots=cast(Any, {"antigravity": fallback_bot, "hub": FakeTelegram()}),
        )
        self.addCleanup(sender2.close)
        for _ in range(6):
            sender2.run_cycle(now=now)
            now += timedelta(seconds=2)
        # One rejected sendWidget attempt followed by an HTML card send in topic #29!
        self.assertEqual(len([c for c in fallback_bot.api_calls if c[0] == "sendWidget"]), 1)
        topic29_html = [s for s in fallback_bot.sent if s[0] == 42 and s[1] == 29]
        self.assertEqual(len(topic29_html), 1)
        self.assertIn("Пульс сессии", topic29_html[0][2])

        # Use the actual keyboard delivered by the fallback, including its prefix.
        keyboard = cast(dict[str, Any], topic29_html[0][3])
        data = keyboard["inline_keyboard"][0][0]["callback_data"]

        def press(mid: int, author: int) -> bool:
            return service.handle_update(
                {
                    "update_id": 12,
                    "callback_query": {
                        "id": "cb-refresh",
                        "from": {"id": 42, "is_bot": False},
                        "data": data,
                        "message": {
                            "message_id": mid,
                            "message_thread_id": 29,
                            "from": {"id": author, "is_bot": True},
                            "chat": {"id": 42, "type": "private"},
                        },
                    },
                }
            )

        def requested() -> bool:
            return bool(
                service.state._connection.execute(
                    "SELECT refresh_requested_at FROM topic_panels WHERE thread_id=29"
                ).fetchone()[0]
            )

        self.assertFalse(press(1, 777002))
        self.assertTrue(press(2, 777001))
        self.assertFalse(requested())
        self.assertTrue(press(1, 777001))
        self.assertTrue(requested())
        self.assertTrue(self._request(service, 409, 29, "Сделай ещё один шаг"))
        for tick in range(5):
            sender2.run_cycle(now=now + timedelta(minutes=2, seconds=tick * 2))
        self.assertFalse(requested())
        self.assertEqual([m for m, _ in fallback_bot.api_calls].count("editMessageText"), 1)
        self.assertTrue(self._request(service, 410, 29, "/widget off"))
        self.assertTrue(press(1, 777001))
        self.assertFalse(requested())


if __name__ == "__main__":
    unittest.main()
