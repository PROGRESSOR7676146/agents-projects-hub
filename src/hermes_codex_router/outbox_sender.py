from __future__ import annotations

import json
import os
import threading
import time
import uuid
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Protocol, cast

from .agent_letter_sender import AgentLetterSender
from .agent_letter_state import AgentLetterStore
from .blocker_notice_sender import deliver_root_blocker_notice
from .claude_activity import ClaudeActivityState
from .command_menu import group_commands
from .decision_cards import deliver_card
from .delivery_retry import delivery_retry_delay
from .diagnostic_log import survived
from .final_delivery import FinalDeliveryResult, deliver_final_part
from .hub_config import HubConfig
from .personal_chats import PERSONAL_BASE, for_agent, verify_bot
from .personal_session_widget import PersonalSessionWidgetSender
from .personal_transport import ChatTransport
from .private_turn_widget_sender import PrivateWidgetSender
from .progress_delivery import ProgressDeliveryQueue
from .progress_delivery_sender import deliver_progress
from .project_onboarding import ProjectOnboardingStore
from .project_resolution import (
    ProjectResolutionError,
    resolve_project_context,
    resolve_project_group,
)
from .session_connect import SessionConnectStore
from .session_handoff import project_setting as project_handoff_setting
from .state import HubState, StateError
from .task_activity import TaskActivityState
from .task_notice_sender import deliver_task_notice
from .telegram import TELEGRAM_HEALTH_FAILURE_THRESHOLD, TelegramBotApi, TelegramError
from .topic_panel_sender import TopicPanelSender, panel_agent_names
from .topic_recovery_sender import deliver_recovery, send_warning
from .topic_rescue import send_notice


class TelegramOutboxSenderError(RuntimeError):
    pass


class ProjectCommandScopeMismatch(RuntimeError):
    pass


class TelegramSender(Protocol):
    def call(self, method: str, **params: object) -> object: ...

    def send_chat_action(self, chat_id: int, thread_id: int, action: str = "typing") -> None: ...
    def send_html(
        self,
        chat_id: int,
        thread_id: int,
        html: str,
        *,
        reply_markup: dict[str, Any] | None = None,
        reply_to_message_id: int | None = None,
        disable_notification: bool = False,
    ) -> int: ...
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
    ) -> int: ...
    def send_message_draft(
        self, chat_id: int, thread_id: int, *, draft_id: int, text: str = ""
    ) -> None: ...


class TelegramOutboxSender:
    """Deliver durable provider results and Hub control notices."""

    _LOCAL_QUEUE_RUNTIMES = frozenset({"codex", "claude", "gemini", "opencode", "antigravity"})
    _CHAT_ACTION_INTERVAL_SECONDS = 4.0

    def __init__(
        self,
        config: HubConfig,
        *,
        telegram_bots: Mapping[str, TelegramSender] | None = None,
        sender_id: str = "telegram-outbox-sender",
    ) -> None:
        if (
            config.dispatch_mode != "queue"
            or config.queue_runtime != "external"
            or config.outbox_runtime != "external"
        ):
            raise TelegramOutboxSenderError(
                "outbox sender requires queue dispatch with external outbox runtime"
            )
        # External delivery is one ownership boundary for the entire shared
        # queue, including providers whose execution remains embedded during a
        # mixed rollout. Otherwise their committed outbox rows would be
        # stranded when the compatibility controller sender is disabled.
        self.provider_agent_ids = tuple(
            agent.agent_id
            for agent in config.agents
            if not agent.managed_externally and agent.runtime in self._LOCAL_QUEUE_RUNTIMES
        )
        if not self.provider_agent_ids:
            raise TelegramOutboxSenderError("external outbox has no locally managed agents")
        self.agent_ids = self.provider_agent_ids + (("hub",) if config.hub_bot is not None else ())
        if telegram_bots is None:
            bots: dict[str, TelegramSender] = {}
            for agent_id in self.provider_agent_ids:
                agent = config.require_agent(agent_id)
                if agent.token_file is None:
                    raise TelegramOutboxSenderError(
                        f"external worker agent {agent_id} requires a Telegram token"
                    )
                if not agent.token_file.is_file() or agent.token_file.stat().st_mode & 0o077:
                    raise TelegramOutboxSenderError(
                        f"Telegram token for external worker agent {agent_id} must be private"
                    )
                token = agent.token_file.read_text(encoding="utf-8").strip()
                verify_bot(for_agent(config, agent_id), token)
                bots[agent_id] = TelegramBotApi(token)
            if config.hub_bot is not None:
                token_file = config.hub_bot.token_file
                if not token_file.is_file() or token_file.stat().st_mode & 0o077:
                    raise TelegramOutboxSenderError("Hub Telegram token must be private")
                bots["hub"] = TelegramBotApi(token_file.read_text(encoding="utf-8").strip())
            telegram_bots = bots
        missing = [agent_id for agent_id in self.agent_ids if agent_id not in telegram_bots]
        if missing:
            raise TelegramOutboxSenderError(
                f"missing Telegram sender identity for agent: {missing[0]}"
            )
        self.config = config
        self.telegram_bots = {
            name: cast(TelegramSender, ChatTransport(config, name, telegram_bots))
            for name in telegram_bots
        }
        self.sender_id = sender_id
        self.state = HubState.open(
            config.state_path, codex_permission_profile=config.codex_permission_profile
        )
        self.progress = ProgressDeliveryQueue(self.state)
        self.task_activity = TaskActivityState(
            self.state._connection,
            transaction=self.state._immediate_transaction,
            state_error=StateError,
            notices=self.state.task_notices,
            notices_enabled=config.hub_bot is not None,
        )
        self._cursor = 0
        self.claude_activity = ClaudeActivityState(
            self.state._connection,
            transaction=self.state._immediate_transaction,
            state_error=StateError,
            notices=self.state.task_notices,
            notices_enabled=config.hub_bot is not None,
        )
        self._delivery_class_cursor = 0
        self._next_delivery_wait_refresh = 0.0
        self._progress_cursor = 0
        self._stop = threading.Event()
        self._started_at = datetime.now(timezone.utc)
        self._process_start_marker = uuid.uuid4().hex
        self._last_success_at: datetime | None = None
        self._last_error_code: str | None = None
        self._transport_error: TelegramError | None = None
        self._transport_consecutive_failures = 0
        self._transport_success_at: datetime | None = None
        self._transport_reported_signature: tuple[str, str, int | None] | None = None
        self._last_health_publish_monotonic = 0.0
        self._chat_action_due: dict[tuple[str, int, int], float] = {}
        self._chat_action_failures: dict[tuple[str, int, int], tuple[str, str, int | None]] = {}
        self._final_deliveries_since_command_scope = 0
        self.panels = (
            TopicPanelSender(
                self.state,
                cast(Any, self.telegram_bots["hub"]),
                agent_names=panel_agent_names(config.agents),
                transport_success=self._record_transport_success,
                transport_failure=self._record_transport_failure,
                record_event=self._record_event,
                chat_registered=self._panel_chat_registered,
            )
            if config.topic_panel
            else None
        )
        self.private_widgets = (
            PrivateWidgetSender(
                self.state,
                cast(Any, self.telegram_bots["hub"]),
                bot_id=config.hub_bot.telegram_user_id,
                owner_ids=config.owner_user_ids,
                agent_names=panel_agent_names(config.agents),
                registered=self._widget_project_registered,
                transport_success=self._record_transport_success,
                transport_failure=self._record_transport_failure,
                record_event=self._record_event,
            )
            if config.hub_bot is not None and config.hub_bot.telegram_user_id is not None
            else None
        )
        self.personal_widgets = (
            PersonalSessionWidgetSender(
                self.config,
                self.state,
                cast(Any, self.telegram_bots["hub"]),
                transport_success=self._record_transport_success,
                transport_failure=self._record_transport_failure,
                record_event=self._record_event,
                chat_registered=self._panel_chat_registered,
            )
            if config.personal_chats and "hub" in self.telegram_bots
            else None
        )
        # Workers may read another configuration copy, so the Hub-config
        # reader projects agent mail routes into the database (ADR 0112).
        AgentLetterStore(self.state).sync_routes(config.agent_mail)
        project_handoff_setting(self.state, config.session_handoff)  # Likewise (ADR 0114).
        self.letters = (
            AgentLetterSender(
                self.state,
                cast(Any, self.telegram_bots["hub"]),
                transport_success=self._record_transport_success,
                transport_failure=self._record_transport_failure,
                record_event=self._record_event,
                chat_registered=self._panel_chat_registered,
            )
            # Settlement and notices continue while no route is configured.
            if config.hub_bot is not None
            else None
        )
        self._publish_health()

    def close(self) -> None:
        self.stop()
        self.state.close()

    def stop(self) -> None:
        self._stop.set()

    def _record_event(self, level: str, code: str, detail: str) -> None:
        try:
            self.state.record_runtime_event("outbox", level, code, detail)
        except Exception as survived_error:
            survived("outbox_sender.runtime_event_record", survived_error)

    def _publish_health(
        self,
        *,
        activity_state: str = "idle",
        active_outbox_id: str | None = None,
        active_lease_expires_at: datetime | None = None,
        force: bool = False,
    ) -> None:
        """Publish bounded local state without allowing telemetry to stop delivery."""
        now_monotonic = time.monotonic()
        if not force and now_monotonic - self._last_health_publish_monotonic < 10.0:
            return
        try:
            self.state.upsert_runtime_health(
                component="sender",
                instance_id=self.sender_id,
                runtime="telegram",
                agent_id=None,
                pid=os.getpid(),
                process_start_marker=self._process_start_marker,
                started_at=self._started_at,
                heartbeat_at=datetime.now(timezone.utc),
                success_at=self._last_success_at,
                error_code=self._last_error_code,
                activity_state=activity_state,
                active_job_id=active_outbox_id,
                active_lease_expires_at=active_lease_expires_at,
                transport_operation=(
                    None if self._transport_error is None else self._transport_error.operation
                ),
                transport_failure_class=(
                    None if self._transport_error is None else self._transport_error.failure_class
                ),
                transport_status_code=(
                    None if self._transport_error is None else self._transport_error.status_code
                ),
                transport_retry_after=(
                    None if self._transport_error is None else self._transport_error.retry_after
                ),
                transport_consecutive_failures=self._transport_consecutive_failures,
                transport_success_at=self._transport_success_at,
            )
            self._last_health_publish_monotonic = now_monotonic
        except Exception as survived_error:
            survived("outbox_sender.health_publish", survived_error)

    def _record_transport_failure(self, error: TelegramError) -> None:
        self._transport_consecutive_failures += 1
        self._transport_error = error
        if self._transport_consecutive_failures >= TELEGRAM_HEALTH_FAILURE_THRESHOLD:
            self._last_error_code = error.health_code
        if (
            self._transport_consecutive_failures >= TELEGRAM_HEALTH_FAILURE_THRESHOLD
            and self._transport_reported_signature is None
        ):
            self._record_event(
                "warning",
                "telegram_transport_error",
                error.safe_detail(
                    consecutive_failures=self._transport_consecutive_failures,
                    last_success=(
                        None
                        if self._transport_success_at is None
                        else self._transport_success_at.isoformat()
                    ),
                ),
            )
            self._transport_reported_signature = error.signature

    def _record_transport_success(self) -> None:
        observed_at = datetime.now(timezone.utc)
        failures = self._transport_consecutive_failures
        recovered_operation = (
            "send" if self._transport_error is None else self._transport_error.operation
        )
        if self._transport_reported_signature is not None:
            self._record_event(
                "info",
                "telegram_recovered",
                f"operation={recovered_operation};consecutive_failures={failures};"
                f"last_success={observed_at.isoformat()}",
            )
        self._transport_error = None
        self._transport_consecutive_failures = 0
        self._transport_success_at = observed_at
        self._transport_reported_signature = None
        self._last_success_at = observed_at
        self._last_error_code = None

    def run_forever(self, *, poll_seconds: float = 0.2) -> None:
        if poll_seconds <= 0:
            raise TelegramOutboxSenderError("poll_seconds must be positive")
        try:
            while not self._stop.is_set():
                try:
                    worked = self.run_cycle()
                    if self._last_error_code == "sender_cycle_error":
                        # A complete cycle proves that the queue/SQLite path
                        # recovered even when there was nothing to deliver.
                        self._last_success_at = datetime.now(timezone.utc)
                        self._last_error_code = None
                        self._publish_health(force=True)
                except Exception as exc:
                    self._record_event("error", "sender_cycle_error", type(exc).__name__)
                    self._last_error_code = "sender_cycle_error"
                    self._publish_health(force=True)
                    worked = False
                # Keep the heartbeat fresh even when an operator chooses a very
                # long idle polling interval.
                self._stop.wait(0.01 if worked else min(poll_seconds, 30.0))
        except KeyboardInterrupt:
            return

    def _sync_onboarded_project_commands(self) -> bool:
        store = ProjectOnboardingStore(self.state)
        identities = tuple(sorted(self.telegram_bots))
        store.ensure_command_scope_tasks(identities)
        task = store.claim_command_scope(self.sender_id, identities)
        if task is None:
            return False
        if self._stop.is_set():
            store.release_command_scope(task)
            return False
        try:
            resolve_project_context(self.config, self.state, chat_id=task.telegram_chat_id)
            api = self.telegram_bots[task.bot_identity]
            scope = json.dumps(
                {"type": "chat", "chat_id": task.telegram_chat_id}, separators=(",", ":")
            )
            expected = (
                [
                    {"command": command, "description": description}
                    for command, description in group_commands(self.config)
                ]
                if task.bot_identity == "hub"
                else []
            )
            if task.phase == "set":
                api.call("setMyCommands", commands=json.dumps(expected), scope=scope)
                store.advance_command_scope_to_verify(task)
            elif api.call("getMyCommands", scope=scope) == expected:
                store.complete_command_scope(task)
            else:
                raise ProjectCommandScopeMismatch("Telegram project command scope did not converge")
        except Exception as exc:
            self._record_event("warning", "project_command_scope_error", type(exc).__name__)
            store.retry_command_scope(
                task,
                type(exc).__name__,
                delay_seconds=delivery_retry_delay(exc, task.attempt_count),
                restart_set=isinstance(exc, ProjectCommandScopeMismatch),
                defer_identity=isinstance(exc, TelegramError) and exc.retry_after is not None,
            )
            if isinstance(exc, TelegramError):
                self._record_transport_failure(exc)
        else:
            self._record_transport_success()
        self._final_deliveries_since_command_scope = 0
        return True

    def run_cycle(self, *, now: datetime | None = None) -> bool:
        """Recover stale leases and fairly deliver at most one prepared row."""
        if self._stop.is_set():
            return False
        self._publish_health()
        self.state.recover_stale_telegram_outbox(sender_agent_ids=self.agent_ids, now=now)
        self.progress.recover_stale(self.provider_agent_ids, now=now)
        self.progress.supersede_terminal(self.provider_agent_ids, now=now)
        self.state.materialize_held_provider_jobs()
        self.state.materialize_released_uncertainty_notices()
        if self.config.hub_bot is not None and time.monotonic() >= self._next_delivery_wait_refresh:
            self._next_delivery_wait_refresh = time.monotonic() + 5.0
            try:
                self.state.delivery.prepare_delivery_wait_notices(
                    self.state.task_notices,
                    sender_agent_ids=self.agent_ids,
                    now=now if now is not None else datetime.now(timezone.utc),
                    hub_owner_recovery_enabled=self.config.hub_delivery_hold_recovery_enabled,
                )
                self._discover_recovery(now)
            except Exception as error:
                survived("outbox_sender.delivery_wait_notices", error)
        self.task_activity.evaluate(
            now=now if now is not None else datetime.now(timezone.utc),
            ordinary_seconds=self.config.task_no_progress_seconds,
            tool_seconds=self.config.task_tool_no_progress_seconds,
        )
        try:
            self.claude_activity.evaluate(
                now=now if now is not None else datetime.now(timezone.utc),
                ordinary_seconds=self.config.task_no_progress_seconds,
            )
        except Exception as error:
            survived("outbox_sender.claude_activity", error)
        if (
            self._final_deliveries_since_command_scope >= 10
            and self._sync_onboarded_project_commands()
        ):
            return True
        # A busy notice stream must not prevent already-completed work reaching
        # Telegram. Each durable class gets a turn within six active cycles.
        deliveries = (
            (
                self._deliver_task_notice_one,
                self._deliver_root_blocker_one,
                self._deliver_final_one,
                self._deliver_recovery_one,
                self._deliver_rescue_one,
                self._edit_decision_one,
            )
            if self.config.hub_bot is not None
            else (self._deliver_final_one,)
        )
        for offset in range(len(deliveries)):
            if self._stop.is_set():
                return False
            position = (self._delivery_class_cursor + offset) % len(deliveries)
            if deliveries[position](now=now):
                self._delivery_class_cursor = (position + 1) % len(deliveries)
                return True
        if self.config.hub_bot is not None:
            from .acp_questions import deliver_question

            try:
                if deliver_question(self):
                    return True
            except Exception as error:
                survived("outbox_sender.acp_question", error)
        if self._sync_onboarded_project_commands():
            return True
        progress_start = self._progress_cursor % len(self.provider_agent_ids)
        for offset in range(len(self.provider_agent_ids)):
            if self._stop.is_set():
                return False
            position = (progress_start + offset) % len(self.provider_agent_ids)
            agent_id = self.provider_agent_ids[position]
            if self._deliver_progress_one(agent_id, now=now):
                self._progress_cursor = (position + 1) % len(self.provider_agent_ids)
                return True
        if self.config.hub_bot is not None and self._deliver_connect_one():
            return True
        if self.letters is not None and self.letters.deliver_one(now=now):
            return True  # Agent mail, after every mandatory delivery (ADR 0112).
        if self.panels is not None and self.panels.deliver_one(now=now):
            return True  # Low-priority status panel, after every mandatory delivery.
        if self.private_widgets is not None:
            try:
                if self.private_widgets.deliver_one(now=now):
                    return True
            except Exception as error:
                survived("outbox_sender.private_widget", error)
        if self.personal_widgets is not None:
            try:
                if self.personal_widgets.deliver_one(now=now):
                    return True
            except Exception as error:
                survived("outbox_sender.personal_widget", error)
        # Final results and durable progress have priority over advisory chat actions.
        return self._refresh_chat_actions()

    def _widget_project_registered(self, chat_id: int, project_id: str) -> bool:
        try:
            return (
                resolve_project_group(self.config, self.state, project_id=project_id).chat_id
                == chat_id
            )
        except ProjectResolutionError:
            return False

    def _panel_chat_registered(self, chat_id: int, project_id: str) -> bool:
        try:
            resolve_project_context(
                self.config, self.state, chat_id=chat_id, expected_project_id=project_id
            )
        except ProjectResolutionError:
            return False
        return True

    def _deliver_rescue_one(self, *, now: datetime | None = None) -> bool:
        if not self.config.hub_delivery_hold_recovery_enabled:
            return False
        return send_notice(
            self.config, self.state, self.telegram_bots["hub"], now or datetime.now(timezone.utc)
        )

    def _deliver_final_one(self, *, now: datetime | None = None) -> bool:
        start = self._cursor % len(self.agent_ids)
        for offset in range(len(self.agent_ids)):
            if self._stop.is_set():
                return False
            position = (start + offset) % len(self.agent_ids)
            if self._deliver_one(self.agent_ids[position], now=now):
                self._cursor = (position + 1) % len(self.agent_ids)
                self._final_deliveries_since_command_scope += 1
                return True
        return False

    def _discover_recovery(self, now: datetime | None) -> None:
        hub = self.config.hub_bot
        if self.config.hub_delivery_hold_recovery_enabled and hub and hub.telegram_user_id:
            self.state.delivery.recovery.discover(
                hub.telegram_user_id, self.config.owner_user_ids, now or datetime.now(timezone.utc)
            )

    def _edit_decision_one(self, *, now: datetime | None = None) -> bool:
        return deliver_card(
            self.state,
            self.telegram_bots["hub"],
            now=now,
            chat_registered=self._panel_chat_registered,
            prompts_enabled=self.config.hub_uncertain_decision_enabled,
        )

    def _deliver_recovery_one(self, *, now: datetime | None = None) -> bool:
        return deliver_recovery(
            self.state, self.config, self.telegram_bots, now or datetime.now(timezone.utc)
        )

    def _deliver_task_notice_one(self, *, now: datetime | None = None) -> bool:
        result = deliver_task_notice(
            self.state.task_notices,
            self.telegram_bots["hub"],
            self.sender_id,
            now=now,
            send_warning=lambda notice: send_warning(
                self.state, self.config, self.telegram_bots["hub"], notice
            ),
        )
        if result.worked:
            if result.delivered:
                self._record_transport_success()
                self._discover_recovery(now)
            elif isinstance(result.error, TelegramError):
                self._record_transport_failure(result.error)
        return result.worked

    def _deliver_root_blocker_one(self, *, now: datetime | None = None) -> bool:
        result = deliver_root_blocker_notice(
            self.state, cast(Any, self.telegram_bots["hub"]), self.sender_id, now=now
        )
        if not result.worked:
            return False
        if result.error is None:
            self._record_transport_success()
        elif isinstance(result.error, TelegramError):
            self._record_transport_failure(result.error)
        return True

    def _deliver_connect_one(self) -> bool:
        store = SessionConnectStore(self.state)
        store.recover_stale_outbox()
        outbox = store.lease_outbox(self.sender_id)
        if outbox is None:
            return False
        if store.refuse_changed_marker_selection(outbox):
            return True
        try:
            message_id = cast(Any, self.telegram_bots["hub"]).send_html(
                outbox.chat_id,
                outbox.thread_id,
                outbox.telegram_html,
                reply_markup=outbox.reply_markup,
            )
            if outbox.kind == "activation_marker":
                try:
                    store.complete_marker(outbox, telegram_message_id=message_id)
                except Exception:
                    store.mark_marker_unknown(outbox, "marker_commit_unknown")
            else:
                store.complete_outbox(outbox, message_id)
            self._record_transport_success()
        except Exception as exc:
            if outbox.kind == "activation_marker":
                store.mark_marker_unknown(outbox, "marker_send_unknown")
            else:
                store.retry_outbox(
                    outbox,
                    type(exc).__name__,
                    timedelta(seconds=delivery_retry_delay(exc, outbox.attempt_count)),
                )
            if isinstance(exc, TelegramError):
                self._record_transport_failure(exc)
        return True

    def _refresh_chat_actions(self, *, now_monotonic: float | None = None) -> bool:
        """Refresh one indicator. Return whether another is due for a fast poll."""
        current = time.monotonic() if now_monotonic is None else now_monotonic
        activities = self.state.provider_chat_activities(self.provider_agent_ids)
        active_keys = {
            (activity.agent_id, activity.chat_id, activity.thread_id) for activity in activities
        }
        self._chat_action_due = {
            key: due for key, due in self._chat_action_due.items() if key in active_keys
        }
        self._chat_action_failures = {
            key: signature
            for key, signature in self._chat_action_failures.items()
            if key in active_keys
        }
        # Keep the first due time even when an earlier topic consumes a whole interval.
        # Recheck durable deliveries between requests, including after a timeout.
        for key in active_keys:
            self._chat_action_due.setdefault(key, current)
        earliest = min(self._chat_action_due.values(), default=current)
        for activity in activities:
            key = (activity.agent_id, activity.chat_id, activity.thread_id)
            if earliest > current or self._chat_action_due[key] != earliest:
                continue
            try:
                telegram = self.telegram_bots[activity.agent_id]
                telegram.send_chat_action(activity.chat_id, activity.thread_id)
                if activity.chat_id > 0:
                    try:
                        telegram.send_message_draft(
                            activity.chat_id,
                            activity.thread_id,
                            draft_id=activity.message_id,
                        )
                    except Exception as survived_error:
                        survived("outbox_sender.message_draft", survived_error)
            except Exception as exc:
                error = (
                    exc
                    if isinstance(exc, TelegramError)
                    else TelegramError(
                        "Telegram advisory request failed",
                        operation="chat_action",
                        failure_class="unexpected_client",
                    )
                )
                if self._chat_action_failures.get(key) != error.signature:
                    self._record_event(
                        "warning",
                        "chat_action_error",
                        error.safe_detail(consecutive_failures=1, last_success=None),
                    )
                    self._chat_action_failures[key] = error.signature
            else:
                if self._chat_action_failures.pop(key, None) is not None:
                    self._record_event("info", "chat_action_recovered", "operation=chat_action")
            self._chat_action_due[key] = current + self._CHAT_ACTION_INTERVAL_SECONDS
            return any(due <= current for due in self._chat_action_due.values())
        return False

    def _deliver_one(self, agent_id: str, *, now: datetime | None = None) -> bool:
        outbox = self.state.lease_telegram_outbox(agent_id, self.sender_id, now=now)
        if outbox is None or outbox.lease_token is None:
            return False
        if self._stop.is_set():
            self.state.release_telegram_outbox_lease(outbox.outbox_id, outbox.lease_token)
            return False
        lease_expires_at = (
            None
            if outbox.lease_expires_at is None
            else datetime.fromisoformat(outbox.lease_expires_at)
        )
        self._publish_health(
            activity_state="sending",
            active_outbox_id=outbox.outbox_id,
            active_lease_expires_at=lease_expires_at,
            force=True,
        )
        result = deliver_final_part(
            self.state.delivery,
            self.telegram_bots[agent_id],
            outbox,
            state_path=self.config.state_path,
            now=now,
            choice_telegram=self.telegram_bots.get("hub")
            if outbox.chat_id < PERSONAL_BASE
            else None,
            rescue_enabled=self.config.hub_delivery_hold_recovery_enabled,
            choose_agent=outbox.chat_id < PERSONAL_BASE
            and agent_id in self.config.external_worker_agent_ids
            and len(self.config.external_worker_agent_ids) > 1,
        )
        self._record_delivery_result(result)
        self._publish_health(force=True)
        return True

    def _record_delivery_result(self, result: FinalDeliveryResult) -> None:
        if result.receipt_committed:
            self._record_transport_success()
        elif isinstance(result.error, TelegramError):
            self._record_transport_failure(result.error)
        elif result.error is not None:
            self._last_error_code = type(result.error).__name__[:128]
        if result.cleanup_error is not None:
            self._record_event(
                "warning", "artifact_cleanup_error", type(result.cleanup_error).__name__
            )

    def _deliver_progress_one(self, agent_id: str, *, now: datetime | None = None) -> bool:
        progress = self.progress.lease(agent_id, self.sender_id, now=now)
        if progress is None or progress.lease_token is None:
            return False
        if self._stop.is_set():
            self.progress.release(progress.progress_id, progress.lease_token, now=now)
            return False
        lease_expires_at = (
            None
            if progress.lease_expires_at is None
            else datetime.fromisoformat(progress.lease_expires_at)
        )
        self._publish_health(
            activity_state="sending",
            active_outbox_id=progress.progress_id,
            active_lease_expires_at=lease_expires_at,
            force=True,
        )
        result = deliver_progress(
            self.state.delivery, self.telegram_bots[agent_id], progress, now=now
        )
        self._record_delivery_result(result)
        self._publish_health(force=True)
        return True
