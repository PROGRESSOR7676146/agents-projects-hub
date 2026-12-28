from __future__ import annotations

import html
import time
from dataclasses import dataclass
from typing import cast

from .antigravity_usage import AntigravityUsageStatus
from .claude_usage import last_context_tokens, remaining_context_estimate
from .claude_usage_state import ClaudeUsageStatus
from .codex_appserver import LimitWindow, RateLimits
from .hub_config import HubConfig
from .model_evidence import menu_mark, rank_models, refused_note
from .model_selection import ModelSelectionError
from .personal_chats import for_chat
from .provider_catalog_cache import CatalogSnapshot
from .provider_limits import ProviderLimit, decode_provider_limit
from .provider_telemetry import load_antigravity_telemetry
from .session_controls import bind_controls
from .state import HubState, SessionRecord, StateError, TopicRecord
from .status_view import format_accounts, format_session_status
from .topic_workspaces import workspace_status


@dataclass(frozen=True, slots=True)
class TextCommandDecision:
    text: str
    response_agent_id: str | None = None


@dataclass(frozen=True, slots=True)
class HtmlCommandDecision:
    html: str
    reply_markup: dict[str, object]


class ControllerCommandOrchestrator:
    """Deterministic command projection over an already-open Controller state."""

    MODEL_PAGE_SIZE = 8

    def __init__(self, config: HubConfig, state: HubState) -> None:
        self.config = config
        self.state = state

    @staticmethod
    def _inline_grid(values: list[tuple[str, str]], width: int = 2) -> dict[str, object]:
        rows: list[list[dict[str, str]]] = []
        for position in range(0, len(values), width):
            rows.append(
                [
                    {
                        "text": label,
                        "callback_data": callback,
                        **({"style": "success"} if label.startswith("✓ ") else {}),
                    }
                    for label, callback in values[position : position + width]
                ]
            )
        return {"inline_keyboard": rows}

    def status(
        self,
        topic: TopicRecord,
        codex_rate_limits: RateLimits | None,
    ) -> TextCommandDecision:
        active = self.state.active_session(topic.topic_id)
        workspace = workspace_status(self.config, self.state, topic)
        blocker = self.state.root_blocker_for_topic(topic.topic_id)
        if active is None:
            detail = "No active agent session has been created yet."
            if blocker is not None:
                detail += "\nThis project is held by another topic. See its blocker notice for the owner-topic link."
            return TextCommandDecision(detail + workspace)

        agent = self.config.require_agent(active.agent_id)
        limits = codex_rate_limits or RateLimits(None, None)
        status_model = active.model
        status_effort = active.effort
        status_context = active.context_remaining_percent
        turn_usage = None
        if agent.runtime == "claude":
            status_context = None
            turn_usage = ClaudeUsageStatus(self.state).last_usage(active.session_id)
        elif agent.runtime == "antigravity":
            turn_usage = AntigravityUsageStatus(self.state).last_usage(active.session_id)
        status_account = None
        worker_health = next(
            (
                item
                for item in self.state.list_runtime_health()
                if item.component == "provider_worker" and item.agent_id == agent.agent_id
            ),
            None,
        )
        telemetry_settings = self.config.provider_telemetry.get(active.agent_id)
        if telemetry_settings is not None and agent.runtime == "antigravity":
            telemetry = load_antigravity_telemetry(
                telemetry_settings,
                selected_model=active.model,
                selected_effort=active.effort,
            )
            if active.model == "provider-selected" and telemetry.model:
                status_model = telemetry.model
            if active.effort == "default" and telemetry.effort:
                status_effort = telemetry.effort
            if status_context is None and turn_usage is None and active.writer_mode == "telegram":
                status_context = telemetry.context_remaining
            status_account = telemetry.account_hint
            if telemetry.quota_remaining is not None:
                limits = RateLimits(
                    LimitWindow(
                        telemetry.quota_remaining,
                        telemetry.quota_resets_at,
                        None,
                    ),
                    None,
                )
        detail = format_session_status(
            agent=agent.display_name,
            model=status_model,
            effort=status_effort,
            writer=active.writer_mode,
            context_remaining=status_context,
            account_hint=status_account,
            limits=limits,
            timezone_name="Europe/Moscow",
            provider_state=(worker_health.provider_state if worker_health is not None else None),
            provider_error_code=(worker_health.error_code if worker_health is not None else None),
            context_tokens=last_context_tokens(turn_usage),
            context_estimate=remaining_context_estimate(turn_usage),
        )
        if active.agent_id == "codex":
            from .turn_continuation_state import TurnContinuationState

            failed_turns, _ = TurnContinuationState(self.state).session_status(active.session_id)
            if failed_turns:
                detail += (
                    f"\nInterrupted Codex turn(s): {failed_turns}; old work was not replayed."
                    " Reply exactly retry to its failure notice to continue with inspection."
                )
        for update in self.state.turn_status_lines(topic.topic_id):
            detail += "\n" + update
        held_jobs = self.state.held_provider_job_count(topic.topic_id)
        delivery_controls = self.state.delivery.topic_delivery_controls(topic.topic_id)
        if delivery_controls["saved_results_awaiting_delivery"]:
            detail += (
                f"\nSaved final result(s) awaiting Telegram delivery: "
                f"{delivery_controls['saved_results_awaiting_delivery']}. "
                "Provider work is finished; delivery does not rerun it."
            )
        if delivery_controls["nonblocking_notices"]:
            detail += (
                f"\nUnconfirmed service notice(s): {delivery_controls['nonblocking_notices']}. "
                "Saved final results may still be delivered; notices are not resent. "
                "Execution uncertainty and other safety checks remain independent."
            )
        if delivery_controls["outstanding"]:
            recovery_action = (
                "reply /delivery to the exact Hub warning or inspect the local delivery-hold preview."
                if self.config.hub_delivery_hold_recovery_enabled
                else "inspect the local delivery-hold preview."
            )
            detail += (
                f"\nUnknown Telegram delivery hold(s): {delivery_controls['outstanding']}. "
                f"Later delivery is blocked; {recovery_action}"
            )
        queue_only = delivery_controls["queue_only"]
        if queue_only:
            detail += (
                f"\nOwner-released delivery hold(s): {queue_only}. "
                "Delivery remains unknown; the owner allowed queue continuation. "
                "Existing session and writer safety checks still apply."
            )
        if delivery_controls["final_reconciled"] or delivery_controls["progress_reconciled"]:
            detail += (
                f"\nOwner-reconciled delivery waits: {delivery_controls['final_reconciled']} final, "
                f"{delivery_controls['progress_reconciled']} progress. Delivery remains unconfirmed; "
                "independent execution, writer and control checks still apply."
            )
        if held_jobs:
            detail += (
                f"\nSaved request(s) held before provider execution: {held_jobs}. "
                "Use the exact Hub notice to confirm or cancel after the root is free."
            )
        if blocker is not None:
            if blocker.kind == "scope_unconfirmed":
                detail += (
                    "\nExact project-root binding is unconfirmed; inspect its local registration."
                )
            elif blocker.kind in {"local", "terminal"}:
                command = "/return" if blocker.kind == "local" else "/release"
                detail += (
                    f"\nProject held by local writer. Close its client, then use {command}"
                    + (
                        " here."
                        if blocker.topic_id == topic.topic_id
                        else " in the owner topic; see the blocker notice for its link."
                    )
                )
            else:
                detail += (
                    "\nProject held by an unconfirmed earlier turn; review it in the owner topic."
                )
        return TextCommandDecision(detail + workspace, response_agent_id=active.agent_id)

    def accounts(self, *, now: float | None = None) -> TextCommandDecision:
        observed_at = time.time() if now is None else now
        include_opencode = any(item.runtime == "opencode" for item in self.config.agents)
        event = self.state.latest_runtime_event("opencode", "provider_limit")
        opencode_limit = decode_provider_limit(str(event["detail"])) if event else None
        if opencode_limit is not None and opencode_limit.resets_at <= observed_at:
            opencode_limit = None

        provider_limits: dict[str, ProviderLimit] = {}
        provider_current_accounts: dict[str, str] = {}
        worker_health = {
            item.agent_id: item
            for item in self.state.list_runtime_health()
            if item.component == "provider_worker" and item.agent_id is not None
        }
        for agent_id in self.config.provider_account_hints:
            limit_event = self.state.latest_runtime_event(agent_id, "provider_limit")
            if limit_event is None:
                continue
            limit = decode_provider_limit(str(limit_event["detail"]))
            if limit is not None and limit.resets_at > observed_at:
                provider_limits[agent_id] = limit
        for agent_id, telemetry_settings in self.config.provider_telemetry.items():
            agent = self.config.require_agent(agent_id)
            telemetry = load_antigravity_telemetry(
                telemetry_settings,
                selected_model=agent.default_model,
                selected_effort=agent.default_effort,
            )
            if telemetry.account_hint:
                provider_current_accounts[agent_id] = telemetry.account_hint
            if telemetry.quota_remaining is not None and telemetry.quota_resets_at is not None:
                provider_limits[agent_id] = ProviderLimit(
                    provider=agent_id,
                    window="model",
                    remaining_percent=telemetry.quota_remaining,
                    resets_at=telemetry.quota_resets_at,
                )
        detail = format_accounts(
            include_opencode_go=include_opencode,
            opencode_limit=opencode_limit,
            provider_account_hints=self.config.provider_account_hints,
            provider_limits=provider_limits,
            provider_current_accounts=provider_current_accounts,
            provider_states={
                agent_id: item.provider_state for agent_id, item in worker_health.items()
            },
            provider_error_codes={
                agent_id: item.error_code
                for agent_id, item in worker_health.items()
                if item.error_code is not None
            },
        )
        return TextCommandDecision(detail or "No provider accounts are configured.")

    def control_menu(self, topic: TopicRecord) -> HtmlCommandDecision:
        active = self.state.active_session(topic.topic_id)
        heading = "Project controls"
        active_agent_id = active.agent_id if active else None
        agent = next(
            (item for item in self.config.agents if item.agent_id == active_agent_id), None
        )
        values = [("Status", "menu:status")] if agent or active is None else []
        if agent:
            heading += f" · {html.escape(agent.display_name)}"
            values.append((f"{agent.display_name} models", f"provider:{agent.agent_id}"))
        if not for_chat(self.config, topic.chat_id):
            values.extend([("Choose provider", "menu:model"), ("Accounts", "menu:accounts")])
        if active and agent:
            if active.writer_mode == "telegram":
                values.append(("New session", "menu:new"))
            managed_codex = active.agent_id == "codex" and (
                self.config.codex_permission_profile is not None
                or active.codex_permission_profile is not None
            )
            if self.native_transfer_refusal(active) is None:
                if active.writer_mode == "local":
                    values.append(("Return to Telegram", "menu:return"))
                elif (
                    active.writer_mode == "telegram"
                    and active.provider_session_id
                    and not managed_codex
                ):
                    values.append(("Open local CLI", "menu:local"))
        return HtmlCommandDecision(
            heading, self._inline_grid(bind_controls(self.state, topic.topic_id, values))
        )

    def provider_menu(self, topic: TopicRecord) -> HtmlCommandDecision:
        active = self.state.active_session(topic.topic_id)
        values = []
        for candidate in self.config.agents:
            marker = "✓ " if active and active.agent_id == candidate.agent_id else ""
            values.append((f"{marker}{candidate.display_name}", f"provider:{candidate.agent_id}"))
        return HtmlCommandDecision(
            "Provider → model → effort. Выбор действует только в этой теме.",
            self._inline_grid(bind_controls(self.state, topic.topic_id, values)),
        )

    @staticmethod
    def _require_catalog(agent_id: str, catalog: CatalogSnapshot) -> None:
        if catalog.agent_id != agent_id:
            raise ModelSelectionError("provider selection is no longer available")

    def new_session_preview(
        self, topic: TopicRecord, *, has_arguments: bool
    ) -> TextCommandDecision | HtmlCommandDecision:
        if has_arguments:
            return TextCommandDecision("Usage: /new")
        active = self.state.active_session(topic.topic_id)
        if active is None:
            return TextCommandDecision("No active provider session exists yet.")
        if active.writer_mode != "telegram":
            release = "/release" if active.writer_mode == "terminal" else "/return"
            return TextCommandDecision(f"Use {release} before resetting the session.")
        notice = self.new_session_delivery_notice(topic.topic_id)
        if notice:
            return TextCommandDecision(notice)
        agent = self.config.require_agent(active.agent_id)
        if personal := for_chat(self.config, topic.chat_id):
            return HtmlCommandDecision(
                html.escape(
                    f"Начать новый разговор с {agent.display_name}? "
                    f"История останется в архиве, файлы — в папке {personal.root.name}."
                ),
                self._inline_grid(
                    [
                        ("Начать", f"new:confirm:{active.session_id}"),
                        ("Отмена", f"new:cancel:{active.session_id}"),
                    ]
                ),
            )
        return HtmlCommandDecision(
            html.escape(
                f"Start a new {agent.display_name} session? The current provider "
                "session will be archived."
            ),
            self._inline_grid(
                [
                    ("Confirm", f"new:confirm:{active.session_id}"),
                    ("Cancel", f"new:cancel:{active.session_id}"),
                ]
            ),
        )

    def new_session_delivery_notice(self, topic_id: int) -> str | None:
        delivery = self.state.delivery.topic_unknown_final_control_wait(topic_id)
        if delivery == "outstanding":
            action = (
                "Ответьте /delivery на предупреждение Hub, чтобы открыть варианты."
                if self.config.hub_delivery_hold_recovery_enabled
                else "Подробности доступны в /status."
            )
            return "Доставка сохранённого ответа не подтверждена. /new заблокирована. " + action
        if delivery == "queue_only":
            return (
                "Очередь может продолжаться. Для /new требуется отдельное решение владельца "
                "по неподтверждённой доставке сохранённого ответа в локальном управлении Hub."
            )
        return None

    def model_refresh_acknowledgement(self, agent_id: str, *, external_worker: bool) -> str:
        if self.config.require_agent(agent_id).runtime == "claude":
            return "Refreshing configured choices…"
        if external_worker:
            return "Refresh queued for monitor; reopen /model after its next check."
        return "Refreshing catalog…"

    def native_transfer_refusal(self, session: SessionRecord | None) -> TextCommandDecision | None:
        if session is None or self.config.require_agent(session.agent_id).runtime != "claude":
            return None
        permissions = self.config.claude_file_permissions
        if (
            permissions is not None
            and permissions.profile == "host"
            and permissions.route_environment is not None
        ):
            # The local hand-off opens the same session directory under the
            # session writer lock (claude_local); every Hub turn takes that lock.
            return None
        detail = (
            "Claude native session transfer is not supported yet. Writer ownership is "
            "unchanged; this command did not invoke the provider."
        )
        if session.writer_mode == "local":
            detail += " A retained local lease requires local reconciliation before Telegram work can resume."
        return TextCommandDecision(detail)

    def model_menu(
        self,
        topic: TopicRecord,
        agent_id: str,
        catalog: CatalogSnapshot,
        *,
        page: int = 0,
    ) -> HtmlCommandDecision:
        self._require_catalog(agent_id, catalog)
        active = self.state.active_session(topic.topic_id)
        agent = self.config.require_agent(agent_id)
        page_count = max(
            1,
            (len(catalog.models) + self.MODEL_PAGE_SIZE - 1) // self.MODEL_PAGE_SIZE,
        )
        if page < 0 or page >= page_count:
            raise ModelSelectionError("model catalog page is unavailable")
        outcomes = self.state.model_outcomes(agent_id)
        current = [active.model] if active and active.agent_id == agent_id else []
        ranked = rank_models(catalog.models, outcomes, [*current, agent.default_model])
        start = page * self.MODEL_PAGE_SIZE
        models = ranked[start : start + self.MODEL_PAGE_SIZE]
        values = []
        for model in models:
            marker = (
                "✓ "
                if active and active.agent_id == agent_id and active.model == model.model_id
                else ""
            )
            new_prefix = menu_mark(model, outcomes)
            values.append(
                (f"{marker}{new_prefix}{model.label}", f"choose:{agent_id}:{model.callback_key}")
            )
        navigation: list[tuple[str, str]] = []
        if page > 0:
            navigation.append(("←", f"models:{agent_id}:{page - 1}"))
        navigation.append(("🔄 Обновить", f"modelrefresh:{agent_id}:{page}"))
        if page + 1 < page_count:
            navigation.append(("→", f"models:{agent_id}:{page + 1}"))
        keyboard = cast(
            list[list[dict[str, str]]],
            # One model per row: long names differ at the end and must not be cut off.
            self._inline_grid(bind_controls(self.state, topic.topic_id, values), width=1)[
                "inline_keyboard"
            ],
        )
        keyboard.extend(
            cast(
                list[list[dict[str, str]]],
                self._inline_grid(bind_controls(self.state, topic.topic_id, navigation), width=3)[
                    "inline_keyboard"
                ],
            )
        )
        cached = " · cached" if catalog.last_failure_at is not None else ""
        description = f"{agent.display_name}: choose model · {page + 1}/{page_count}{cached}"
        refused = refused_note([(model.model_id, model.label) for model in models], outcomes)
        if refused:
            description += "\n" + refused
        if agent.runtime == "claude":
            description += "\nConfigured choices; availability unverified."
            if (
                active
                and active.agent_id == agent_id
                and not any(
                    model.model_id == active.model and active.effort in model.efforts
                    for model in catalog.models
                )
            ):
                description += (
                    f"\nCurrent: {active.model} · {active.effort} (outside configured choices)."
                )
        return HtmlCommandDecision(
            html.escape(description),
            {"inline_keyboard": keyboard},
        )

    def effort_menu(
        self,
        topic: TopicRecord,
        agent_id: str,
        callback_key: str,
        catalog: CatalogSnapshot,
    ) -> HtmlCommandDecision:
        self._require_catalog(agent_id, catalog)
        model = next(
            (item for item in catalog.models if item.callback_key == callback_key),
            None,
        )
        if model is None:
            raise ModelSelectionError("model selection is unavailable")
        active = self.state.active_session(topic.topic_id)
        values = []
        for effort in model.efforts:
            marker = (
                "✓ "
                if active
                and active.agent_id == agent_id
                and active.model == model.model_id
                and active.effort == effort
                else ""
            )
            values.append(
                (
                    f"{marker}{effort.title()}",
                    f"use:{agent_id}:{model.callback_key}:{effort}",
                )
            )
        return HtmlCommandDecision(
            html.escape(f"{model.label}: choose effort"),
            self._inline_grid(bind_controls(self.state, topic.topic_id, values)),
        )

    def apply_model_selection(
        self,
        topic: TopicRecord,
        agent_id: str,
        callback_key: str,
        effort: str,
        catalog: CatalogSnapshot,
        *,
        expected_session_id: str | None = None,
    ) -> TextCommandDecision:
        self._require_catalog(agent_id, catalog)
        selected = next(
            (item for item in catalog.models if item.callback_key == callback_key),
            None,
        )
        if selected is None or effort not in selected.efforts:
            raise ModelSelectionError("provider selection is no longer available")

        model = selected.model_id
        active = self.state.active_session(topic.topic_id)
        if (
            expected_session_id is not None
            and (active.session_id if active else "") != expected_session_id
        ):
            raise StateError("active session changed; open controls again")
        agent = self.config.require_agent(agent_id)
        if active is None:
            replacement = self.state.activate_agent(
                topic.topic_id,
                agent_id,
                model,
                effort,
                expected_session_id=(
                    expected_session_id if expected_session_id is not None else ""
                ),
            )
            return TextCommandDecision(
                f"{agent.display_name} · {model} · {effort.title()} will start on the next "
                f"message (generation {replacement.generation})."
            )
        if active.writer_mode != "telegram":
            command = "/release" if active.writer_mode == "terminal" else "/return"
            raise StateError(f"Use {command} before changing provider settings")
        if active.agent_id != agent_id:
            replacement = self.state.activate_agent(
                topic.topic_id,
                agent_id,
                model,
                effort,
                expected_session_id=active.session_id,
            )
            if (replacement.model, replacement.effort) != (model, effort):
                replacement = self.state.replace_active_session(
                    topic.topic_id,
                    model=model,
                    effort=effort,
                    expected_session_id=replacement.session_id,
                    runtime=agent.runtime,
                )
            return TextCommandDecision(
                f"{agent.display_name} is now active (generation {replacement.generation}). "
                "The selection applies only to this topic. No prior agent history was injected; use /context when you explicitly want it."
            )
        if (active.model, active.effort) == (model, effort):
            return TextCommandDecision("This provider, model, and effort are already active.")
        replacement = self.state.replace_active_session(
            topic.topic_id,
            model=model,
            effort=effort,
            expected_session_id=active.session_id,
            runtime=agent.runtime,
            keep_model_handoff=self.config.session_handoff and agent.runtime == "codex",
        )
        return TextCommandDecision(
            f"{agent.display_name} · {model} · {effort.title()} will start on the next "
            f"message (generation {replacement.generation})."
        )
