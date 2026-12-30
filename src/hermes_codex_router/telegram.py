from __future__ import annotations

import hashlib
import io
import json
import mimetypes
import os
import re
import socket
import ssl
import threading
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from .reply_choices import parse_choice_callback
from .telegram_quoted_context import forward_origin_label, reply_context
from .telegram_transport import (
    _InitialConnectNotSent,
    document_upload_timeout,
    urlopen_once,
    urlopen_with_send_proof,
)

TELEGRAM_HEALTH_FAILURE_THRESHOLD = 3
TELEGRAM_FILE_DOWNLOAD_TIMEOUT_SECONDS = 60.0


class TelegramError(RuntimeError):
    _OPERATIONS = frozenset(
        {
            "unknown",
            "api_call",
            "poll",
            "send_message",
            "send_document",
            "get_file",
            "download_file",
            "chat_action",
            "message_draft",
            "answer_callback",
        }
    )
    _FAILURE_CLASSES = frozenset(
        {
            "unknown",
            "api_http",
            "api_rejection",
            "network_timeout",
            "network_dns",
            "network_tls",
            "network_io",
            "invalid_response",
            "unexpected_transport",
            "local_validation",
            "local_io",
            "unexpected_client",
        }
    )

    def __init__(
        self,
        message: str,
        *,
        operation: str = "unknown",
        failure_class: str = "unknown",
        status_code: int | None = None,
        retry_after: int | None = None,
        private_chat_unavailable: bool = False,
        message_not_modified: bool = False,
        topic_unavailable: bool = False,
        widget_not_allowed: bool = False,
    ) -> None:
        super().__init__(message)
        self.operation = operation if operation in self._OPERATIONS else "unknown"
        self.failure_class = failure_class if failure_class in self._FAILURE_CLASSES else "unknown"
        self.status_code = (
            status_code
            if isinstance(status_code, int)
            and not isinstance(status_code, bool)
            and 100 <= status_code <= 599
            else None
        )
        self.private_chat_unavailable = (
            private_chat_unavailable is True
            and self.failure_class == "api_rejection"
            and self.status_code in (400, 403)
        )
        # A proven edit rejection: the message already shows exactly this request.
        self.message_not_modified = (
            message_not_modified is True
            and self.failure_class == "api_rejection"
            and self.status_code == 400
        )
        # A proven refusal: Telegram does not let this bot send widgets.
        self.widget_not_allowed = (
            widget_not_allowed is True
            and self.failure_class == "api_rejection"
            and self.status_code == 400
        )
        self.topic_unavailable = (
            topic_unavailable is True
            and self.operation in {"send_message", "send_document"}
            and self.failure_class == "api_rejection"
            and self.status_code == 400
        )
        self.retry_after = (
            retry_after
            if isinstance(retry_after, int)
            and not isinstance(retry_after, bool)
            and 0 <= retry_after <= 86_400
            else None
        )

    @property
    def signature(self) -> tuple[str, str, int | None]:
        # retry_after is intentionally excluded: a changing server hint must
        # not turn one outage into an event stream.
        return self.operation, self.failure_class, self.status_code

    @property
    def health_code(self) -> str:
        return f"telegram_{self.operation}_{self.failure_class}"[:128]

    def safe_detail(self, *, consecutive_failures: int, last_success: str | None) -> str:
        safe_last_success = (
            last_success
            if last_success is not None
            and len(last_success) <= 64
            and re.fullmatch(r"[0-9T:.+\-Z]+", last_success) is not None
            else "none"
        )
        fields = [
            f"operation={self.operation}",
            f"class={self.failure_class}",
            f"consecutive_failures={max(1, consecutive_failures)}",
            f"last_success={safe_last_success}",
        ]
        if self.status_code is not None:
            fields.append(f"status={self.status_code}")
        if self.retry_after is not None:
            fields.append(f"retry_after={self.retry_after}")
        return ";".join(fields)


class _TelegramNotSentError(TelegramError):
    """Native socket creation failed before any HTTP transmission in this call."""


def has_native_not_sent_proof(error: Exception) -> bool:
    return isinstance(error, _TelegramNotSentError) and error.status_code is None


def _operation(method: str) -> str:
    return {
        "getUpdates": "poll",
        "sendMessage": "send_message",
        "sendDocument": "send_document",
        "getFile": "get_file",
        "downloadFile": "download_file",
        "sendChatAction": "chat_action",
        "sendMessageDraft": "message_draft",
        "answerCallbackQuery": "answer_callback",
    }.get(method, "api_call")


def _retry_after(document: object) -> int | None:
    if not isinstance(document, dict):
        return None
    parameters = document.get("parameters")
    value = parameters.get("retry_after") if isinstance(parameters, dict) else None
    return (
        value
        if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 86_400
        else None
    )


def _rejection_status(document: object) -> int | None:
    if not isinstance(document, dict) or document.get("ok") is not False:
        return None
    status = document.get("error_code")
    return status if type(status) is int and 400 <= status <= 599 else None


def _topic_unavailable(document: object) -> bool:
    # Never retain error descriptions or infer a deleted topic from a generic 400.
    return isinstance(document, dict) and document.get("description") in (
        "Bad Request: message thread not found",
        "Bad Request: TOPIC_CLOSED",
        "Bad Request: TOPIC_DELETED",
    )


def _private_chat_unavailable(document: object, status: int | None) -> bool:
    """Keep only a boolean from exact, known Telegram descriptions."""
    if not isinstance(document, dict):
        return False
    description = document.get("description")
    if not isinstance(description, str):
        return False
    return (status, description) in {
        (403, "Forbidden: bot can't initiate conversation with a user"),
        (403, "Forbidden: bot was blocked by the user"),
        (400, "Bad Request: chat not found"),
        (403, "Forbidden: user is deactivated"),
    }


def _message_not_modified(document: object, status: int | None) -> bool:
    """Keep only a boolean from Telegram's exact unchanged-edit description."""
    if not isinstance(document, dict) or status != 400:
        return False
    description = document.get("description")
    return isinstance(description, str) and description.startswith(
        "Bad Request: message is not modified"
    )


def _widget_not_allowed(document: object, status: int | None) -> bool:
    """Keep only a boolean from Telegram's exact widget refusal."""
    return (
        isinstance(document, dict)
        and status == 400
        and document.get("description") == "Bad Request: INPUT_MEDIA_WIDGET_NOT_ALLOWED"
    )


def _api_result(method: str, document: object) -> Any:
    if isinstance(document, dict) and document.get("ok") is True:
        return document.get("result")
    status = _rejection_status(document)
    raise TelegramError(
        "Telegram API did not return a successful result",
        operation=_operation(method),
        failure_class="api_rejection" if status is not None else "invalid_response",
        status_code=status,
        retry_after=_retry_after(document),
        topic_unavailable=_topic_unavailable(document),
        private_chat_unavailable=_private_chat_unavailable(document, status),
        message_not_modified=_message_not_modified(document, status),
        widget_not_allowed=_widget_not_allowed(document, status),
    )


def _transport_error(
    method: str, exc: Exception, *, native_send_proof: bool = False
) -> TelegramError:
    operation = _operation(method)
    status_code: int | None = None
    retry_after: int | None = None
    private_chat_unavailable = False
    message_not_modified = False
    topic_unavailable = False
    widget_not_allowed = False
    not_sent = (
        native_send_proof
        and isinstance(exc, urllib.error.URLError)
        and isinstance(exc.reason, _InitialConnectNotSent)
    )
    if isinstance(exc, urllib.error.HTTPError):
        status_code = exc.code if 100 <= exc.code <= 599 else None
        try:
            document = json.loads(exc.read(8192))
        except Exception:
            document = None
        retry_after = _retry_after(document)
        rejected = _rejection_status(document)
        failure_class = (
            "api_rejection"
            if rejected == status_code
            and rejected is not None
            and rejected < 500
            and rejected != 408
            else "api_http"
        )
        topic_unavailable = _topic_unavailable(document)
        private_chat_unavailable = failure_class == "api_rejection" and _private_chat_unavailable(
            document, status_code
        )
        message_not_modified = failure_class == "api_rejection" and _message_not_modified(
            document, status_code
        )
        widget_not_allowed = failure_class == "api_rejection" and _widget_not_allowed(
            document, status_code
        )
    elif isinstance(exc, urllib.error.URLError):
        reason = exc.reason.error if isinstance(exc.reason, _InitialConnectNotSent) else exc.reason
        if isinstance(reason, (TimeoutError, socket.timeout)):
            failure_class = "network_timeout"
        elif isinstance(reason, socket.gaierror):
            failure_class = "network_dns"
        elif isinstance(reason, ssl.SSLError):
            failure_class = "network_tls"
        else:
            failure_class = "network_io"
    elif isinstance(exc, (TimeoutError, socket.timeout)):
        failure_class = "network_timeout"
    elif isinstance(exc, ssl.SSLError):
        failure_class = "network_tls"
    elif isinstance(exc, OSError):
        failure_class = "network_io"
    elif isinstance(exc, (json.JSONDecodeError, UnicodeError)):
        failure_class = "invalid_response"
    else:
        failure_class = "unexpected_transport"
    error_type = _TelegramNotSentError if not_sent else TelegramError
    return error_type(
        "Telegram transport request failed",
        operation=operation,
        failure_class=failure_class,
        status_code=status_code,
        retry_after=retry_after,
        private_chat_unavailable=private_chat_unavailable,
        message_not_modified=message_not_modified,
        topic_unavailable=topic_unavailable,
        widget_not_allowed=widget_not_allowed,
    )


@dataclass(frozen=True, slots=True)
class IncomingAttachment:
    kind: str
    file_id: str
    file_unique_id: str
    file_name: str | None
    mime_type: str | None
    file_size: int | None


@dataclass(frozen=True, slots=True)
class DownloadedTelegramFile:
    path: Path
    size: int
    sha256: str


@dataclass(frozen=True, slots=True)
class TopicMessage:
    update_id: int
    message_id: int
    chat_id: int
    thread_id: int
    chat_title: str
    sender_id: int
    text: str
    reply_to_username: str | None = None
    reply_to_message_id: int | None = None
    reply_to_sender_id: int | None = None
    is_forwarded: bool = False
    text_source: str = "text"
    attachments: tuple[IncomingAttachment, ...] = ()
    media_group_id: str | None = None
    quote_text: str | None = None
    unavailable_materials: tuple[str, ...] = ()
    # Display name from the topic's creation anchor; never identity.
    topic_name: str | None = None
    # Lower-priority quoted context (REQ-UX-009); never routing or authority.
    reply_context: str | None = None
    forward_origin: str | None = None


@dataclass(frozen=True, slots=True)
class TopicRename:
    """An owner-visible forum topic rename; the title is display metadata only."""

    chat_id: int
    thread_id: int
    sender_id: int
    title: str


def _topic_title(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    title = " ".join(value.split())[:128]
    return title or None


def is_topic_edit(update: dict[str, Any]) -> bool:
    """A forum topic edit service message; it is never ordinary input."""
    message = update.get("message")
    return isinstance(message, dict) and "forum_topic_edited" in message


def parse_topic_rename(update: dict[str, Any], *, personal: bool = False) -> TopicRename | None:
    """Telegram posts `forum_topic_edited` in the renamed topic, General included.

    Only an absent thread ID means General; any other value must be a positive
    integer. Icon-only or malformed edits yield None.
    """
    message = update.get("message")
    if not isinstance(message, dict):
        return None
    edited, chat, sender = (message.get(key) for key in ("forum_topic_edited", "chat", "from"))
    raw_thread_id = message.get("message_thread_id")
    if (
        not isinstance(edited, dict)
        or not isinstance(chat, dict)
        or not isinstance(sender, dict)
        or type(sender.get("id")) is not int
        or type(chat.get("id")) is not int
        or (title := _topic_title(edited.get("name"))) is None
    ):
        return None
    is_group_forum = chat.get("type") == "supergroup" and bool(chat.get("is_forum"))
    is_private_topic = (
        personal
        and chat.get("type") == "private"
        and sender.get("is_bot") is False
        and chat["id"] > 0
        and chat["id"] == sender["id"]
        and not any(
            k in message
            for k in ("guest_query_id", "business_connection_id", "via_bot", "sender_chat")
        )
    )
    if not (is_group_forum or is_private_topic):
        return None
    if "message_thread_id" not in message:
        thread_id = 1
    elif type(raw_thread_id) is int and raw_thread_id > 0:
        thread_id = raw_thread_id
    else:
        return None
    return TopicRename(chat["id"], thread_id, sender["id"], title)


@dataclass(frozen=True, slots=True)
class TopicCallback:
    callback_id: str
    message_id: int
    chat_id: int
    thread_id: int
    sender_id: int
    data: str
    message_sender_username: str | None = None
    message_sender_id: int | None = None
    choice_labels: tuple[str, ...] = ()
    choice_data: tuple[str, ...] = ()


def _choice_buttons(message: dict[str, Any]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Read Hub choice labels and their exact callback data from the pressed message."""
    markup = message.get("reply_markup")
    rows = markup.get("inline_keyboard") if isinstance(markup, dict) else None
    if not isinstance(rows, list):
        return (), ()
    labels: list[str] = []
    data: list[str] = []
    bindings: set[str] = set()
    for row in rows:
        for button in row if isinstance(row, list) else ():
            value = button.get("callback_data") if isinstance(button, dict) else None
            parsed = parse_choice_callback(value) if isinstance(value, str) else None
            text = button.get("text") if isinstance(button, dict) else None
            if parsed is None or parsed[0] != len(labels) or not isinstance(text, str):
                return (), ()
            bindings.add(parsed[1])
            labels.append(text)
            data.append(str(value))
    # Every button of one choice message carries the same session binding.
    return (tuple(labels), tuple(data)) if len(bindings) == 1 else ((), ())


class _InternalSyntheticTopicUpdate(dict[str, Any]):
    """Process-local callback command route, never a decoded Telegram update."""


def _telegram_nonnegative_int(value: object) -> int:
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return 0


def _incoming_materials(
    message: dict[str, Any],
) -> tuple[tuple[IncomingAttachment, ...], tuple[str, ...]]:
    attachments: list[IncomingAttachment] = []
    unavailable: list[str] = []
    document = message.get("document")
    if isinstance(document, dict):
        file_id = document.get("file_id")
        unique_id = document.get("file_unique_id")
        size = document.get("file_size")
        if (
            isinstance(file_id, str)
            and 1 <= len(file_id) <= 512
            and isinstance(unique_id, str)
            and 1 <= len(unique_id) <= 512
        ):
            attachments.append(
                IncomingAttachment(
                    kind="document",
                    file_id=file_id,
                    file_unique_id=unique_id,
                    file_name=(
                        str(document["file_name"])
                        if isinstance(document.get("file_name"), str)
                        else None
                    ),
                    mime_type=(
                        str(document["mime_type"])[:256]
                        if isinstance(document.get("mime_type"), str)
                        else None
                    ),
                    file_size=(
                        size
                        if isinstance(size, int) and not isinstance(size, bool) and size >= 0
                        else None
                    ),
                )
            )
        else:
            unavailable.append("document metadata is incomplete")
    photos = message.get("photo")
    if isinstance(photos, list) and photos:
        candidates = [
            item
            for item in photos
            if isinstance(item, dict)
            and isinstance(item.get("file_id"), str)
            and 1 <= len(str(item.get("file_id"))) <= 512
            and isinstance(item.get("file_unique_id"), str)
            and 1 <= len(str(item.get("file_unique_id"))) <= 512
        ]
        if candidates:
            photo = max(
                candidates,
                key=lambda item: (
                    _telegram_nonnegative_int(item.get("file_size")),
                    _telegram_nonnegative_int(item.get("width"))
                    * _telegram_nonnegative_int(item.get("height")),
                ),
            )
            size = photo.get("file_size")
            attachments.append(
                IncomingAttachment(
                    kind="photo",
                    file_id=str(photo["file_id"]),
                    file_unique_id=str(photo["file_unique_id"]),
                    file_name=None,
                    mime_type="image/jpeg",
                    file_size=(
                        size
                        if isinstance(size, int) and not isinstance(size, bool) and size >= 0
                        else None
                    ),
                )
            )
        else:
            unavailable.append("photo metadata is incomplete")
    for field, label in (
        ("animation", "animation"),
        ("audio", "audio"),
        ("video", "video"),
        ("video_note", "video note"),
        ("voice", "voice message"),
        ("sticker", "sticker"),
    ):
        if field in message:
            unavailable.append(f"{label} input is not supported")
    return tuple(attachments), tuple(unavailable)


def _message_text(message: dict[str, Any], *, has_material: bool) -> tuple[str, str] | None:
    text = message.get("text")
    if isinstance(text, str):
        return text, "text"
    caption = message.get("caption")
    if isinstance(caption, str):
        return caption, "caption"
    if has_material:
        return "", "none"
    return None


def _selected_quote(message: dict[str, Any]) -> str | None:
    quote = message.get("quote")
    text = quote.get("text") if isinstance(quote, dict) else None
    if not isinstance(text, str) or not text.strip():
        return None
    return text.strip()[:4000]


def _reply_address(
    message: dict[str, Any], *, topic_anchor: object = None
) -> tuple[str | None, int | None, int | None]:
    """Plain Reply addressing; selected quotes and forum roots stay context."""
    reply = message.get("reply_to_message")
    if not isinstance(reply, dict) or isinstance(message.get("quote"), dict):
        return None, None, None
    message_id = reply.get("message_id")
    if type(message_id) is not int or message_id <= 0 or message_id == topic_anchor:
        return None, None, None
    author = reply.get("from")
    if not isinstance(author, dict) or author.get("is_bot") is not True:
        return None, message_id, None
    username = author["username"] if isinstance(author.get("username"), str) else None
    sender_id = author["id"] if type(author.get("id")) is int and author["id"] > 0 else None
    return username, message_id, sender_id


def _topic_anchor_name(message: dict[str, Any], thread_id: object) -> str | None:
    """Messages in a topic reply to its creation anchor, which carries the name."""
    reply = message.get("reply_to_message")
    if not isinstance(reply, dict) or reply.get("message_id") != thread_id:
        return None
    created = reply.get("forum_topic_created")
    return _topic_title(created.get("name")) if isinstance(created, dict) else None


def parse_topic_message(update: dict[str, Any]) -> TopicMessage | None:
    """Parse an external topic message.

    Callback controls use a negative, process-local message identity so they
    cannot collide with a real Telegram message. Only the service constructs
    the private update subclass for that already-authorized route; decoded
    transport input still requires a positive Telegram message ID.
    """
    message = update.get("message")
    if not isinstance(message, dict):
        return None
    chat = message.get("chat")
    sender = message.get("from")
    if not isinstance(sender, dict) or sender.get("is_bot"):
        return None
    attachments, unavailable_materials = _incoming_materials(message)
    parsed_text = _message_text(message, has_material=bool(attachments or unavailable_materials))
    raw_thread_id = message.get("message_thread_id")
    if "message_thread_id" not in message:
        thread_id = 1
    elif type(raw_thread_id) is int and raw_thread_id > 0:
        thread_id = raw_thread_id
    else:
        return None
    reply_to_username, reply_to_message_id, reply_to_sender_id = _reply_address(
        message, topic_anchor=raw_thread_id
    )
    is_forwarded = isinstance(message.get("forward_origin"), dict) or any(
        key in message
        for key in (
            "forward_from",
            "forward_from_chat",
            "forward_sender_name",
            "forward_date",
        )
    )
    if (
        not isinstance(chat, dict)
        or chat.get("type") != "supergroup"
        or (not message.get("is_topic_message") and not chat.get("is_forum"))
        or (
            (type(update.get("update_id")) is not int or update["update_id"] < 0)
            and type(update) is not _InternalSyntheticTopicUpdate
        )
        or type(message.get("message_id")) is not int
        or (
            message["message_id"] <= 0
            and not (type(update) is _InternalSyntheticTopicUpdate and message["message_id"] < 0)
        )
        or type(chat.get("id")) is not int
        or chat["id"] == 0
        or type(sender.get("id")) is not int
        or sender["id"] <= 0
        or parsed_text is None
    ):
        return None
    return TopicMessage(
        update_id=update["update_id"],
        message_id=message["message_id"],
        chat_id=chat["id"],
        thread_id=thread_id,
        chat_title=str(chat.get("title") or chat["id"]),
        sender_id=sender["id"],
        text=parsed_text[0],
        reply_to_username=reply_to_username,
        reply_to_message_id=reply_to_message_id,
        reply_to_sender_id=reply_to_sender_id,
        is_forwarded=is_forwarded,
        text_source=parsed_text[1],
        attachments=attachments,
        topic_name=_topic_anchor_name(message, raw_thread_id),
        media_group_id=(
            str(message["media_group_id"])[:256]
            if isinstance(message.get("media_group_id"), str)
            else None
        ),
        quote_text=_selected_quote(message),
        unavailable_materials=unavailable_materials,
        reply_context=reply_context(message, sender_id=sender["id"], topic_anchor=raw_thread_id),
        forward_origin=forward_origin_label(message, sender_id=sender["id"]),
    )


def parse_direct_message(update: dict[str, Any]) -> TopicMessage | None:
    """Parse an owner-to-bot private message without treating groups as DMs."""
    message = update.get("message")
    if not isinstance(message, dict) or message.get("from", {}).get("is_bot"):
        return None
    chat = message.get("chat")
    sender = message.get("from")
    attachments, unavailable_materials = _incoming_materials(message)
    parsed_text = _message_text(message, has_material=bool(attachments or unavailable_materials))
    if (
        not isinstance(chat, dict)
        or chat.get("type") != "private"
        or not isinstance(chat.get("id"), int)
        or not isinstance(sender, dict)
        or not isinstance(sender.get("id"), int)
        or chat["id"] != sender["id"]
        or parsed_text is None
    ):
        return None
    raw_thread_id = message.get("message_thread_id")
    # Private Reply IDs support exact saved notices, without changing provider
    # addressing. An explicit private-topic root remains only an anchor.
    _, reply_to_message_id, reply_to_sender_id = _reply_address(message, topic_anchor=raw_thread_id)
    return TopicMessage(
        update_id=int(update["update_id"]),
        message_id=int(message["message_id"]),
        chat_id=int(chat["id"]),
        thread_id=raw_thread_id if isinstance(raw_thread_id, int) else 1,
        chat_title="Direct",
        sender_id=int(sender["id"]),
        text=parsed_text[0],
        reply_to_username=None,
        reply_to_message_id=reply_to_message_id,
        reply_to_sender_id=reply_to_sender_id,
        is_forwarded=isinstance(message.get("forward_origin"), dict)
        or any(
            key in message
            for key in (
                "forward_from",
                "forward_from_chat",
                "forward_sender_name",
                "forward_date",
            )
        ),
        text_source=parsed_text[1],
        attachments=attachments,
        topic_name=_topic_anchor_name(message, raw_thread_id),
        media_group_id=(
            str(message["media_group_id"])[:256]
            if isinstance(message.get("media_group_id"), str)
            else None
        ),
        quote_text=_selected_quote(message),
        unavailable_materials=unavailable_materials,
    )


def parse_topic_callback(update: dict[str, Any]) -> TopicCallback | None:
    callback = update.get("callback_query")
    if not isinstance(callback, dict):
        return None
    message = callback.get("message")
    sender = callback.get("from")
    data = callback.get("data")
    callback_id = callback.get("id")
    if not isinstance(message, dict) or not isinstance(sender, dict):
        return None
    chat = message.get("chat")
    if (
        not isinstance(chat, dict)
        or chat.get("type") != "supergroup"
        or type(sender.get("id")) is not int
        or sender["id"] <= 0
        or type(message.get("message_id")) is not int
        or message["message_id"] <= 0
        or type(chat.get("id")) is not int
        or chat["id"] == 0
        or not isinstance(data, str)
        or not isinstance(callback_id, str)
    ):
        return None
    raw_thread_id = message.get("message_thread_id")
    if "message_thread_id" not in message:
        thread_id = 1
    elif type(raw_thread_id) is int and raw_thread_id > 0:
        thread_id = raw_thread_id
    else:
        return None
    message_author = message.get("from")
    message_sender_username = (
        message_author["username"]
        if isinstance(message_author, dict)
        and message_author.get("is_bot") is True
        and isinstance(message_author.get("username"), str)
        else None
    )
    message_sender_id = (
        message_author["id"]
        if isinstance(message_author, dict)
        and message_author.get("is_bot") is True
        and type(message_author.get("id")) is int
        and message_author["id"] > 0
        else None
    )
    choices = _choice_buttons(message) if message_sender_id is not None else ((), ())
    return TopicCallback(
        callback_id=callback_id,
        message_id=message["message_id"],
        chat_id=chat["id"],
        thread_id=thread_id,
        sender_id=sender["id"],
        data=data,
        message_sender_username=message_sender_username,
        message_sender_id=message_sender_id,
        choice_labels=choices[0],
        choice_data=choices[1],
    )


def parse_direct_callback(
    update: dict[str, Any], *, personal: bool = False
) -> TopicCallback | None:
    callback = update.get("callback_query")
    if not isinstance(callback, dict):
        return None
    message = callback.get("message")
    sender = callback.get("from")
    if not isinstance(message, dict) or not isinstance(sender, dict):
        return None
    chat = message.get("chat")
    data = callback.get("data")
    callback_id = callback.get("id")
    if (
        not isinstance(chat, dict)
        or chat.get("type") != "private"
        or not isinstance(chat.get("id"), int)
        or not isinstance(sender.get("id"), int)
        or chat["id"] != sender["id"]
        or not isinstance(data, str)
        or not isinstance(callback_id, str)
    ):
        return None
    raw_thread_id = message.get("message_thread_id")
    message_author = message.get("from")
    message_sender_username = (
        message_author["username"]
        if isinstance(message_author, dict)
        and message_author.get("is_bot") is True
        and isinstance(message_author.get("username"), str)
        else None
    )
    message_sender_id = (
        message_author["id"]
        if isinstance(message_author, dict)
        and message_author.get("is_bot") is True
        and type(message_author.get("id")) is int
        and message_author["id"] > 0
        else None
    )
    choices = _choice_buttons(message) if personal and message_sender_id is not None else ((), ())
    return TopicCallback(
        choice_labels=choices[0],
        choice_data=choices[1],
        callback_id=callback_id,
        message_id=int(message["message_id"]),
        chat_id=int(chat["id"]),
        thread_id=raw_thread_id if isinstance(raw_thread_id, int) else 1,
        sender_id=int(sender["id"]),
        data=data,
        message_sender_username=message_sender_username,
        message_sender_id=message_sender_id,
    )


def _within(exchange: Callable[[], Any], seconds: float) -> Any:
    """Run one HTTP exchange under a total deadline.

    Socket timeouts bound each operation, not the whole exchange. A late
    exchange is abandoned, never awaited or repeated; it is reported as a
    timeout, so a possibly sent request stays unknown.
    """
    outcome: list[Any] = []
    failure: list[BaseException] = []

    def run() -> None:
        try:
            outcome.append(exchange())
        except BaseException as error:  # re-raised in the caller's thread
            failure.append(error)

    worker = threading.Thread(target=run, name="telegram-exchange", daemon=True)
    worker.start()
    worker.join(seconds)
    if worker.is_alive():
        raise TimeoutError("Telegram exchange exceeded its total deadline")
    if failure:
        raise failure[0]
    return outcome[0]


class TelegramBotApi:
    def __init__(
        self,
        token: str,
        *,
        opener: Callable[..., Any] = urlopen_with_send_proof,
    ) -> None:
        if not token.strip() or ":" not in token or "\n" in token:
            raise TelegramError("invalid bot token")
        normalized_token = token.strip()
        self._base = f"https://api.telegram.org/bot{normalized_token}/"
        self._file_base = f"https://api.telegram.org/file/bot{normalized_token}/"
        self._opener = opener

    def download_file(
        self,
        file_id: str,
        destination: Path,
        *,
        max_bytes: int,
    ) -> DownloadedTelegramFile:
        if not file_id or len(file_id) > 512 or not 1 <= max_bytes <= 2**31:
            raise TelegramError(
                "invalid file download request",
                operation="download_file",
                failure_class="local_validation",
            )
        if destination.is_symlink():
            raise TelegramError(
                "unsafe file download destination",
                operation="download_file",
                failure_class="local_io",
            )
        result = self.call("getFile", file_id=file_id)
        if not isinstance(result, dict):
            raise TelegramError(
                "getFile returned an invalid result",
                operation="get_file",
                failure_class="invalid_response",
            )
        reported_size = result.get("file_size")
        if reported_size is not None and (
            not isinstance(reported_size, int)
            or isinstance(reported_size, bool)
            or reported_size < 0
        ):
            raise TelegramError(
                "getFile returned an invalid size",
                operation="get_file",
                failure_class="invalid_response",
            )
        if (
            isinstance(reported_size, int)
            and not isinstance(reported_size, bool)
            and reported_size > max_bytes
        ):
            raise TelegramError(
                "Telegram file exceeds the configured download limit",
                operation="download_file",
                failure_class="local_validation",
            )
        file_path = result.get("file_path")
        if not isinstance(file_path, str) or not file_path or len(file_path) > 1024:
            raise TelegramError(
                "getFile did not return a safe path",
                operation="get_file",
                failure_class="invalid_response",
            )
        decoded_path = urllib.parse.unquote(file_path)
        parsed_path = urllib.parse.urlsplit(decoded_path)
        segments = decoded_path.split("/")
        if (
            parsed_path.scheme
            or parsed_path.netloc
            or parsed_path.query
            or parsed_path.fragment
            or decoded_path.startswith("/")
            or any(not segment or segment in {".", ".."} for segment in segments)
            or "\\" in decoded_path
            or any(ord(character) < 32 or ord(character) == 127 for character in decoded_path)
        ):
            raise TelegramError(
                "getFile returned an unsafe path",
                operation="get_file",
                failure_class="invalid_response",
            )
        resolved = destination.expanduser().resolve(strict=False)
        resolved.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(resolved.parent, 0o700)
        partial = resolved.with_name(f".{resolved.name}.{uuid.uuid4().hex}.part")
        request = urllib.request.Request(
            self._file_base + urllib.parse.quote(decoded_path, safe="/._-"),
            method="GET",
        )
        digest = hashlib.sha256()
        size = 0
        try:
            with (
                self._opener(request, timeout=TELEGRAM_FILE_DOWNLOAD_TIMEOUT_SECONDS) as response,
                partial.open("xb") as output,
            ):
                os.chmod(partial, 0o600)
                while True:
                    chunk = response.read(64 * 1024)
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > max_bytes:
                        raise TelegramError(
                            "Telegram file exceeds the configured download limit",
                            operation="download_file",
                            failure_class="local_validation",
                        )
                    output.write(chunk)
                    digest.update(chunk)
                output.flush()
                os.fsync(output.fileno())
            if reported_size is not None and reported_size != size:
                raise TelegramError(
                    "downloaded Telegram file size does not match metadata",
                    operation="download_file",
                    failure_class="invalid_response",
                )
            os.replace(partial, resolved)
            os.chmod(resolved, 0o600)
        except TelegramError:
            partial.unlink(missing_ok=True)
            raise
        except Exception as exc:
            partial.unlink(missing_ok=True)
            raise _transport_error("downloadFile", exc) from None
        return DownloadedTelegramFile(path=resolved, size=size, sha256=digest.hexdigest())

    def call(self, method: str, **params: Any) -> Any:
        return self._call_with_timeout(method, request_timeout=8, **params)

    def _call_with_timeout(self, method: str, *, request_timeout: float, **params: Any) -> Any:
        body = urllib.parse.urlencode(params).encode("utf-8")
        request = urllib.request.Request(self._base + method, data=body, method="POST")
        opener = self._opener
        if opener is urlopen_with_send_proof and method in ("sendChatAction", "sendMessageDraft"):
            # A future activity refresh supersedes this one. Never hold a result for retries.
            opener = urlopen_once
        try:
            with opener(request, timeout=request_timeout) as response:
                document = json.load(response)
        except Exception as exc:
            # The original urllib exception may contain the token-bearing URL.
            # Preserve only the explicitly bounded classification above.
            raise _transport_error(
                method, exc, native_send_proof=opener is urlopen_with_send_proof
            ) from None
        return _api_result(method, document)

    def updates(self, *, offset: int | None, timeout: int = 50) -> list[dict[str, Any]]:
        params: dict[str, Any] = {
            "timeout": timeout,
            "allowed_updates": json.dumps(["message", "callback_query"]),
        }
        if offset is not None:
            params["offset"] = offset
        # Keep transport cancellation bounded beyond Telegram's server-side
        # long poll so service stop fits comfortably within the unit timeout.
        result = self._call_with_timeout("getUpdates", request_timeout=timeout + 5, **params)
        # Filtering malformed entries could manufacture an empty inbox.
        if not isinstance(result, list) or not all(isinstance(item, dict) for item in result):
            raise TelegramError(
                "getUpdates returned an invalid batch",
                operation="poll",
                failure_class="invalid_response",
            )
        return result

    def send_html(
        self,
        chat_id: int,
        thread_id: int,
        html: str,
        *,
        reply_markup: dict[str, Any] | None = None,
        reply_to_message_id: int | None = None,
        disable_notification: bool = False,
    ) -> int:
        params: dict[str, Any] = {
            "chat_id": chat_id,
            "text": html,
            "parse_mode": "HTML",
            "disable_web_page_preview": "true",
        }
        if thread_id != 1:
            params["message_thread_id"] = thread_id
        if reply_markup is not None:
            params["reply_markup"] = json.dumps(reply_markup, ensure_ascii=False)
        if reply_to_message_id is not None:
            params["reply_parameters"] = json.dumps(
                {"message_id": reply_to_message_id, "allow_sending_without_reply": True}
            )
        if disable_notification:
            params["disable_notification"] = "true"
        result = self.call("sendMessage", **params)
        if (
            not isinstance(result, dict)
            or type(result.get("message_id")) is not int
            or result["message_id"] <= 0
        ):
            raise TelegramError(
                "sendMessage returned an invalid result",
                operation="send_message",
                failure_class="invalid_response",
            )
        return result["message_id"]

    def create_forum_topic(self, chat_id: int, name: str) -> int:
        normalized = " ".join(name.split())
        if (
            type(chat_id) is not int
            or chat_id == 0
            or abs(chat_id) >= (1 << 52)
            or not 1 <= len(normalized) <= 128
        ):
            raise TelegramError(
                "invalid forum topic request",
                operation="create_topic",
                failure_class="local_validation",
            )
        result = self.call("createForumTopic", chat_id=chat_id, name=normalized)
        if not isinstance(result, dict) or type(result.get("message_thread_id")) is not int:
            raise TelegramError(
                "createForumTopic returned an invalid result",
                operation="create_topic",
                failure_class="invalid_response",
            )
        thread_id = int(result["message_thread_id"])
        if thread_id <= 0:
            raise TelegramError(
                "createForumTopic returned an invalid result",
                operation="create_topic",
                failure_class="invalid_response",
            )
        return thread_id

    def set_my_settings(
        self,
        *,
        has_topics_enabled: bool | None = None,
        allows_users_to_create_topics: bool | None = None,
        has_topic_sidebar: bool | None = None,
    ) -> None:
        params: dict[str, str] = {}
        for key, value in (
            ("has_topics_enabled", has_topics_enabled),
            ("allows_users_to_create_topics", allows_users_to_create_topics),
            ("has_topic_sidebar", has_topic_sidebar),
        ):
            if value is not None:
                if type(value) is not bool:
                    raise TelegramError(
                        "invalid bot settings parameter",
                        operation="set_my_settings",
                        failure_class="local_validation",
                    )
                params[key] = "true" if value else "false"
        if not params:
            raise TelegramError(
                "setMySettings requires at least one setting",
                operation="set_my_settings",
                failure_class="local_validation",
            )
        if self.call("setMySettings", **params) is not True:
            raise TelegramError(
                "setMySettings returned an invalid result",
                operation="set_my_settings",
                failure_class="invalid_response",
            )

    def send_chat_action(self, chat_id: int, thread_id: int, action: str = "typing") -> None:
        params: dict[str, Any] = {"chat_id": chat_id, "action": action}
        if thread_id != 1:
            params["message_thread_id"] = thread_id
        if self._call_with_timeout("sendChatAction", request_timeout=2, **params) is not True:
            raise TelegramError(
                "sendChatAction returned an invalid result",
                operation="chat_action",
                failure_class="invalid_response",
            )

    def send_message_draft(
        self, chat_id: int, thread_id: int, *, draft_id: int, text: str = ""
    ) -> None:
        if chat_id <= 0:
            raise TelegramError(
                "message drafts require a private chat",
                operation="message_draft",
                failure_class="local_validation",
            )
        if draft_id == 0:
            raise TelegramError(
                "message draft id must be non-zero",
                operation="message_draft",
                failure_class="local_validation",
            )
        params: dict[str, Any] = {
            "chat_id": chat_id,
            "draft_id": draft_id,
            "text": text[:4096],
        }
        if thread_id != 1:
            params["message_thread_id"] = thread_id
        if self._call_with_timeout("sendMessageDraft", request_timeout=2, **params) is not True:
            raise TelegramError(
                "sendMessageDraft returned an invalid result",
                operation="message_draft",
                failure_class="invalid_response",
            )

    def answer_callback(self, callback_id: str, text: str = "") -> None:
        params: dict[str, Any] = {"callback_query_id": callback_id}
        if text:
            params["text"] = text[:200]
        self.call("answerCallbackQuery", **params)

    def _call_multipart(
        self,
        method: str,
        *,
        fields: dict[str, str],
        files: dict[str, tuple[str, bytes, str]],
        request_timeout: float = 60.0,
        deadline_seconds: float | None = None,
    ) -> Any:
        boundary = uuid.uuid4().hex
        crlf = b"\r\n"
        body = bytearray()
        for key, value in fields.items():
            body.extend(f"--{boundary}\r\n".encode("utf-8"))
            body.extend(f'Content-Disposition: form-data; name="{key}"\r\n\r\n'.encode("utf-8"))
            body.extend(value.encode("utf-8"))
            body.extend(crlf)
        for field_name, (filename, content, content_type) in files.items():
            body.extend(f"--{boundary}\r\n".encode("utf-8"))
            body.extend(
                f'Content-Disposition: form-data; name="{field_name}"; filename="{filename}"\r\n'.encode(
                    "utf-8"
                )
            )
            body.extend(f"Content-Type: {content_type}\r\n\r\n".encode("utf-8"))
            body.extend(content)
            body.extend(crlf)
        body.extend(f"--{boundary}--\r\n".encode("utf-8"))
        headers = {"Content-Type": f"multipart/form-data; boundary={boundary}"}
        request = urllib.request.Request(
            self._base + method,
            data=bytes(body),
            headers=headers,
            method="POST",
        )
        opener = self._opener

        def exchange() -> Any:
            try:
                with opener(request, timeout=request_timeout) as response:
                    return json.load(response)
            except urllib.error.HTTPError as error:
                # Read the bounded error body here, under the same deadline, so
                # classification never reads a live response afterwards.
                try:
                    body = error.read(8192)
                except Exception:
                    body = b""
                finally:
                    error.close()
                raise urllib.error.HTTPError(
                    error.url, error.code, error.msg, error.hdrs, io.BytesIO(body)
                ) from None

        try:
            document = (
                exchange() if deadline_seconds is None else _within(exchange, deadline_seconds)
            )
        except Exception as exc:
            raise _transport_error(
                method, exc, native_send_proof=opener is urlopen_with_send_proof
            ) from None
        return _api_result(method, document)

    def send_document(
        self,
        chat_id: int,
        thread_id: int,
        document_path: Path,
        *,
        caption: str | None = None,
        reply_markup: dict[str, Any] | None = None,
        file_name: str | None = None,
        mime_type: str | None = None,
    ) -> int:
        resolved = document_path.expanduser().resolve(strict=False)
        if not resolved.is_file():
            raise TelegramError(
                "document does not exist",
                operation="send_document",
                failure_class="local_validation",
            )
        try:
            content = resolved.read_bytes()
        except OSError:
            raise TelegramError(
                "document cannot be read",
                operation="send_document",
                failure_class="local_io",
            ) from None
        return int(
            self.send_document_bytes(
                chat_id,
                thread_id,
                content,
                file_name=file_name or resolved.name,
                caption=caption,
                reply_markup=reply_markup,
                mime_type=mime_type,
            )["message_id"]
        )

    def send_document_bytes(
        self,
        chat_id: int,
        thread_id: int,
        content: bytes,
        *,
        file_name: str,
        caption: str | None = None,
        reply_markup: dict[str, Any] | None = None,
        mime_type: str | None = None,
    ) -> dict[str, Any]:
        """Send one document and return Telegram's message, document included."""
        fields: dict[str, str] = {"chat_id": str(chat_id)}
        if thread_id != 1:
            fields["message_thread_id"] = str(thread_id)
        if caption:
            fields["caption"] = caption[:1024]
            fields["parse_mode"] = "HTML"
        if reply_markup is not None:
            fields["reply_markup"] = json.dumps(reply_markup, ensure_ascii=False)
        upload_name = file_name
        if (
            not upload_name
            or Path(upload_name).name != upload_name
            or '"' in upload_name
            or "\\" in upload_name
            or any(ord(character) < 32 or ord(character) == 127 for character in upload_name)
        ):
            raise TelegramError(
                "document filename is unsafe",
                operation="send_document",
                failure_class="local_validation",
            )
        detected_mime_type, _ = mimetypes.guess_type(upload_name)
        files = {
            "document": (
                upload_name,
                content,
                mime_type or detected_mime_type or "application/octet-stream",
            )
        }
        budget = document_upload_timeout(len(content))
        result = self._call_multipart(
            "sendDocument",
            fields=fields,
            files=files,
            request_timeout=budget,
            deadline_seconds=budget,
        )
        if (
            not isinstance(result, dict)
            or type(result.get("message_id")) is not int
            or result["message_id"] <= 0
        ):
            raise TelegramError(
                "sendDocument returned an invalid result",
                operation="send_document",
                failure_class="invalid_response",
            )
        return result
