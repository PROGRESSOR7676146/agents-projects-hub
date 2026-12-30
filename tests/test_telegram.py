from __future__ import annotations

import io
import json
import socket
import ssl
import tempfile
import unittest
import urllib.error
from copy import deepcopy
from email.message import Message
from pathlib import Path
from unittest.mock import call as mock_call
from unittest.mock import patch

from hermes_codex_router.telegram import (
    TelegramBotApi,
    TelegramError,
    parse_direct_callback,
    parse_direct_message,
    parse_topic_callback,
    parse_topic_message,
)


class TelegramUpdateTests(unittest.TestCase):
    def test_silent_html_only_sets_notification_flag_when_requested(self) -> None:
        telegram = TelegramBotApi("123456:example")
        with patch.object(telegram, "call", return_value={"message_id": 7}) as api_call:
            telegram.send_html(-1001234567890, 77, "<i>Progress</i>", disable_notification=True)
            telegram.send_html(-1001234567890, 77, "<b>Done</b>")
        self.assertEqual(api_call.call_args_list[0].kwargs["disable_notification"], "true")
        self.assertNotIn("disable_notification", api_call.call_args_list[1].kwargs)

    def test_download_file_streams_verified_content_to_private_destination(self) -> None:
        content = b"fictional telegram content"

        class Response:
            def __init__(self) -> None:
                self.offset = 0

            def __enter__(self) -> "Response":
                return self

            def __exit__(self, *_args: object) -> None:
                pass

            def read(self, size: int) -> bytes:
                chunk = content[self.offset : self.offset + size]
                self.offset += len(chunk)
                return chunk

        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / "private" / "snapshot"
            telegram = TelegramBotApi(
                "123456:example",
                opener=lambda *_args, **_kwargs: Response(),
            )
            with patch.object(
                telegram,
                "call",
                return_value={"file_path": "documents/example.txt", "file_size": len(content)},
            ):
                downloaded = telegram.download_file(
                    "fictional-file-id", destination, max_bytes=1024
                )

            self.assertEqual(destination.read_bytes(), content)
            self.assertEqual(downloaded.path, destination)
            self.assertEqual(downloaded.size, len(content))
            self.assertEqual(destination.stat().st_mode & 0o777, 0o600)

    def test_download_file_rejects_unsafe_telegram_path_before_network_read(self) -> None:
        telegram = TelegramBotApi(
            "123456:example",
            opener=lambda *_args, **_kwargs: (_ for _ in ()).throw(
                AssertionError("download must not start")
            ),
        )
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(
                telegram,
                "call",
                return_value={"file_path": "../outside.txt", "file_size": 1},
            ),
        ):
            with self.assertRaisesRegex(TelegramError, "unsafe path"):
                telegram.download_file(
                    "fictional-file-id", Path(directory) / "snapshot", max_bytes=1024
                )

    def test_transport_failures_are_classified_without_exposing_request_secrets(self) -> None:
        cases = (
            (urllib.error.URLError(socket.gaierror("secret DNS detail")), "network_dns"),
            (urllib.error.URLError(socket.timeout("secret timeout detail")), "network_timeout"),
            (urllib.error.URLError(ssl.SSLError("secret TLS detail")), "network_tls"),
        )
        for failure, expected_class in cases:
            with self.subTest(expected_class=expected_class):
                telegram = TelegramBotApi(
                    "123456:super-secret-token",
                    opener=lambda *_args, **_kwargs: (_ for _ in ()).throw(failure),
                )
                with self.assertRaises(TelegramError) as raised:
                    telegram.call("getMe")
                error = raised.exception
                self.assertEqual(
                    (error.operation, error.failure_class), ("api_call", expected_class)
                )
                rendered = (
                    f"{error}\n{error.safe_detail(consecutive_failures=2, last_success=None)}"
                )
                self.assertNotIn("super-secret-token", rendered)
                self.assertNotIn("secret", rendered)
                self.assertTrue(error.__suppress_context__)

    def test_http_rejection_exposes_only_safe_status_and_retry_after(self) -> None:
        headers = Message()
        failure = urllib.error.HTTPError(
            "https://api.telegram.org/bot123456:super-secret-token/sendMessage",
            429,
            "secret rejection detail",
            headers,
            io.BytesIO(b'{"parameters":{"retry_after":17}}'),
        )
        telegram = TelegramBotApi(
            "123456:super-secret-token",
            opener=lambda *_args, **_kwargs: (_ for _ in ()).throw(failure),
        )
        with self.assertRaises(TelegramError) as raised:
            telegram.send_html(-1001234567890, 77, "hello")
        error = raised.exception
        self.assertEqual(
            (error.operation, error.failure_class, error.status_code, error.retry_after),
            ("send_message", "api_http", 429, 17),
        )
        rendered = f"{error}\n{error.safe_detail(consecutive_failures=1, last_success=None)}"
        self.assertNotIn("super-secret-token", rendered)
        self.assertNotIn("secret rejection detail", rendered)

    def test_exact_widget_refusal_is_kept_only_as_a_boolean(self) -> None:
        cases = (
            ("Bad Request: INPUT_MEDIA_WIDGET_NOT_ALLOWED", 400, True),
            ("Bad Request: INPUT_MEDIA_WIDGET_NOT_ALLOWED extra private-token", 400, False),
            ("Bad Request: chat not found", 400, False),
            ("Bad Request: INPUT_MEDIA_WIDGET_NOT_ALLOWED", 403, False),
        )
        for description, status, expected in cases:
            with self.subTest(description=description, status=status):
                document = {"ok": False, "error_code": status, "description": description}
                telegram = TelegramBotApi(
                    "123456:example",
                    opener=lambda *_args, document=document, **_kwargs: io.BytesIO(
                        json.dumps(document).encode()
                    ),
                )
                with self.assertRaises(TelegramError) as raised:
                    telegram.call("sendWidget", chat_id=42)
                self.assertIs(raised.exception.widget_not_allowed, expected)
                self.assertNotIn("private-token", repr(vars(raised.exception)))

    def test_http_widget_refusal_sets_the_same_boolean(self) -> None:
        body = {
            "ok": False,
            "error_code": 400,
            "description": "Bad Request: INPUT_MEDIA_WIDGET_NOT_ALLOWED",
        }
        failure = urllib.error.HTTPError(
            "https://api.telegram.org/bot123456:super-secret-token/sendWidget",
            400,
            "Bad Request",
            Message(),
            io.BytesIO(json.dumps(body).encode()),
        )
        telegram = TelegramBotApi(
            "123456:super-secret-token",
            opener=lambda *_args, **_kwargs: (_ for _ in ()).throw(failure),
        )
        with self.assertRaises(TelegramError) as raised:
            telegram.call("sendWidget", chat_id=42)
        self.assertEqual(
            (raised.exception.failure_class, raised.exception.status_code),
            ("api_rejection", 400),
        )
        self.assertTrue(raised.exception.widget_not_allowed)

    def test_untrusted_diagnostic_fields_fail_to_bounded_unknown_values(self) -> None:
        error = TelegramError(
            "safe failure",
            operation="poll;token=secret",
            failure_class="network_timeout;payload=secret",
            status_code=True,
            retry_after=True,
        )
        detail = error.safe_detail(
            consecutive_failures=1,
            last_success="2026-09-05T12:00:00+00:00;token=secret",
        )
        self.assertEqual((error.operation, error.failure_class), ("unknown", "unknown"))
        self.assertIsNone(error.status_code)
        self.assertIsNone(error.retry_after)
        self.assertNotIn("secret", detail)

    def test_chat_action_targets_forum_topic_and_general_without_fake_thread(self) -> None:
        telegram = TelegramBotApi("123456:example")
        with patch.object(telegram, "_call_with_timeout", return_value=True) as api_call:
            telegram.send_chat_action(-1001234567890, 77)
            telegram.send_chat_action(-1001234567890, 1)
        self.assertEqual(
            api_call.call_args_list,
            [
                mock_call(
                    "sendChatAction",
                    request_timeout=2,
                    chat_id=-1001234567890,
                    action="typing",
                    message_thread_id=77,
                ),
                mock_call(
                    "sendChatAction",
                    request_timeout=2,
                    chat_id=-1001234567890,
                    action="typing",
                ),
            ],
        )

    def test_create_forum_topic_returns_exact_thread_id(self) -> None:
        telegram = TelegramBotApi("123456:example")
        with patch.object(
            telegram,
            "call",
            return_value={"message_thread_id": 88, "name": "Saved work"},
        ) as api_call:
            self.assertEqual(telegram.create_forum_topic(-1001234567890, "Saved work"), 88)
        api_call.assert_called_once_with(
            "createForumTopic", chat_id=-1001234567890, name="Saved work"
        )

    def test_thinking_draft_targets_private_chat_and_topic(self) -> None:
        telegram = TelegramBotApi("123456:example")
        with patch.object(telegram, "_call_with_timeout", return_value=True) as api_call:
            telegram.send_message_draft(123456789, 77, draft_id=42)

        api_call.assert_called_once_with(
            "sendMessageDraft",
            request_timeout=2,
            chat_id=123456789,
            draft_id=42,
            text="",
            message_thread_id=77,
        )

    def test_thinking_draft_rejects_group_chat(self) -> None:
        telegram = TelegramBotApi("123456:example")
        with self.assertRaisesRegex(Exception, "private"):
            telegram.send_message_draft(-1001234567890, 1, draft_id=42)

    def test_bad_poll_entries_cannot_prove_an_empty_inbox_or_skip_an_update(self) -> None:
        from hermes_codex_router.telegram import TelegramError

        telegram = TelegramBotApi("123456:example")
        for page in ([None], [None, {"update_id": 2}]):
            with patch.object(telegram, "_call_with_timeout", return_value=page):
                with self.assertRaises(TelegramError):
                    telegram.updates(offset=None, timeout=0)

    def test_long_poll_adds_only_a_bounded_transport_margin(self) -> None:
        telegram = TelegramBotApi("123456:example")
        with patch.object(telegram, "_call_with_timeout", return_value=[]) as call:
            self.assertEqual(telegram.updates(offset=7, timeout=5), [])
        call.assert_called_once_with(
            "getUpdates",
            request_timeout=10,
            timeout=5,
            allowed_updates='["message", "callback_query"]',
            offset=7,
        )

    def test_ordinary_telegram_calls_use_shutdown_bounded_timeout(self) -> None:
        class Response:
            def __enter__(self) -> "Response":
                return self

            def __exit__(self, *_args: object) -> None:
                pass

            def read(self) -> bytes:
                return b'{"ok":true,"result":{}}'

        observed: list[float] = []

        def opener(_request: object, *, timeout: float) -> Response:
            observed.append(timeout)
            return Response()

        telegram = TelegramBotApi("123456:example", opener=opener)
        telegram.call("getMe")
        self.assertEqual(observed, [8])

    def test_accepts_human_text_in_supergroup_topic(self) -> None:
        parsed = parse_topic_message(
            {
                "update_id": 10,
                "message": {
                    "message_id": 20,
                    "message_thread_id": 77,
                    "is_topic_message": True,
                    "chat": {
                        "id": -1001234567890,
                        "type": "supergroup",
                        "title": "Example Project Alpha",
                    },
                    "from": {"id": 123456789, "is_bot": False},
                    "text": "pilot",
                },
            }
        )
        self.assertIsNotNone(parsed)
        assert parsed is not None
        self.assertEqual((parsed.chat_id, parsed.thread_id), (-1001234567890, 77))

    def test_rejects_non_numeric_topic_message_identity_fields(self) -> None:
        """Explicit malformed input must not normalize into an owner/topic binding."""
        update: dict[str, object] = {
            "update_id": 10,
            "message": {
                "message_id": 20,
                "message_thread_id": 77,
                "is_topic_message": True,
                "chat": {"id": -1001234567890, "type": "supergroup"},
                "from": {"id": 123456789, "is_bot": False},
                "text": "/delivery",
            },
        }
        mutations = (
            ("update_id", None, "10"),
            ("message", "message_id", "20"),
            ("message", "message_id", 0),
            ("message", "message_id", -1),
            ("message", "message_thread_id", "77"),
            ("message", "message_thread_id", True),
            ("message", "chat.id", "-1001234567890"),
            ("message", "from.id", True),
        )
        for container, field, value in mutations:
            with self.subTest(container=container, field=field, value=value):
                malformed = deepcopy(update)
                if container == "update_id":
                    malformed["update_id"] = value
                else:
                    message = malformed["message"]
                    assert isinstance(message, dict)
                    if field == "chat.id":
                        chat = message["chat"]
                        assert isinstance(chat, dict)
                        chat["id"] = value
                    elif field == "from.id":
                        sender = message["from"]
                        assert isinstance(sender, dict)
                        sender["id"] = value
                    else:
                        message[field] = value
                self.assertIsNone(parse_topic_message(malformed))

    def test_rejects_dm_non_topic_and_bot_messages(self) -> None:
        base = {
            "update_id": 10,
            "message": {
                "message_id": 20,
                "message_thread_id": 77,
                "is_topic_message": True,
                "chat": {"id": -1001234567890, "type": "supergroup"},
                "from": {"id": 123456789, "is_bot": True},
                "text": "loop",
            },
        }
        self.assertIsNone(parse_topic_message(base))
        base["message"]["from"]["is_bot"] = False
        base["message"]["chat"]["type"] = "private"
        self.assertIsNone(parse_topic_message(base))

    def test_accepts_private_message_only_when_chat_matches_sender(self) -> None:
        update = {
            "update_id": 16,
            "message": {
                "message_id": 25,
                "chat": {"id": 123456789, "type": "private"},
                "from": {"id": 123456789, "is_bot": False},
                "text": "hello",
            },
        }
        parsed = parse_direct_message(update)
        self.assertIsNotNone(parsed)
        assert parsed is not None
        self.assertEqual((parsed.chat_id, parsed.thread_id), (123456789, 1))
        update["message"]["chat"]["id"] = 987654321
        self.assertIsNone(parse_direct_message(update))

    def test_private_plain_reply_retains_notice_identity_without_forum_anchor(self) -> None:
        for reply_id in (1, 101):
            with self.subTest(reply_id=reply_id):
                update = {
                    "update_id": 16,
                    "message": {
                        "message_id": 25,
                        "chat": {"id": 123456789, "type": "private"},
                        "from": {"id": 123456789, "is_bot": False},
                        "text": "retry",
                        "reply_to_message": {
                            "message_id": reply_id,
                            "from": {"is_bot": True, "username": "example_codex_bot"},
                        },
                    },
                }
                parsed = parse_direct_message(update)
                assert parsed is not None
                self.assertEqual(parsed.reply_to_message_id, reply_id)
                self.assertIsNone(parsed.reply_to_username)
                update["message"]["quote"] = {"text": "Example selected quote"}
                quoted = parse_direct_message(update)
                assert quoted is not None
                self.assertIsNone(quoted.reply_to_message_id)
                self.assertIsNone(quoted.reply_to_username)

    def test_private_explicit_topic_anchor_is_not_a_notice_reply(self) -> None:
        update = {
            "update_id": 100,
            "message": {
                "message_id": 30,
                "chat": {"id": 123456789, "type": "private"},
                "from": {"id": 123456789},
                "message_thread_id": 77,
                "text": "retry",
                "reply_to_message": {
                    "message_id": 77,
                    "from": {"is_bot": True, "username": "example_codex_bot"},
                },
            },
        }
        parsed = parse_direct_message(update)
        assert parsed is not None
        self.assertIsNone(parsed.reply_to_message_id)
        self.assertIsNone(parsed.reply_to_username)
        update["message"]["reply_to_message"]["message_id"] = 101
        notice = parse_direct_message(update)
        assert notice is not None
        self.assertEqual(notice.reply_to_message_id, 101)
        self.assertIsNone(notice.reply_to_username)

    def test_accepts_private_callback_only_when_chat_matches_sender(self) -> None:
        parsed = parse_direct_callback(
            {
                "update_id": 17,
                "callback_query": {
                    "id": "callback-direct",
                    "from": {"id": 123456789},
                    "data": "new:cancel:session",
                    "message": {
                        "message_id": 26,
                        "chat": {"id": 123456789, "type": "private"},
                    },
                },
            }
        )
        self.assertIsNotNone(parsed)

    def test_general_forum_topic_gets_stable_local_id(self) -> None:
        parsed = parse_topic_message(
            {
                "update_id": 11,
                "message": {
                    "message_id": 21,
                    "chat": {
                        "id": -1001234567890,
                        "type": "supergroup",
                        "title": "Example Project Alpha",
                        "is_forum": True,
                    },
                    "from": {"id": 123456789, "is_bot": False},
                    "text": "/pilot",
                },
            }
        )
        self.assertIsNotNone(parsed)
        assert parsed is not None
        self.assertEqual(parsed.thread_id, 1)

    def test_extracts_bot_author_from_real_telegram_reply(self) -> None:
        parsed = parse_topic_message(
            {
                "update_id": 13,
                "message": {
                    "message_id": 22,
                    "chat": {
                        "id": -1001234567890,
                        "type": "supergroup",
                        "title": "Example Project Beta",
                        "is_forum": True,
                    },
                    "from": {"id": 123456789, "is_bot": False},
                    "text": "relax, this is a connection test",
                    "reply_to_message": {
                        "message_id": 21,
                        "from": {
                            "id": 8752263516,
                            "is_bot": True,
                            "username": "example_antigravity_bot",
                        },
                        "text": "previous bot answer",
                    },
                },
            }
        )
        self.assertIsNotNone(parsed)
        assert parsed is not None
        self.assertEqual(parsed.reply_to_username, "example_antigravity_bot")

    def test_forum_topic_anchor_is_not_treated_as_a_reply_to_its_bot_author(self) -> None:
        parsed = parse_topic_message(
            {
                "update_id": 131,
                "message": {
                    "message_id": 23,
                    "message_thread_id": 77,
                    "is_topic_message": True,
                    "chat": {
                        "id": -1001234567890,
                        "type": "supergroup",
                        "title": "Example Project Beta",
                        "is_forum": True,
                    },
                    "from": {"id": 123456789, "is_bot": False},
                    "text": "second part of a burst",
                    "reply_to_message": {
                        "message_id": 77,
                        "from": {
                            "id": 8752263516,
                            "is_bot": True,
                            "username": "example_codex_bot",
                        },
                        "text": "topic created",
                    },
                },
            }
        )

        self.assertIsNotNone(parsed)
        assert parsed is not None
        self.assertIsNone(parsed.reply_to_username)

    def test_text_quote_is_not_mistaken_for_telegram_reply(self) -> None:
        parsed = parse_topic_message(
            {
                "update_id": 14,
                "message": {
                    "message_id": 23,
                    "chat": {
                        "id": -1001234567890,
                        "type": "supergroup",
                        "title": "Example Project Beta",
                        "is_forum": True,
                    },
                    "from": {"id": 123456789, "is_bot": False},
                    "text": "> previous bot answer\nrelax",
                },
            }
        )
        self.assertIsNotNone(parsed)
        assert parsed is not None
        self.assertIsNone(parsed.reply_to_username)

    def test_manually_selected_telegram_quote_stays_with_active_agent(self) -> None:
        parsed = parse_topic_message(
            {
                "update_id": 15,
                "message": {
                    "message_id": 24,
                    "chat": {
                        "id": -1001234567890,
                        "type": "supergroup",
                        "title": "Example Project Beta",
                        "is_forum": True,
                    },
                    "from": {"id": 123456789, "is_bot": False},
                    "text": "commenting on this quote",
                    "reply_to_message": {
                        "message_id": 21,
                        "from": {
                            "id": 8752263516,
                            "is_bot": True,
                            "username": "example_antigravity_bot",
                        },
                        "text": "long previous bot answer",
                    },
                    "quote": {
                        "text": "selected fragment",
                        "position": 0,
                        "is_manual": True,
                    },
                },
            }
        )
        self.assertIsNotNone(parsed)
        assert parsed is not None
        self.assertIsNone(parsed.reply_to_username)

    def test_marks_modern_and_legacy_forwards_as_quoted_context(self) -> None:
        modern = {
            "update_id": 16,
            "message": {
                "message_id": 25,
                "chat": {
                    "id": -1001234567890,
                    "type": "supergroup",
                    "title": "Example Project Beta",
                    "is_forum": True,
                },
                "from": {"id": 123456789, "is_bot": False},
                "text": "/stop",
                "forward_origin": {
                    "type": "user",
                    "sender_user": {"id": 8752263516, "is_bot": True},
                    "date": 1788220000,
                },
            },
        }
        legacy = {
            "update_id": 17,
            "message": {
                "message_id": 26,
                "chat": {
                    "id": -1001234567890,
                    "type": "supergroup",
                    "title": "Example Project Beta",
                    "is_forum": True,
                },
                "from": {"id": 123456789, "is_bot": False},
                "text": "/model",
                "forward_sender_name": "Example Bot",
                "forward_date": 1788220000,
            },
        }

        parsed_modern = parse_topic_message(modern)
        parsed_legacy = parse_topic_message(legacy)

        self.assertIsNotNone(parsed_modern)
        self.assertIsNotNone(parsed_legacy)
        assert parsed_modern is not None and parsed_legacy is not None
        self.assertTrue(parsed_modern.is_forwarded)
        self.assertTrue(parsed_legacy.is_forwarded)

    def test_parses_inline_model_callback(self) -> None:
        parsed = parse_topic_callback(
            {
                "update_id": 12,
                "callback_query": {
                    "id": "callback-1",
                    "from": {"id": 123456789},
                    "data": "model:gpt-5.6-sol",
                    "message": {
                        "message_id": 90,
                        "message_thread_id": 73,
                        "chat": {"id": -1001234567890, "type": "supergroup"},
                    },
                },
            }
        )
        self.assertIsNotNone(parsed)
        assert parsed is not None
        self.assertEqual(parsed.data, "model:gpt-5.6-sol")
        self.assertEqual(parsed.thread_id, 73)

    def test_rejects_non_numeric_callback_identity_fields(self) -> None:
        """An explicit malformed topic identity must not become a bound callback."""
        update: dict[str, object] = {
            "update_id": 12,
            "callback_query": {
                "id": "callback-1",
                "from": {"id": 123456789},
                "data": "model:gpt-5.6-sol",
                "message": {
                    "message_id": 90,
                    "message_thread_id": 73,
                    "chat": {"id": -1001234567890, "type": "supergroup"},
                },
            },
        }
        mutations = (
            ("from", "id", True),
            ("message", "message_id", "90"),
            ("message", "message_id", 0),
            ("message", "message_id", -1),
            ("message", "message_thread_id", "73"),
            ("message", "message_thread_id", True),
            ("message", "chat.id", "-1001234567890"),
        )
        for container, field, value in mutations:
            with self.subTest(container=container, field=field, value=value):
                malformed = deepcopy(update)
                callback = malformed["callback_query"]
                assert isinstance(callback, dict)
                target = callback[container]
                assert isinstance(target, dict)
                if field == "chat.id":
                    chat = target["chat"]
                    assert isinstance(chat, dict)
                    chat["id"] = value
                else:
                    target[field] = value
                self.assertIsNone(parse_topic_callback(malformed))

    def test_send_document_multipart(self) -> None:
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tempdir:
            file_path = Path(tempdir) / "output.md"
            file_path.write_text("# Title\nData", encoding="utf-8")

            telegram = TelegramBotApi("123456:example")
            with patch.object(
                telegram, "_call_multipart", return_value={"message_id": 999}
            ) as api_call:
                message_id = telegram.send_document(
                    -1001234567890, 77, file_path, caption="<b>Artifact</b>"
                )
                self.assertEqual(message_id, 999)
                api_call.assert_called_once()
                call_args = api_call.call_args
                self.assertEqual(call_args[0][0], "sendDocument")
                self.assertEqual(call_args[1]["fields"]["chat_id"], "-1001234567890")
                self.assertEqual(call_args[1]["fields"]["message_thread_id"], "77")
                self.assertEqual(call_args[1]["fields"]["caption"], "<b>Artifact</b>")
                self.assertIn("document", call_args[1]["files"])
                self.assertEqual(call_args[1]["files"]["document"][0], "output.md")

    def test_send_document_rejects_unsafe_upload_filename(self) -> None:
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tempdir:
            file_path = Path(tempdir) / "safe.md"
            file_path.write_text("safe", encoding="utf-8")
            telegram = TelegramBotApi("123456:example")
            with self.assertRaises(TelegramError):
                telegram.send_document(
                    -1001234567890,
                    77,
                    file_path,
                    file_name='unsafe"\r\nInjected.md',
                )


if __name__ == "__main__":
    unittest.main()
