"""Translate scoped chat keys only at the Telegram boundary."""

from __future__ import annotations

from typing import Any, Mapping

from .hub_config import HubConfig
from .personal_chats import PERSONAL_BASE, for_chat
from .telegram import TelegramError


class ChatTransport:
    """The notice sender normally uses Hub. In a DM the same bot owns all parts."""

    def __init__(self, config: HubConfig, identity: str, bots: Mapping[str, Any]) -> None:
        self.config = config
        self.identity = identity
        self.bots = bots

    def __getattr__(self, name: str) -> Any:
        # Polling, callback acknowledgements and downloads have no chat argument.
        value = getattr(self.bots[self.identity], name)
        if callable(value) and name not in {"updates", "answer_callback", "download_file"}:
            raise AttributeError(name)
        return value

    def _target(self, chat_id: int) -> tuple[Any, int]:
        if chat_id < PERSONAL_BASE:
            return self.bots[self.identity], chat_id
        route = for_chat(self.config, chat_id)
        if route is None or self.identity not in ("hub", route.agent_id):
            raise TelegramError("unbound personal destination", failure_class="local_validation")
        return self.bots[route.agent_id], route.owner_user_id

    def call(self, method: str, **params: Any) -> Any:
        bot = self.bots[self.identity]
        if isinstance(source := params.get("from_chat_id"), int) and source >= PERSONAL_BASE:
            raise TelegramError("invalid personal source", failure_class="local_validation")
        if "chat_id" in params:
            bot, params["chat_id"] = self._target(params["chat_id"])
        return bot.call(method, **params)

    def send_html(self, chat_id: int, *args: Any, **kwargs: Any) -> int:
        bot, owner = self._target(chat_id)
        return bot.send_html(owner, *args, **kwargs)

    def send_document(self, chat_id: int, *args: Any, **kwargs: Any) -> int:
        bot, owner = self._target(chat_id)
        return bot.send_document(owner, *args, **kwargs)

    def send_document_bytes(self, chat_id: int, *args: Any, **kwargs: Any) -> Any:
        bot, owner = self._target(chat_id)
        return bot.send_document_bytes(owner, *args, **kwargs)

    def send_chat_action(self, chat_id: int, *args: Any, **kwargs: Any) -> None:
        bot, owner = self._target(chat_id)
        bot.send_chat_action(owner, *args, **kwargs)

    def send_message_draft(self, chat_id: int, *args: Any, **kwargs: Any) -> None:
        bot, owner = self._target(chat_id)
        bot.send_message_draft(owner, *args, **kwargs)

    def create_forum_topic(self, chat_id: int, name: str) -> int:
        bot, owner = self._target(chat_id)
        return int(bot.create_forum_topic(owner, name))
