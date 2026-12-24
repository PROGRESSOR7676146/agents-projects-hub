"""Only an original Hub card can supply one non-authoritative ACP answer."""

from __future__ import annotations

import json
from typing import Any

from .acp_questions import current, directory, load, markup, receipt, store
from .diagnostic_log import survived
from .telegram import TelegramError, TopicCallback, TopicMessage


def _answer(
    service: Any, item: TopicCallback | TopicMessage, message: int, raw: dict
) -> str | None:
    config, state = service.config, service.state
    bot = config.hub_bot
    if (
        getattr(service, "ingress_identity", None) != "hub"
        or item.chat_id >= 0
        or not bot
        or not bot.telegram_user_id
        or not config.is_authorized(item.sender_id, item.chat_id, item.thread_id)
    ):
        return None
    with state._immediate_transaction():
        topic = state.find_topic(item.chat_id, item.thread_id)
        if not topic:
            return None
        path = directory(config) / f"{topic.topic_id}.json"
        card = load(path)
        if (
            not card
            or card["phase"] != "open"
            or card["message"] != message
            or (card["chat"], card["thread"]) != (item.chat_id, item.thread_id)
            or not state._connection.execute(
                "SELECT 1 FROM runtime_checkpoints WHERE checkpoint_key=? AND integer_value=?",
                (receipt(item.chat_id, message), topic.topic_id),
            ).fetchone()
            or not current(config, state, card)
        ):
            return None
        if isinstance(item, TopicCallback):
            msg = raw["message"]
            if (
                item.message_sender_id != card["bot"]
                or raw["from"].get("is_bot") is not False
                or any(
                    k.startswith("forward_") or k in ("via_bot", "sender_chat", "edit_date")
                    for k in msg
                )
                or msg.get("reply_markup") != markup(card)
            ):
                return None
            for i, row in enumerate(markup(card)["inline_keyboard"]):
                if row[0]["callback_data"] == item.data:
                    if i == len(card["labels"]):
                        return ""
                    label = row[0]["text"]
                    card["index"] = i
                    break
            else:
                return None
        else:
            if (
                item.reply_to_sender_id != card["bot"]
                or item.is_forwarded
                or item.attachments
                or item.unavailable_materials
                or item.text_source != "text"
                or not item.text.strip()
                or item.text.lstrip().startswith("/")
                or len(item.text) > 4096
                or "sender_chat" in raw
            ):
                return None
            card["text"] = item.text
            label = "Свой вариант"
        card.update(phase="answered", user=item.sender_id)
        store(path, card)
        return label


def _mark(service: Any, chat: int, message: int, label: str) -> None:
    try:
        service.telegram.call(
            "editMessageReplyMarkup",
            chat_id=chat,
            message_id=message,
            reply_markup=json.dumps(
                {"inline_keyboard": [[{"text": "✓ " + label, "callback_data": "aq:done"}]]},
                ensure_ascii=False,
            ),
        )
    except TelegramError as exc:
        survived("acp_question.mark", exc)


def press(service: Any, item: TopicCallback, update: dict) -> bool:
    label = _answer(service, item, item.message_id, update["callback_query"])
    text = (
        "Вопрос уже закрыт или недоступен"
        if label is None
        else ("Ответьте на это сообщение через «Ответить»" if not label else "Ответ принят")
    )
    try:
        service.telegram.answer_callback(item.callback_id, text)
    except TelegramError as exc:
        survived("acp_question.callback", exc)
    if label:
        _mark(service, item.chat_id, item.message_id, label)
    return True


def reply(service: Any, item: TopicMessage, update: dict) -> bool | None:
    if item.chat_id >= 0 or item.text.lstrip().startswith("/"):
        return None
    raw = update["message"]
    original = raw.get("reply_to_message")
    if not isinstance(original, dict) or type(message := original.get("message_id")) is not int:
        return None
    if not service.state._connection.execute(
        "SELECT 1 FROM runtime_checkpoints WHERE checkpoint_key=?",
        (receipt(item.chat_id, message),),
    ).fetchone():
        # A crash after Telegram accepted sendMessage can precede the local
        # receipt. A reply to that unconfirmed card must never start a job.
        author = original.get("from")
        bot = service.config.hub_bot
        if (
            isinstance(author, dict)
            and bot
            and bot.telegram_user_id
            and author.get("id") == bot.telegram_user_id
            and author.get("is_bot") is True
            and str(original.get("text", "")).startswith("Вопрос Antigravity\n")
        ):
            return True
        return None
    label = _answer(service, item, message, raw)
    if label:
        _mark(service, item.chat_id, message, label)
    return True
