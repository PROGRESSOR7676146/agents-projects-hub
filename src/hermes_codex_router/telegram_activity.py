from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from typing import TYPE_CHECKING, Protocol

from .diagnostic_log import survived
from .telegram import TelegramBotApi, TelegramError

if TYPE_CHECKING:
    from .state_provider_jobs import ProviderChatActivity

_INTERVAL = 4.0
_SUMMARY_INTERVAL = 300.0
_Key = tuple[str, int, int]
_Record = Callable[[str, str, str], None]


class ActivityBot(Protocol):
    def send_chat_action(self, chat_id: int, thread_id: int) -> None: ...
    def send_message_draft(self, chat_id: int, thread_id: int, *, draft_id: int) -> None: ...


def activity_delay(error: Exception) -> float:
    retry_after = error.retry_after if isinstance(error, TelegramError) else None
    return max(30.0, retry_after or 0)


def activity_failure_detail(error: Exception, chat_id: int) -> str:
    if not isinstance(error, TelegramError):
        error = TelegramError(
            "Telegram advisory request failed",
            operation="message_draft" if chat_id > 0 else "chat_action",
            failure_class="unexpected_client",
        )
    return error.safe_detail(consecutive_failures=1, last_success=None)


def publish_activity(telegram: ActivityBot, chat_id: int, thread_id: int, message_id: int) -> None:
    if chat_id > 0:
        telegram.send_message_draft(chat_id, thread_id, draft_id=message_id)
    else:
        telegram.send_chat_action(chat_id, thread_id)


class ActivityRefresh:
    """Process-local schedule for optional signals. Never lease or retry an outbox."""

    def __init__(self) -> None:
        self._due: dict[_Key, float] = {}
        self._limited: dict[str, float] = {}
        self._failed_since: dict[_Key, float] = {}
        self._summary_due: float | None = None
        self._failures = self._recoveries = self._longest = 0

    def flush(self, record: _Record) -> None:
        if self._failures or self._recoveries:
            record(
                "info",
                "chat_action_summary",
                f"failures={self._failures};recoveries={self._recoveries};"
                f"longest_recovery_seconds={self._longest};pending={len(self._failed_since)}",
            )
        self._summary_due = None
        self._failures = self._recoveries = self._longest = 0

    def refresh(
        self,
        activities: tuple[ProviderChatActivity, ...],
        bots: Mapping[str, ActivityBot],
        record: _Record,
        *,
        now_monotonic: float | None = None,
    ) -> bool:
        now = time.monotonic() if now_monotonic is None else now_monotonic
        active = {(a.agent_id, a.chat_id, a.thread_id): a for a in activities}
        self._due = {key: self._due.get(key, now) for key in active}
        self._failed_since = {k: v for k, v in self._failed_since.items() if k in active}
        if self._summary_due is not None and now >= self._summary_due:
            self.flush(record)

        # Preserve original due order across slow requests, even across a bot flood wait.
        def eligible(key: _Key) -> bool:
            return self._due[key] <= now and self._limited.get(key[0], 0) <= now

        key = min(filter(eligible, active), key=self._due.__getitem__, default=None)
        if key is None:
            return False
        agent, chat, thread = key
        try:
            publish_activity(bots[agent], chat, thread, active[key].message_id)
        except Exception as exc:
            finished = time.monotonic() if now_monotonic is None else now
            self._due[key] = finished + activity_delay(exc)
            if isinstance(exc, TelegramError) and (exc.status_code == 429 or exc.retry_after):
                self._limited[agent] = self._due[key]
            self._failed_since.setdefault(key, finished)
            self._failures += 1
            if self._failures == 1:
                record("warning", "chat_action_error", activity_failure_detail(exc, chat))
        else:
            finished = time.monotonic() if now_monotonic is None else now
            self._due[key] = finished + _INTERVAL
            started = self._failed_since.pop(key, None)
            if started is not None:
                self._recoveries += 1
                self._longest = max(self._longest, int(finished - started))
        if self._summary_due is None and (self._failures or self._recoveries):
            self._summary_due = finished + _SUMMARY_INTERVAL
        return any(eligible(k) for k in active)


def _publish(telegram: TelegramBotApi, chat_id: int, thread_id: int, message_id: int) -> float:
    try:
        publish_activity(telegram, chat_id, thread_id, message_id)
    except Exception as error:
        if chat_id > 0:
            survived("telegram_activity.message_draft", error)
        else:
            survived("telegram_activity.refresh", error)
        return activity_delay(error)
    return _INTERVAL


@contextmanager
def telegram_activity(
    telegram: TelegramBotApi,
    *,
    chat_id: int,
    thread_id: int,
    message_id: int,
) -> Iterator[None]:
    """Refresh native Telegram activity while one inline provider turn runs."""

    stop = threading.Event()
    first_delay = _publish(telegram, chat_id, thread_id, message_id)

    def refresh() -> None:
        delay = first_delay
        while not stop.wait(delay):
            delay = _publish(telegram, chat_id, thread_id, message_id)

    worker = threading.Thread(target=refresh, name="telegram-activity", daemon=True)
    worker.start()
    try:
        yield
    finally:
        stop.set()
        worker.join(timeout=1)
