"""Shared generic worker failure preparation; HubState owns the outcome commit."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from .codex_appserver import CodexTurnError
from .codex_failure import codex_failure_notice
from .codex_recovery import checkpoint_failure_notice
from .codex_retry_policy import preparation_retry_binding

if TYPE_CHECKING:
    from .hub_config import HubConfig
    from .state import HubState, ProviderJobRecord
    from .worker_execution import WorkerFailureClassification


def confirmed_owner_interruption(
    state: HubState, record: ProviderJobRecord, error: Exception, turn_status: str
) -> bool:
    """Classify worker health only after committing exact saved terminal evidence."""
    if not (
        isinstance(error, CodexTurnError)
        and error.interrupted
        and turn_status == "interrupted"
        and record.status == "indeterminate"
    ):
        return False
    control = state.codex_controls.read(record.job_id)
    return (
        control is not None
        and control["interrupt_source"] == "live"
        and control["stop_request_id"] is not None
        and control["interrupt_outcome"] == "matched_ack"
        and control["owner_quiesced_at"] is not None
    )


def commit_worker_failure_notice(
    state: HubState,
    config: HubConfig,
    job: ProviderJobRecord,
    token: str,
    *,
    root: Path,
    error: Exception,
    failure: WorkerFailureClassification,
    turn_status: str,
    fallback_notice: str,
    error_detail: str | None = None,
    decision_prompt: bool = False,
) -> ProviderJobRecord:
    runtime = config.require_agent(job.agent_id).runtime
    if failure.notice == "retry_binding":
        notice = (
            "Повтор не запущен. Не удалось подтвердить исходное задание, сессию или настройки Claude. Проверьте /status."
            if runtime == "claude"
            else codex_failure_notice(error)
        )
    elif failure.notice == "incoming_material":
        notice = "Агент не запущен: вложение не прошло проверку целостности. Отправьте его заново."
    elif failure.notice == "checkpoint":
        notice = checkpoint_failure_notice(state, job.job_id, error, turn_status=turn_status)
    else:
        notice = fallback_notice
    return state.terminate_provider_job_with_notice(
        job.job_id,
        token,
        status=failure.status,
        error_class=failure.error_class,
        error_code=failure.error_code,
        error_detail=error_detail,
        terminal_turn_status=turn_status if turn_status in {"failed", "interrupted"} else None,
        provider_runtime=runtime,
        preparation_retry=preparation_retry_binding(
            error, root=root, model_provider=config.codex_model_provider
        )
        if runtime == "codex"
        else None,
        sender_agent_id=job.agent_id,
        telegram_html=notice,
        decision_prompt=decision_prompt and failure.notice == "uncertain",
    )
