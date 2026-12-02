"""Deliver one low-priority owner widget effect after mandatory Telegram work."""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import datetime, timedelta, timezone

from .diagnostic_log import survived
from .private_turn_widget_state import PrivateWidgetStore, WidgetOperation
from .private_turn_widget_view import (
    WIDGET_HTML,
    private_widget_caption,
    private_widget_data,
    private_widget_rejection_notice,
)
from .state import HubState
from .telegram import TelegramError, has_native_not_sent_proof
from .topic_panel_sender import PanelTelegram


class PrivateWidgetSender:
    def __init__(
        self,
        state: HubState,
        api: PanelTelegram,
        *,
        bot_id: int,
        owner_ids: tuple[int, ...],
        agent_names: dict[str, str],
        registered: Callable[[int, str], bool],
        transport_success: Callable[[], None],
        transport_failure: Callable[[TelegramError], None],
        record_event: Callable[[str, str, str], None],
    ) -> None:
        self.store = PrivateWidgetStore(state)
        self._connection = state._connection
        self._api = api
        self._bot_id = bot_id
        self._owners = frozenset(owner_ids)
        self._agent_names = agent_names
        self._registered = registered
        self._success = transport_success
        self._failure = transport_failure
        self._event = record_event
        self._next_scan = 0.0
        self._deferred: dict[int, tuple[int, float]] = {}

    def deliver_one(self, *, now: datetime | None = None) -> bool:
        current = now if now is not None else datetime.now(timezone.utc)
        tick = time.monotonic() if now is None else now.timestamp()
        if self._next_scan > tick:
            return False
        self._next_scan = tick + 1
        for candidate in self.store.due(current):
            if (
                candidate.owner_id not in self._owners
                or candidate.bot_id != self._bot_id
                or candidate.chat_id >= 0
            ):
                self.store.stop(candidate, "binding_removed", current)
                continue
            deferred = self._deferred.get(candidate.owner_id)
            if deferred and deferred[0] == candidate.generation and tick < deferred[1]:
                continue
            try:
                data = self._snapshot(candidate.project_id, candidate.chat_id, current)
            except Exception as error:
                survived("private_widget_sender.snapshot", error)
                self._deferred[candidate.owner_id] = (candidate.generation, tick + 60)
                continue
            if candidate.unchanged_data == data:
                # Read again after a short interval. Restart can safely re-read.
                self._deferred[candidate.owner_id] = (candidate.generation, tick + 10)
                continue
            if not self._registered(candidate.chat_id, candidate.project_id):
                self.store.stop(candidate, "binding_removed", current)
                self._event("warning", "private_widget_stopped", "binding_removed")
                continue
            operation = self.store.begin(candidate, data, current)
            if operation is not None:
                self._deliver(operation, current)
                return True
        return False

    def _snapshot(self, project_id: str, chat_id: int, current: datetime) -> str:
        self._connection.execute("BEGIN")
        try:
            return private_widget_data(
                self._connection,
                project_id=project_id,
                chat_id=chat_id,
                agent_names=self._agent_names,
                now=current,
            )
        finally:
            self._connection.rollback()

    def _deliver(self, operation: WidgetOperation, now: datetime) -> None:
        started = time.monotonic()

        def settled() -> datetime:
            return now + timedelta(seconds=time.monotonic() - started)

        try:
            message_id = self._send(operation)
        except TelegramError as error:
            if error.message_not_modified and operation.kind in ("edit", "caption"):
                assert operation.message_id is not None
                self.store.confirm(operation, operation.message_id, settled())
                return
            status = error.status_code if error.failure_class == "api_rejection" else None
            if status == 429:
                self.store.fail(operation, "api_429", settled(), retry_after=error.retry_after or 5)
            elif status == 401 or has_native_not_sent_proof(error):
                self.store.fail(operation, "not_sent", settled(), retry_after=60)
            else:
                reason = f"api_{status}" if status and 400 <= status < 500 else "send_unknown"
                stopped = self.store.fail(operation, reason, settled())
                detail = f"{operation.kind}/{reason}"
                if error.widget_not_allowed:
                    detail += "/widget_not_allowed"
                self._event("warning", "private_widget_stopped", detail)
                if reason != "send_unknown":
                    if stopped:
                        self._notify_rejection(operation, error)
                    return
            self._failure(error)
        except Exception as error:
            survived("private_widget_sender.send", error)
            self.store.fail(operation, "send_unknown", settled())
            self._event("warning", "private_widget_stopped", f"{operation.kind}/send_unknown")
        else:
            self.store.confirm(operation, message_id, settled())
            self._success()

    def _notify_rejection(self, operation: WidgetOperation, error: TelegramError) -> None:
        """Tell the owner once why the card stopped; never retried (advisory).

        The proven rejection already stopped the card, so a lost or ambiguous
        notice changes nothing and is not sent again.
        """
        try:
            self._api.send_html(
                operation.owner_id,
                1,
                private_widget_rejection_notice(error.status_code, error.widget_not_allowed),
            )
        except Exception as notice_error:
            survived("private_widget_sender.rejection_notice", notice_error)

    def _send(self, operation: WidgetOperation) -> int:
        if operation.kind == "create":
            receipt = self._api.call(
                "sendWidget",
                chat_id=operation.owner_id,
                html=WIDGET_HTML,
                chat_data=operation.data,
                caption=private_widget_caption(operation.data),
                protect_content="true",
                disable_notification="true",
            )
            return self._message_receipt(receipt, operation)
        target = operation.message_id
        if target is None:
            raise ValueError("missing private widget message")
        if operation.kind == "caption":
            receipt = self._api.call(
                "editMessageCaption",
                chat_id=operation.owner_id,
                message_id=target,
                caption=private_widget_caption(operation.data),
            )
            return self._message_receipt(receipt, operation)
        if operation.kind == "pin":
            receipt = self._api.call(
                "pinChatMessage",
                chat_id=operation.owner_id,
                message_id=target,
                disable_notification="true",
            )
        elif operation.kind == "edit":
            receipt = self._api.call(
                "editMessageWidgetData",
                chat_id=operation.owner_id,
                message_id=target,
                chat_data=operation.data,
            )
        else:
            raise ValueError("unknown private widget operation")
        if receipt is not True:
            raise TelegramError("invalid widget receipt", failure_class="invalid_response")
        return target

    @staticmethod
    def _message_receipt(receipt: object, operation: WidgetOperation) -> int:
        if isinstance(receipt, dict):
            sender = receipt.get("from")
            chat = receipt.get("chat")
            message = receipt.get("message_id")
            if (
                isinstance(sender, dict)
                and sender.get("id") == operation.bot_id
                and sender.get("is_bot") is True
                and isinstance(chat, dict)
                and chat.get("id") == operation.owner_id
                and chat.get("type") == "private"
                and type(message) is int
                and message > 0
                and (operation.message_id is None or message == operation.message_id)
            ):
                return message
        raise TelegramError("invalid widget message receipt", failure_class="invalid_response")
