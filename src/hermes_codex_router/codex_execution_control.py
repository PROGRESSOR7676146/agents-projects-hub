"""One accepted turn's mandatory result callbacks and independent stop observer."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from time import monotonic, sleep

from .codex_appserver import CodexAppServerClient, TurnResult
from .codex_live_control import CodexLiveControl, ControlClient
from .diagnostic_log import survived
from .execution_journal import ExecutionJournal
from .hub_config import HubConfig
from .sqlite_contention import is_sqlite_contention
from .state import HubState, ProviderJobRecord
from .worker_activity_barrier import WorkerActivityBarrier
from .worker_execution import ProviderTurnStopped, wait_for_codex_provider_turn


def _save_checkpoint(journal: ExecutionJournal, write: Callable[[], None]) -> None:
    """Retry only this idempotent local write, never the stream or a provider call."""
    # A normal busy timeout is five seconds. Keep the accepted stream and
    # independent control observer alive through a short burst of writers.
    # Each new transaction checks the invocation lease again. A SQLite call
    # already in progress can finish beyond the retry deadline.
    deadline = monotonic() + 30
    reported = False
    while True:
        try:
            write()
            return
        except sqlite3.OperationalError as error:
            if not is_sqlite_contention(error) or journal.connection.in_transaction:
                raise
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise
            if not reported:
                survived("codex_execution_control.checkpoint_contention", error)
                reported = True
            sleep(min(0.1, remaining))
            if monotonic() >= deadline:
                raise


def wait_for_controlled_codex_turn(
    client: CodexAppServerClient,
    state: HubState,
    config: HubConfig,
    *,
    journal: ExecutionJournal,
    job: ProviderJobRecord,
    worker_id: str,
    thread_id: str,
    turn_id: str,
    transport_mode: str | None,
    client_factory: Callable[[], ControlClient],
    activity: WorkerActivityBarrier | None = None,
) -> TurnResult:
    token = job.lease_token
    assert token is not None
    control = CodexLiveControl(
        config=config,
        state_factory=lambda: HubState.open_existing(
            config.state_path,
            codex_permission_profile=config.codex_permission_profile,
            contention_timeout_seconds=0.1,
        ),
        client_factory=client_factory,
        job=job,
        worker_id=worker_id,
        thread_id=thread_id,
        turn_id=turn_id,
        transport_mode=transport_mode,
        close_owned_turn_client=client.close,
        activity=activity,
    )

    def save_item(item_id: str, text: str, phase: str) -> None:
        _save_checkpoint(
            journal, lambda: journal.record_item(job.job_id, token, item_id, text, phase)
        )

    def save_completion(result: TurnResult) -> None:
        _save_checkpoint(journal, lambda: journal.record_completion(job.job_id, token, result.text))

    with control.running():
        client.on_visible_item = save_item
        client.on_completed = save_completion
        try:
            result = wait_for_codex_provider_turn(client, turn_id)
            save_completion(result)
        finally:
            client.on_visible_item = None
            client.on_completed = None
    # This branch is reached only after exact completion, never on mere ACK.
    request = control.confirmed_interrupt_request or state.pending_emergency_stop_for_job(
        job.job_id
    )
    if request is not None:
        raise ProviderTurnStopped(request)
    control.raise_deferred_failure()
    return result
