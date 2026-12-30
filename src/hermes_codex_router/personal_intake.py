"""Establish an empty Telegram inbox before the first personal dispatch."""

from __future__ import annotations

import threading
from typing import Any

from .controller_input import initial_offset
from .maintenance_ingress import wait_before_polling
from .personal_inbox import PAUSED, PersonalInbox
from .telegram import TelegramError

# Old open (1) has no Telegram boundary. Old readers must also reject our opening.
_PENDING, _BLOCKED, _OPEN = 0, 2, 4


def begin_controller_polling(
    service: Any, stop: threading.Event
) -> tuple[bool, int | None, PersonalInbox | None]:
    """Keep an ordinary restart distinct from a drained, held change of readers."""
    personal = getattr(service, "personal", None)
    state = service.state
    key = f"personal-opening-v1:{personal.project_id}" if personal else None

    def rearm() -> None:
        if key:
            # Persist before exposing the descriptor. Death after release must
            # not let a replacement process reuse the previous opening.
            state.replace_runtime_counter(key, _PENDING)

    if not wait_before_polling(
        getattr(state, "_state_path", None), stop, service._publish_runtime_health, on_hold=rearm
    ):
        return False, None, None
    identity = getattr(service, "ingress_identity", None) or service.agent.agent_id
    offset = initial_offset(service, identity)
    if key is None:
        return True, offset, None
    phase = state.runtime_counter(key)
    inbox = PersonalInbox(service, key, paused=phase == PAUSED)
    if phase in (_OPEN, PAUSED) and inbox.opening:
        return True, offset, inbox
    if phase in (None, _PENDING):
        # A crash between receiving a page and saving the decision must not
        # let a restart mistake expired updates for an empty first inbox.
        state.replace_runtime_counter(key, _BLOCKED)
        while not stop.is_set():
            try:
                updates = service.telegram.updates(offset=offset, timeout=0)
            except TelegramError as error:
                service._record_telegram_poll_failure(identity, error)
                service._publish_runtime_health(force=True)
                if error.failure_class == "invalid_response":
                    # The response may contain updates we cannot account for.
                    break
                stop.wait(3)
                continue
            if updates == []:
                if stop.is_set():
                    return False, None, None
                if not inbox.mark_opening() or stop.is_set():
                    break
                state.replace_runtime_counter(key, _OPEN)
                return True, offset, inbox
            break
    # No dispatch, positive poll evidence, acknowledgement, or automatic
    # release on expiry. Only a fresh supervised attempt can check again.
    service._health_last_error_code = "personal_inbox_pending"
    service._publish_runtime_health(force=True)
    while not stop.wait(1):
        service._publish_runtime_health()
    return False, None, None
