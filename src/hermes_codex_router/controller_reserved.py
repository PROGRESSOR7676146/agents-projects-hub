"""Ordered early controls: before any productive, material or private-chat workflow."""

from __future__ import annotations

from typing import Any

from .controller_install import handle_install_press, try_install
from .personal_chats import PERSONAL_BASE
from .personal_session_widget import (
    handle_personal_widget_callback,
    try_handle_personal_widget_command,
)
from .private_turn_widget_controller import try_handle_private_widget_command
from .telegram import TopicCallback, TopicMessage
from .telegram_delivery_hold_ingress import (
    try_handle_telegram_delivery_hold_callback,
    try_handle_telegram_delivery_hold_command,
)
from .topic_panel_controller import try_handle_topic_panel_command
from .topic_rescue import RESCUE_PREFIX, handle_press


def handle_reserved_message(
    service: Any, message: TopicMessage, update: dict[str, Any]
) -> bool | None:
    from .acp_question_input import reply

    if (handled := reply(service, message, update)) is not None:
        return handled
    if (handled := try_install(service, message, update)) is not None:
        return handled
    if (handled := try_handle_telegram_delivery_hold_command(service, message)) is not None:
        return handled
    if (handled := try_handle_personal_widget_command(service, message)) is not None:
        return handled
    if (
        handled := try_handle_private_widget_command(service, message, update["message"])
    ) is not None:
        return handled
    return try_handle_topic_panel_command(service, message)


def handle_reserved_callback(
    service: Any, callback: TopicCallback, update: dict[str, Any]
) -> bool | None:
    if callback.data.startswith("aq:"):
        from .acp_question_input import press

        return press(service, callback, update)
    if callback.chat_id >= PERSONAL_BASE and callback.data.startswith("pn:"):
        return handle_personal_widget_callback(service, callback)
    if callback.data.startswith(RESCUE_PREFIX):
        return handle_press(service, callback, update)
    if callback.data.startswith("hi:"):
        return handle_install_press(service, callback, update)
    return try_handle_telegram_delivery_hold_callback(service, callback)
