from __future__ import annotations

import os
import sqlite3
import subprocess
import threading
import time
import uuid
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

from .agent_letter_state import AgentLetterStore
from .claude_quota_observation import QuotaObservationCallback
from .claude_recovery import recover_claude_completion, recover_claude_job
from .claude_retry import ClaudeRetryBinding
from .claude_stream import ClaudeStreamError, ClaudeTerminalFailure, VisibleAssistantCallback
from .codex_appserver import (
    CodexAppServerClient,
)
from .codex_execution_control import wait_for_controlled_codex_turn
from .codex_failure import codex_preparation, partial_response_block, uncertain_provider_notice
from .codex_late_control import CodexControlMaintenance
from .codex_recovery import (
    reconcile_codex_completion,
    recover_codex_job,
)
from .codex_result_lifecycle import (
    post_completion_context,
    post_completion_limits,
    retire_completed_connection,
)
from .codex_switch_guard import worker_cycle, worker_start
from .controller_result_publication import (
    PreparedResultPublication,
    PreparedResultPublisher,
)
from .diagnostic_log import survived
from .execution_journal import ExecutionJournal
from .external_runtime import (
    ClaudeLaunchRefused,
    ExternalCliAdapter,
    ExternalRuntimeError,
    ProviderLimitError,
    ProviderUnavailableError,
    take_claude_subscription_tokens,
)
from .hub_config import HubConfig, claude_image_input_supported
from .notice_copy import limit_notice, not_started_notice
from .preacceptance_approvals import PreacceptanceApprovalState
from .project_resolution import (
    ProjectResolutionError,
    resolve_project_context,
    resolve_project_group,
)
from .provider_lease_heartbeat import maintain_provider_lease
from .registry import ExecutionRootError, Project, ProjectRegistry, load_registry
from .rotation_note import rotation_note
from .served_models import launch_check, route_ids
from .session_adoption_policy import validate_adoption_mode
from .session_adoption_state import CodexSessionOrigins
from .session_connect import ConnectCandidate, SessionConnectStore
from .session_handoff import turn_note as handoff_turn_note
from .state import HubState, ProviderJobRecord, StateError, TopicRecord
from .state_errors import ConnectPermissionSelectionChanged
from .state_runtime_health import REPEATED_REFUSAL_LIMIT, REQUEST_REFUSAL_CODES
from .supervisor import CodexAppServerSupervisor
from .telegram_interaction import (
    telegram_contract_checkpoint,
    telegram_developer_instructions,
)
from .turn_observation import TurnObservation
from .uncertain_decision_state import UncertainDecisionState
from .worker_activity import codex_activity_for_turn
from .worker_activity_barrier import WorkerActivityBarrier
from .worker_claude_observations import claude_stream_observers
from .worker_execution import (
    ProviderSessionPreparationError,
    ProviderTurnStopped,
    WorkerFailureClassification,
    classify_worker_failure,
    codex_provider_prompt,
    codex_turn_text,
    external_provider_prompt,
    invoke_external_provider_turn,
    open_codex_provider_thread,
    prepare_claude_execution,
    prepare_codex_worker_result,
    prepare_external_worker_result,
    prepare_worker_artifacts,
    prepare_worker_materials,
    prepare_worker_staging_directory,
    require_exact_retry_transport,
    require_provider_job_lease,
    resolve_external_worker_target,
    revalidate_worker_execution_root,
    should_transfer_legacy_fallback,
    start_codex_provider_turn,
    validate_provider_worker_binding,
    worker_needs_full_telegram_contract,
)
from .worker_failure_notice import commit_worker_failure_notice, confirmed_owner_interruption
from .worker_identity import worker_instance_id


class ExternalQueueWorkerError(RuntimeError):
    pass


class ExternalQueueWorker:
    """One provider-scoped queue worker with no Telegram transport capability."""

    _LOCAL_RUNTIMES = frozenset({"codex", "claude", "opencode", "antigravity"})

    def __init__(
        self,
        config: HubConfig,
        agent_id: str = "codex",
        *,
        registry: ProjectRegistry | None = None,
        supervisor: CodexAppServerSupervisor | None = None,
        adapter: ExternalCliAdapter | None = None,
        worker_id: str | None = None,
        worker_slot: int = 1,
        claude_subscription_tokens: dict[str, str] | None = None,
    ) -> None:
        if config.dispatch_mode != "queue" or config.queue_runtime != "external":
            raise ExternalQueueWorkerError(
                "external worker requires queue dispatch with external runtime"
            )
        self.config = config
        try:
            self.agent = config.require_agent(agent_id)
        except KeyError as exc:
            raise ExternalQueueWorkerError(f"unknown external worker agent_id: {agent_id}") from exc
        configured_workers = config.external_worker_agent_ids or ("codex",)
        if self.agent.agent_id not in configured_workers:
            raise ExternalQueueWorkerError(
                f"agent {agent_id} is not configured for an external worker"
            )
        if self.agent.runtime not in self._LOCAL_RUNTIMES:
            raise ExternalQueueWorkerError(
                "external worker supports codex, claude, opencode, and antigravity"
            )
        if self.agent.managed_externally:
            raise ExternalQueueWorkerError("external worker agent must be locally managed")
        if self.agent.runtime == "codex" and worker_slot > 1 and config.manage_codex_server:
            raise ExternalQueueWorkerError(
                "multiple Codex slots require a separately managed server"
            )
        if worker_slot < 1 or worker_slot > config.worker_count_for_agent(agent_id):
            raise ExternalQueueWorkerError("worker slot is not configured for this agent")
        validate_adoption_mode(config)
        self.registry = registry or load_registry(config.registry_path)
        self.state = HubState.open(
            config.state_path, codex_permission_profile=config.codex_permission_profile
        )
        self.letters = AgentLetterStore(
            self.state,
            agent_name=self.agent.display_name,
            static_groups=tuple(
                (item.project_id, item.telegram_chat_id)
                for item in config.projects
                if item.telegram_chat_id is not None
            ),
        )
        try:
            self.state.reconcile_legacy_execution_scopes(
                {project.project_id: project.root for project in self.registry.projects}
            )
        except BaseException:
            self.state.close()
            raise
        self.worker_id = worker_id or worker_instance_id(self.agent.agent_id, worker_slot)
        self._started_at = datetime.now(timezone.utc)
        self._process_start_marker = uuid.uuid4().hex
        self._preacceptance_epoch = None
        if (
            self.agent.runtime == "codex"
            and config.hub_bot is not None
            and config.outbox_runtime == "external"
        ):
            try:
                self._preacceptance_epoch = PreacceptanceApprovalState(self.state).register_runtime(
                    agent_id=self.agent.agent_id,
                    worker_slot=worker_slot,
                    instance_token=self._process_start_marker,
                    now=self._started_at,
                )
            except BaseException:
                self.state.close()
                raise
        self._last_success_at: datetime | None = None
        self._last_error_code: str | None = None
        self._health_cache_lock = threading.Lock()
        self._health_publication = 0
        self._last_idle_health_signature: tuple[object, ...] | None = None
        self._last_idle_health_publish = 0.0
        # ADR 0084: repeated request refusals without a success are component evidence.
        self._consecutive_refusals = 0
        self._provider_state = "unknown"
        self._quota_remaining_percent: float | None = None
        self._quota_reset_at: datetime | None = None
        self.supervisor: CodexAppServerSupervisor | None = None
        self.adapter: ExternalCliAdapter | None = None
        self._agy_proof_job: str | None = None
        self._codex_client: CodexAppServerClient | None = None
        self._codex_transport_mode: str | None = None
        self._owned_supervisor: CodexAppServerSupervisor | None = None
        self._socket_retirement_started = False
        if self.agent.runtime == "codex":
            self.supervisor = supervisor or CodexAppServerSupervisor(
                config.codex_socket_path,
                manage_process=config.manage_codex_server,
                stdio_executable=config.codex_stdio_executable,
                model_provider=config.codex_model_provider,
                permission_profile=config.codex_permission_profile,
            )
            if supervisor is None:
                self._owned_supervisor = self.supervisor
        else:
            self.adapter = adapter or ExternalCliAdapter(
                self.agent.runtime,
                executable=self.agent.executable,
                runtime_home=self.agent.runtime_home,
                claude_auth_route=self.agent.auth_route,
                claude_token_by_project=dict(self.agent.subscription_token_by_project),
                # The process entry point normally took the tokens out of the
                # environment already, so no helper can inherit them (ADR 0082).
                claude_subscription_tokens=(
                    claude_subscription_tokens
                    if claude_subscription_tokens is not None
                    else take_claude_subscription_tokens(os.environ)
                )
                if self.agent.runtime == "claude"
                else None,
                model_unserved=launch_check(config.state_path, self.agent),
                route_ids=route_ids(config.state_path, self.agent),
            )
        self._stop = threading.Event()
        self.activity = WorkerActivityBarrier()
        self._connect_thread: threading.Thread | None = None
        self._last_connect_poll: float | None = None
        self._closed = False
        self._publish_health()

    def close(self) -> None:
        if self._closed:
            return
        self.stop()
        self.request_drain()
        # A timeout is not permission to close resources beneath live owners.
        # Includes control/connect cleanup and children of admitted operations.
        while not self.activity.drained:
            time.sleep(0.05)
        supervisor = self._owned_supervisor
        if supervisor is not None:
            supervisor.retire_socket_admission()
        client = self._codex_client
        try:
            self._discard_client(report_close_error=True)
        except Exception:
            # Ordinary result retirement must detach a broken client. During
            # final shutdown only, retain its identity for an explicit recheck.
            self._codex_client = client
            raise
        finally:
            if supervisor is not None:
                try:
                    # Admitted operations have finished. A failed client close
                    # must not leave owned socket loops waiting on a live peer.
                    supervisor.stop()
                finally:
                    # Also retain custody if peer stop fails or earlier stdio
                    # makes the socket-only observation permanently ineligible.
                    supervisor.wait_for_socket_threads()
        if self.supervisor is not None and supervisor is None:
            self.supervisor.stop()
        self.state.close()
        self._closed = True

    def shutdown_receipt(self) -> dict[str, object]:
        if not self._closed:
            raise ExternalQueueWorkerError("worker cleanup is unconfirmed")
        return {
            "event": "worker_shutdown_complete",
            "scope": "owned_worker_resources",
            "worker_id": self.worker_id,
            "pid": os.getpid(),
            "process_start_marker": self._process_start_marker,
            "started_at": self._started_at.isoformat(),
            "socket_threads_drained": self.socket_threads_drained,
        }

    def stop(self) -> None:
        self._stop.set()

    def request_drain(self) -> None:
        """Close this incarnation's admission; let admitted operations finish."""
        self.activity.request_drain()

    @property
    def socket_threads_drained(self) -> bool | None:
        """In-process observation; an injected/shared owner cannot supply proof."""
        supervisor = self.supervisor
        if (
            supervisor is not self._owned_supervisor
            or type(supervisor) is not CodexAppServerSupervisor
        ):
            return None
        return supervisor.socket_threads_drained

    def _retire_idle_socket_client(self) -> None:
        # Called only by the productive owner after all admitted cleanup exits.
        if self._socket_retirement_started or not self.activity.drained:
            return
        self._socket_retirement_started = True
        supervisor = self.supervisor
        if (
            supervisor is not self._owned_supervisor
            or type(supervisor) is not CodexAppServerSupervisor
        ):
            return
        supervisor.retire_socket_admission()
        if supervisor.socket_threads_drained is not None:
            # An unconfirmed close remains accounted for by socket activity.
            # Never close a stdio peer or an injected supervisor for this proof.
            self._discard_client()

    def _client(self) -> CodexAppServerClient:
        if self.supervisor is None:
            raise ExternalQueueWorkerError("Codex client requested for a non-Codex worker")
        if self._codex_client is None:
            self._codex_client = self.supervisor.client()
            self._codex_transport_mode = getattr(self._codex_client, "transport_mode", None)
        return self._codex_client

    def _discard_client(
        self,
        *,
        expected_client: CodexAppServerClient | None = None,
        report_close_error: bool = False,
    ) -> None:
        client = expected_client if expected_client is not None else self._codex_client
        if self._codex_client is client:
            self._codex_client = None
        if client is not None:
            try:
                client.close()
            except Exception as survived_error:
                survived("external_worker.client_close", survived_error)
                if report_close_error:
                    raise

    def _restore_codex_socket_at_idle(self) -> None:
        # The productive worker calls this only between run_cycle invocations.
        # Its cached stdio client may retain a different native writer, so close
        # it only after the shared socket has answered a metadata handshake.
        if self.supervisor is not None and self.supervisor.restore_socket_at_idle():
            self._discard_client()

    def _record_event(self, level: str, code: str, detail: str) -> None:
        try:
            event_state = HubState.open_existing(
                self.config.state_path,
                codex_permission_profile=self.config.codex_permission_profile,
                contention_timeout_seconds=1,
            )
            try:
                event_state.record_runtime_event(self.agent.agent_id, level, code, detail)
            finally:
                event_state.close()
        except Exception as survived_error:
            survived("external_worker.runtime_event_record", survived_error)

    def _publish_health(
        self,
        *,
        state: HubState | None = None,
        activity_state: str = "idle",
        active_job: ProviderJobRecord | None = None,
    ) -> None:
        """Best-effort cached liveness; health reporting never stops useful work."""
        target = state or self.state
        publication: int | None = None
        published = False
        idle = False
        signature: tuple[object, ...] = ()
        observed_at = 0.0
        try:
            error_code = self._last_error_code or (
                "codex_approvals_unavailable"
                if self.supervisor is not None
                and self.config.codex_permission_profile != "full"
                and not self.supervisor.human_approvals_available()
                else None
            )
            idle = activity_state == "idle" and active_job is None
            signature = (
                error_code,
                self._provider_state,
                self._quota_remaining_percent,
                self._quota_reset_at,
                self._last_success_at,
            )
            observed_at = time.monotonic()
            with self._health_cache_lock:
                if (
                    idle
                    and signature == self._last_idle_health_signature
                    and observed_at - self._last_idle_health_publish < 10.0
                ):
                    return
                self._health_publication += 1
                publication = self._health_publication
                self._last_idle_health_signature = None
            target.upsert_runtime_health(
                component="provider_worker",
                instance_id=self.worker_id,
                runtime=self.agent.runtime,
                agent_id=self.agent.agent_id,
                pid=os.getpid(),
                process_start_marker=self._process_start_marker,
                started_at=self._started_at,
                heartbeat_at=datetime.now(timezone.utc),
                success_at=self._last_success_at,
                error_code=error_code,
                activity_state=activity_state,
                active_job_id=None if active_job is None else active_job.job_id,
                active_lease_expires_at=(
                    None
                    if active_job is None or active_job.lease_expires_at is None
                    else datetime.fromisoformat(active_job.lease_expires_at)
                ),
                provider_state=self._provider_state,
                quota_remaining_percent=self._quota_remaining_percent,
                quota_reset_at=self._quota_reset_at,
            )
            published = True
        except Exception as survived_error:
            survived("external_worker.health_publish", survived_error)
        finally:
            if publication is not None:
                with self._health_cache_lock:
                    if published and idle and publication == self._health_publication:
                        self._last_idle_health_signature = signature
                        self._last_idle_health_publish = observed_at
                    else:
                        # Concurrent or failed writes make the last persisted
                        # activity uncertain. Invalidate an overlapping idle
                        # publication too, so the next poll can repair it.
                        self._health_publication += 1
                        self._last_idle_health_signature = None

    def run_forever(self, *, poll_seconds: float = 0.2) -> None:
        if poll_seconds <= 0:
            raise ExternalQueueWorkerError("poll_seconds must be positive")
        connect_thread: threading.Thread | None = None
        control_thread: threading.Thread | None = None
        maintenance: CodexControlMaintenance | None = None
        try:
            with self.activity.operation() as admitted:
                if not admitted:
                    self._retire_idle_socket_client()
                    return
                if self.supervisor is not None:
                    self.supervisor.start()
                if self.agent.runtime == "codex":
                    assert self.supervisor is not None
                    supervisor = self.supervisor
                    worker_start(
                        self.config, supervisor, self.worker_id, self._process_start_marker
                    )
                    maintenance = CodexControlMaintenance(
                        self.config,
                        worker_id=self.worker_id,
                        agent_id=self.agent.agent_id,
                        client_factory=lambda deadline: supervisor.client(
                            allow_fallback=False, deadline=deadline
                        ),
                        stop=self._stop,
                        activity=self.activity,
                    )
                    control_thread = self.activity.thread(
                        target=maintenance.run_forever,
                        name=f"{self.worker_id}-control",
                        daemon=True,
                    )
                    control_thread.start()
                    connect_thread = self.activity.thread(
                        target=self._run_connect_forever,
                        name=f"{self.worker_id}-connect",
                        daemon=True,
                    )
                    connect_thread.start()
                    self._connect_thread = connect_thread
            while not self._stop.is_set():
                try:
                    worked = self.run_cycle()
                except Exception as exc:
                    self._record_event("error", "worker_cycle_error", type(exc).__name__)
                    worked = False
                if self.activity.draining:
                    self._retire_idle_socket_client()
                self._stop.wait(0.01 if worked else poll_seconds)
        except KeyboardInterrupt:
            return
        finally:
            self._stop.set()
            try:
                if maintenance is not None:
                    maintenance.close_client()
            finally:
                for thread in (control_thread, connect_thread):
                    if thread is not None and thread.ident is not None:
                        thread.join()
                self._connect_thread = None

    def _run_connect_forever(self) -> None:
        """Serve metadata requests while the productive worker waits on a turn."""
        while not self._stop.is_set() and not self.activity.draining:
            try:
                state = HubState.open(
                    self.config.state_path,
                    codex_permission_profile=self.config.codex_permission_profile,
                )
                try:
                    while not self._stop.is_set() and not self.activity.draining:
                        worked = self._run_connect_cycle(state=state)
                        self._last_connect_poll = time.monotonic()
                        self._stop.wait(0.01 if worked else 0.2)
                finally:
                    state.close()
            except Exception as exc:
                self._record_event("error", "connect_worker_cycle_error", type(exc).__name__)
                self._stop.wait(1)

    def run_cycle(self) -> bool:
        """Lease and execute at most one job for this worker's sole agent."""
        with self.activity.operation() as admitted:
            if not admitted:
                return False
            with worker_cycle(self.agent.runtime) as ready:
                return self._run_admitted_cycle() if ready else False

    def _run_admitted_cycle(self) -> bool:
        if self._stop.is_set():
            return False
        if isinstance(self.supervisor, CodexAppServerSupervisor):
            self._restore_codex_socket_at_idle()
        self._publish_health()
        if self.agent.runtime == "codex":
            assert self.supervisor is not None
            if recover_codex_job(
                self.state,
                self.config,
                self.registry,
                self.agent.agent_id,
                self.worker_id,
                self.supervisor.client,
            ):
                return True
            if TurnObservation(self.state, self.config).run_once(self.supervisor.client):
                return True
        if self.agent.runtime == "claude" and recover_claude_job(
            self.state, self.config, self.registry, self.agent.agent_id, self.worker_id
        ):
            return True
        # An executing Claude lease can expire after the journal scan above.
        # Only the journal may settle it, including any saved answer and correction.
        self.state.recover_stale_provider_jobs(
            agent_id=self.agent.agent_id, leased_only=self.agent.runtime == "claude"
        )
        if self._stop.is_set():
            return False
        job = self.state.lease_provider_job(
            self.agent.agent_id,
            self.worker_id,
            max_parallel_roots=self.config.max_parallel_roots,
            scheduler_agents=self.config.external_worker_agent_ids,
            agent_capacities={
                agent: self.config.worker_count_for_agent(agent)
                for agent in self.config.external_worker_agent_ids or ("codex",)
            },
        )
        if job is None:
            if self.agent.runtime != "codex":
                return False
            if (
                self._connect_thread is not None
                and self._connect_thread.is_alive()
                and self._last_connect_poll is not None
                and time.monotonic() - self._last_connect_poll < 1.0
            ):
                return False
            # Retain the foreground fallback when the background poller has
            # stopped or has not completed a poll recently.
            return self._run_connect_cycle()
        if self._stop.is_set():
            assert job.lease_token is not None
            self.state.release_provider_job_lease(job.job_id, job.lease_token)
            return False
        self._publish_health(activity_state="leased", active_job=job)
        self._execute(job)
        completed = self.state.get_provider_job(job.job_id)
        if completed.status == "result_ready":
            self._last_success_at = datetime.now(timezone.utc)
            self._consecutive_refusals = 0
            self._last_error_code = None
            self._provider_state = "ready"
            self._quota_remaining_percent = None
            self._quota_reset_at = None
        self._publish_health()
        return True

    def _run_connect_cycle(self, *, state: HubState | None = None) -> bool:
        """Handle one leased metadata request with an independent Codex client."""
        with self.activity.operation() as admitted:
            if not admitted:
                return False
            with worker_cycle(self.agent.runtime) as ready:
                return self._run_admitted_connect_cycle(state=state) if ready else False

    def _run_admitted_connect_cycle(self, *, state: HubState | None = None) -> bool:
        current_state = state or self.state
        store = SessionConnectStore(current_state)
        workflow = store.lease_worker(self.worker_id)
        if workflow is None:
            return False
        client: CodexAppServerClient | None = None
        try:
            store.require_permission_selection(workflow)
            if workflow.canonical_root is None:
                raise ExternalQueueWorkerError("connect project is missing")
            if workflow.project_id is None:
                raise ExternalQueueWorkerError("connect project is missing")
            if workflow.destination_chat_id is not None:
                resolve_project_context(
                    self.config,
                    current_state,
                    chat_id=workflow.destination_chat_id,
                    expected_project_id=workflow.project_id,
                    expected_root=workflow.canonical_root,
                )
            else:
                resolve_project_group(
                    self.config,
                    current_state,
                    project_id=workflow.project_id,
                    expected_root=workflow.canonical_root,
                )
            assert self.supervisor is not None
            client = self.supervisor.client(allow_fallback=False)
            client.initialize()
            if workflow.stage == "discovering":
                discovered = client.list_connectable_threads(root=workflow.canonical_root)
                store.finish_discovery(
                    workflow.workflow_id,
                    workflow.lease_token,
                    tuple(
                        ConnectCandidate("", item.thread_id, item.safe_label, item.updated_at)
                        for item in discovered
                    ),
                )
            elif workflow.stage == "activation_requested":
                if workflow.source_thread_id is None:
                    raise ExternalQueueWorkerError("connect source is missing")
                metadata = client.read_thread_metadata(
                    thread_id=workflow.source_thread_id,
                    cwd=workflow.canonical_root,
                )
                store.prepare_marker(
                    workflow.workflow_id,
                    workflow.lease_token,
                    model_provider=metadata.model_provider,
                )
            else:
                raise ExternalQueueWorkerError("connect workflow stage is not executable")
        except Exception as exc:
            safe_code = (
                exc.code
                if isinstance(exc, ConnectPermissionSelectionChanged)
                else str(exc)
                if type(exc).__name__ == "CodexMetadataError"
                else "metadata_unavailable"
            )
            store.fail_worker(workflow.workflow_id, workflow.lease_token, safe_code)
        finally:
            if client is not None:
                client.close()
        return True

    def _maintain_provider_lease(
        self, job: ProviderJobRecord, token: str, stop: threading.Event
    ) -> None:
        maintain_provider_lease(
            self.config,
            job.job_id,
            token,
            stop,
            on_renewed=lambda state, refreshed: self._publish_health(
                state=state, activity_state="executing", active_job=refreshed
            ),
            on_failure=lambda error: self._record_event(
                "warning", "worker_heartbeat_error", type(error).__name__
            ),
        )

    def _execute(self, job: ProviderJobRecord) -> None:
        self._agy_proof_job = None
        lease_token = require_provider_job_lease(job, error_factory=ExternalQueueWorkerError)
        try:
            target = resolve_external_worker_target(self.config, self.state, job)
        except ProjectResolutionError as exc:
            self.state.terminate_provider_job_with_notice(
                job.job_id,
                lease_token,
                status="failed",
                expected_status="leased",
                error_class="pre_execution",
                error_code=str(exc),
                provider_runtime=self.agent.runtime,
                sender_agent_id=self.agent.agent_id,
                telegram_html=(
                    f"{self.agent.display_name} did not start: the project binding is invalid; verify it locally."
                ),
            )
            self._last_error_code = str(exc)[:128]
            self._provider_state = "unavailable"
            return
        assert isinstance(target.project, Project) and isinstance(target.topic, TopicRecord)
        try:
            # Pin the optional note before creating any native session or execution evidence.
            summary = rotation_note(self.state, job)
        except (StateError, OSError, sqlite3.Error):
            self.state.terminate_provider_job_with_notice(
                job.job_id,
                lease_token,
                status="failed",
                expected_status="leased",
                error_class="pre_execution",
                error_code="rotation_note_invalid",
                provider_runtime=self.agent.runtime,
                sender_agent_id=self.agent.agent_id,
                telegram_html="Не удалось проверить резюме темы. Задача не запускалась.",
            )
            self._last_error_code = "rotation_note_invalid"
            return
        self.registry = target.registry
        project = target.project
        topic = target.topic
        executing = self.state.mark_provider_job_executing(job.job_id, lease_token, honor_stop=True)
        if executing.status == "cancelled":
            self._record_event("info", "provider_turn_stopped", self.agent.agent_id)
            return
        self._publish_health(activity_state="executing", active_job=executing)
        token = executing.lease_token
        assert token is not None
        heartbeat_stop = threading.Event()

        heartbeat = self.activity.thread(
            target=lambda: self._maintain_provider_lease(executing, token, heartbeat_stop),
            name=f"{self.agent.agent_id}-worker-heartbeat",
            daemon=True,
        )
        heartbeat.start()
        try:
            target = revalidate_worker_execution_root(self.state, target)
            project = target.project
            with codex_preparation():
                validate_provider_worker_binding(self.state, executing, self.config, project.root)
            if self.agent.runtime == "codex":
                self._execute_codex(executing, token, project, topic, summary)
            else:
                self._execute_external(executing, token, project, topic, summary)
        except Exception as exc:
            self._record_failure(
                executing, token, Path(project.root), exc, has_rotation_note=bool(summary)
            )
        finally:
            heartbeat_stop.set()
            heartbeat.join(timeout=2)
            self._cleanup_incoming_material_staging(Path(project.root), executing.job_id)

    def _record_failure(
        self,
        executing: ProviderJobRecord,
        token: str,
        project_root: Path,
        exc: Exception,
        *,
        has_rotation_note: bool,
    ) -> None:
        """Commit the durable outcome of a failed execution; never raises.

        A covering stop can win the result, recovery or failure commit (R-021);
        the job is then already cancelled and the outcome is a stopped turn.
        """
        failure = classify_worker_failure(exc, runtime=self.agent.runtime)
        try:
            if self.agent.runtime == "claude" and recover_claude_completion(
                self.state,
                self.config,
                self.registry,
                self.agent.agent_id,
                executing.job_id,
                token,
            ):
                outcome = self.state.get_provider_job(executing.job_id)
                self._last_error_code = (
                    "claude_result_recovery_pending" if outcome.status == "executing" else None
                )
                self._provider_state = (
                    "ready" if outcome.status in {"result_ready", "cancelled"} else "unavailable"
                )
                return
            if failure.notice in {"provider_session_preparation", "claude_terminal"}:
                assert isinstance(exc, (ProviderSessionPreparationError, ClaudeTerminalFailure))
                self._record_known_claude_failure(executing, token, project_root, exc, failure)
            elif failure.notice == "execution_root":
                assert isinstance(exc, ExecutionRootError)
                self._last_error_code = failure.error_code
                self._provider_state = "unavailable"
                self.state.terminate_provider_job_with_notice(
                    executing.job_id,
                    token,
                    status=failure.status,
                    error_class=failure.error_class,
                    error_code=failure.error_code,
                    provider_runtime=self.agent.runtime,
                    sender_agent_id=self.agent.agent_id,
                    telegram_html=not_started_notice(
                        self.agent.display_name, failure.error_code, exc.public_message
                    ),
                )
            elif failure.notice == "emergency_stop":
                assert isinstance(exc, ProviderTurnStopped)
                self.state.cancel_active_provider_job(
                    executing.job_id,
                    token,
                    error_code=failure.error_code,
                    complete_stops=True,
                )
                self._last_error_code = None
                self._provider_state = "ready"
                self._record_event("info", "provider_turn_stopped", self.agent.agent_id)
            elif failure.notice == "provider_limit":
                assert isinstance(exc, ProviderLimitError)
                self._last_error_code = "provider_limit"
                self._provider_state = "limited"
                self._quota_remaining_percent = float(exc.limit.remaining_percent)
                self._quota_reset_at = datetime.fromtimestamp(exc.limit.resets_at, timezone.utc)
                self.state.terminate_provider_job_with_notice(
                    executing.job_id,
                    token,
                    status=failure.status,
                    error_class=failure.error_class,
                    error_code=failure.error_code,
                    provider_runtime=self.agent.runtime,
                    sender_agent_id=self.agent.agent_id,
                    telegram_html=limit_notice(self.agent.display_name),
                )
                self._record_event("warning", "provider_limit", exc.limit.to_json())
            elif failure.notice == "provider_unavailable":
                assert isinstance(exc, ProviderUnavailableError)
                self._record_unavailable(failure.error_code)
                self.state.terminate_provider_job_with_notice(
                    executing.job_id,
                    token,
                    status=failure.status,
                    error_class=failure.error_class,
                    error_code=failure.error_code,
                    provider_runtime=self.agent.runtime,
                    preparation_retry=ClaudeRetryBinding(project_root, self.config)
                    if type(exc) is ClaudeLaunchRefused and not has_rotation_note
                    else None,
                    sender_agent_id=self.agent.agent_id,
                    telegram_html=not_started_notice(
                        self.agent.display_name, failure.error_code, exc.public_message
                    ),
                )
                self._record_event("warning", "provider_unavailable", failure.error_code)
            else:
                recovered = False
                turn_status = "unknown"
                if failure.reconcile_codex:
                    supervisor = self.supervisor
                    assert supervisor is not None
                    control_available = self._codex_transport_mode in {"socket", "managed-socket"}
                    saved_stdio = self._codex_transport_mode == "stdio-fallback"
                    try:
                        turn_status = reconcile_codex_completion(
                            self.state,
                            self.config,
                            project_root=project_root,
                            job_id=executing.job_id,
                            lease_token=token,
                            agent_id=self.agent.agent_id,
                            client_factory=lambda: supervisor.client(
                                allow_fallback=saved_stdio, deadline=time.monotonic() + 2
                            ),
                            execution_error=exc,
                            interrupt_active_on_failure=control_available,
                        )
                        recovered = turn_status == "completed"
                    except ProviderTurnStopped:  # won the recovery commit (R-021)
                        turn_status = "stopped"
                    except Exception:
                        turn_status = "unknown"
                if recovered:
                    self._last_success_at = datetime.now(timezone.utc)
                    self._last_error_code = None
                    self._provider_state = "ready"
                    self._record_event("info", "provider_result_recovered", self.agent.agent_id)
                elif turn_status == "stopped":  # the stop already cancelled the job
                    self._last_error_code = None
                    self._provider_state = "ready"
                    self._record_event("info", "provider_turn_stopped", self.agent.agent_id)
                else:
                    self._last_error_code = type(exc).__name__[:128]
                    self._provider_state = "unavailable"
                    # Keep the provider's bounded diagnostic in the private state DB.
                    # Without it every app-server protocol or quota failure collapses
                    # to an unhelpful ``RpcError`` and cannot be repaired remotely.
                    error_detail = " ".join(str(exc).split())[:1000] or None
                    # Invocation has been marked executing; no automatic replay
                    # is safe without runtime-specific proof that it never began.
                    offer = failure.notice == "uncertain" and self._offers_decision(executing)
                    record = commit_worker_failure_notice(
                        self.state,
                        self.config,
                        executing,
                        token,
                        root=project_root,
                        error=exc,
                        failure=failure,
                        turn_status=turn_status,
                        error_detail=error_detail,
                        fallback_notice=self._claude_partial_notice(
                            executing,
                            token,
                            project_root,
                            uncertain_provider_notice(self.agent.display_name),
                        )
                        if failure.notice == "uncertain"
                        else "",
                        decision_prompt=offer,
                    )
                    if record.status == "cancelled" or confirmed_owner_interruption(
                        self.state, record, exc, turn_status
                    ):
                        self._last_error_code = None
                        self._provider_state = "ready"
                        self._record_event("info", "provider_turn_stopped", self.agent.agent_id)
                    else:
                        self._record_event(
                            "warning",
                            "queued_provider_error",
                            f"{failure.error_class}:{failure.error_code}",
                        )
        except Exception as survived_error:
            survived("external_worker.failure_notice_record", survived_error)
        if self.agent.runtime == "codex":
            self._discard_client()

    def _offers_decision(self, job: ProviderJobRecord) -> bool:
        """Offer the owner's Telegram decision only once the process provably ended."""
        if (
            self.agent.runtime not in {"claude", "antigravity"}
            or not self.config.hub_uncertain_decision_enabled
            or (self.agent.runtime == "antigravity" and self._agy_proof_job != job.job_id)
        ):
            return False
        try:
            if UncertainDecisionState(self.state).correction_linked(job.job_id):
                return False
            confirm = getattr(self.adapter, f"confirm_owned_{self.agent.runtime}_exit", None)
            return callable(confirm) and confirm() is True
        except Exception as error:
            survived("external_worker.uncertain_decision_proof", error)
            return False

    def _record_unavailable(self, error_code: str) -> None:
        """Keep the error visible; only a component failure, or the third request
        refusal in a row without a success, makes the provider unavailable."""
        self._last_error_code = error_code
        if error_code in REQUEST_REFUSAL_CODES:
            self._consecutive_refusals += 1
            if self._consecutive_refusals < REPEATED_REFUSAL_LIMIT:
                return
        self._provider_state = "unavailable"

    def _record_known_claude_failure(
        self,
        job: ProviderJobRecord,
        token: str,
        project_root: Path,
        error: ProviderSessionPreparationError | ClaudeTerminalFailure,
        failure: WorkerFailureClassification,
    ) -> None:
        """Publish a verified failure once; a covering stop owns cancellation."""
        record = self.state.terminate_provider_job_with_notice(
            job.job_id,
            token,
            status=failure.status,
            error_class=failure.error_class,
            error_code=failure.error_code,
            provider_runtime=self.agent.runtime,
            sender_agent_id=self.agent.agent_id,
            # Only a vetted provider sentence for a model refusal (ADR 0124).
            error_detail=(
                error.provider_reason if isinstance(error, ClaudeTerminalFailure) else None
            ),
            telegram_html=(
                self._claude_partial_notice(job, token, project_root, error.public_message)
                if isinstance(error, ClaudeTerminalFailure)
                else not_started_notice(
                    self.agent.display_name, failure.error_code, error.public_message
                )
            ),
        )
        self._quota_remaining_percent = None
        self._quota_reset_at = None
        if record.status == "cancelled":
            self._last_error_code = None
            self._provider_state = "ready"
            self._record_event("info", "provider_turn_stopped", self.agent.agent_id)
            return
        if failure.error_class == "quota":
            self._last_error_code = failure.error_code
            self._provider_state = "limited"
        else:
            self._record_unavailable(failure.error_code)
        self._record_event("warning", "claude_provider_failure", failure.error_code)

    def _claude_partial_notice(
        self, job: ProviderJobRecord, token: str, project_root: Path, notice: str
    ) -> str:
        """Expose provisional text only while its invocation binding is still valid."""
        if self.agent.runtime != "claude":
            return notice
        try:
            journal = ExecutionJournal(self.state)
            checkpoint = journal.read(job.job_id)
            if checkpoint is None or checkpoint["provider_thread_id"] is None:
                return notice
            partial = journal.validated_claude_partial(
                job.job_id, token, checkpoint["provider_thread_id"], cwd=project_root
            )
        except Exception as exc:
            survived("external_worker.claude_partial_binding", exc)
            return notice
        if not partial:
            return notice
        return notice + partial_response_block(partial)

    def _cleanup_incoming_material_staging(self, project_root: Path, job_id: str) -> None:
        directory = project_root / ".hub" / "incoming" / job_id
        try:
            if not directory.exists() and not directory.is_symlink():
                return
            if directory.is_symlink() or not directory.is_dir():
                directory.unlink(missing_ok=True)
                return
            for path in directory.iterdir():
                if path.is_file() or path.is_symlink():
                    path.unlink(missing_ok=True)
            directory.rmdir()
        except OSError as exc:
            self._record_event("warning", "incoming_staging_cleanup_error", type(exc).__name__)

    def _turn_notes(self, job: ProviderJobRecord, summary: str) -> str:
        """Per-turn contacts, handoff controls and explicit worktree context."""
        if job.idempotency_key.startswith("handoff-close:"):
            return ""  # A closeout cannot propose another handoff or a letter.
        notes = (
            self.letters.contacts_prompt(job),
            handoff_turn_note(self.state),
            summary,
        )
        return "\n\n".join(note for note in notes if note)

    def _needs_full_telegram_contract(self, job: ProviderJobRecord) -> bool:
        return worker_needs_full_telegram_contract(self.state, job, self.agent.runtime)

    def _execute_codex(
        self,
        job: ProviderJobRecord,
        token: str,
        project: Project,
        topic: TopicRecord,
        summary: str = "",
    ) -> None:
        assert self.supervisor is not None
        prepared = prepare_worker_materials(
            self.state,
            state_path=self.config.state_path,
            execution_root=Path(project.root),
            job=job,
            runtime="codex",
        )
        journal = ExecutionJournal(
            self.state, progress_enabled=self.config.outbox_runtime == "external"
        )
        with codex_preparation():
            origin = CodexSessionOrigins(self.state).get(job.session_id)
            if origin is not None:
                validate_adoption_mode(self.config, self.state._connection)
                current_session = self.state.get_session(job.session_id)
                root = project.root.resolve(strict=True)
                if (
                    origin.provider_thread_id != job.provider_session_id
                    or current_session.provider_session_id != origin.provider_thread_id
                    or origin.project_id != project.project_id
                    or origin.canonical_root != root
                    or current_session.writer_mode != "telegram"
                    or not any(
                        root.is_relative_to(allowed.resolve(strict=True))
                        for allowed in self.registry.allowed_roots
                    )
                ):
                    raise ExternalQueueWorkerError("adopted Codex binding mismatch")
                git_root = subprocess.run(
                    ("git", "-C", str(root), "rev-parse", "--show-toplevel"),
                    capture_output=True,
                    text=True,
                    timeout=5,
                    check=True,
                )
                if Path(git_root.stdout.strip()).resolve(strict=True) != root:
                    raise ExternalQueueWorkerError("adopted Codex project root mismatch")
            client = self._client()
            if origin is not None:
                metadata = client.read_thread_metadata(
                    thread_id=origin.provider_thread_id, cwd=origin.canonical_root
                )
                if (
                    metadata.thread_id != origin.provider_thread_id
                    or metadata.cwd != origin.canonical_root
                    or metadata.model_provider
                    not in {origin.model_provider, self.config.codex_model_provider}
                ):
                    raise ExternalQueueWorkerError("adopted Codex source mismatch")
            fallback_transfer = should_transfer_legacy_fallback(
                job,
                has_origin=origin is not None,
                model_provider=self.config.codex_model_provider,
                transport_mode=self._codex_transport_mode,
            )
            require_exact_retry_transport(job, fallback_transfer)
            turn_text = codex_turn_text(job, prepared)
            if fallback_transfer:
                visible_context = self.state.recent_external_context(
                    job.topic_id, self.agent.agent_id, limit=8
                )
                turn_text = codex_turn_text(
                    job,
                    prepared,
                    fallback_visible_context=visible_context,
                )
            staging_dir = prepare_worker_staging_directory(Path(project.root), job.job_id)
            full_contract = self._needs_full_telegram_contract(job) or fallback_transfer
            developer_instructions = telegram_developer_instructions(
                runtime="codex", new_session=full_contract
            )
            thread = open_codex_provider_thread(
                client,
                job,
                project,
                developer_instructions=developer_instructions,
                force_new_thread=fallback_transfer,
            )
            if origin is not None and (
                thread.thread_id != origin.provider_thread_id
                or thread.cwd != origin.canonical_root
                or thread.model_provider
                != (self.config.codex_model_provider or origin.model_provider)
            ):
                raise ExternalQueueWorkerError("adopted Codex resume identity mismatch")
            journal.record_thread(
                job.job_id,
                token,
                thread.thread_id,
                project.root,
                codex_permission_profile=thread.permission_profile,
            )
        with codex_activity_for_turn(
            client,
            self.state,
            self.config,
            job.job_id,
            token,
            project.root,
            runtime_epoch=self._preacceptance_epoch,
            prepared_thread_id=thread.thread_id,
        ) as accepted_activity:
            turn_id = start_codex_provider_turn(
                client,
                job,
                thread,
                project,
                prompt=codex_provider_prompt(
                    turn_text, staging_dir=staging_dir, contacts=self._turn_notes(job, summary)
                ),
                local_image_paths=prepared.local_image_paths,
            )
            journal.record_turn(job.job_id, token, turn_id)
            accepted_activity(thread.thread_id, turn_id)
            supervisor = self.supervisor
            result = wait_for_controlled_codex_turn(
                client,
                self.state,
                self.config,
                journal=journal,
                job=job,
                worker_id=self.worker_id,
                thread_id=thread.thread_id,
                turn_id=turn_id,
                transport_mode=self._codex_transport_mode,
                client_factory=lambda: supervisor.client(
                    allow_fallback=False, deadline=time.monotonic() + 2
                ),
                activity=self.activity,
            )
        post_completion_context(self.state, job.session_id, result)
        limits = post_completion_limits(client)
        artifacts = prepare_worker_artifacts(
            Path(project.root),
            job.job_id,
            self.config.state_path,
            report_rejections=True,
        )
        letter = self.letters.prepare(job, result.text, artifacts.artifacts)
        prepared_result = prepare_codex_worker_result(
            replace(result, text=letter.text),
            prepared,
            agent_name=self.agent.display_name,
            model=thread.model,
            effort=job.effort,
            session_label=(f"{project.display_name} · {topic.title} · {self.agent.display_name}"),
            limits=limits,
            artifact_notice=artifacts.visible_notice + letter.notice,
            trim_visible_text=True,
            empty_visible_text="Codex completed the turn without visible text.",
        )
        PreparedResultPublisher(
            state=self.state,
            state_path=self.config.state_path,
            cleanup_error=lambda code, detail: self._record_event("warning", code, detail),
        ).publish(
            PreparedResultPublication(
                job=job,
                project_root=Path(project.root),
                prepared_materials=prepared,
                visible_response=prepared_result.visible_response,
                telegram_html=prepared_result.telegram_html,
                provider_session_id=thread.thread_id,
                actual_model=thread.model,
                telegram_contract_version=telegram_contract_checkpoint(self.agent.runtime),
                artifacts=artifacts.artifacts,
                letter=letter.draft,
            )
        )

        retire_completed_connection(
            client,
            thread_id=thread.thread_id,
            turn_id=turn_id,
            retire=lambda: self._discard_client(expected_client=client, report_close_error=True),
            warning=lambda code, detail: self._record_event("warning", code, detail),
        )

    def _monitor_external_stop(
        self,
        adapter: ExternalCliAdapter,
        job: ProviderJobRecord,
        monitor_stop: threading.Event,
        interrupted_request: list[str],
    ) -> None:
        monitor_state = HubState.open(
            self.config.state_path,
            codex_permission_profile=self.config.codex_permission_profile,
        )
        try:
            while not monitor_stop.wait(0.2):
                request_id = monitor_state.pending_emergency_stop_for_job(job.job_id)
                if request_id is None:
                    continue
                try:
                    adapter.interrupt()
                except Exception as exc:
                    self._record_event(
                        "warning", "provider_interrupt_unconfirmed", type(exc).__name__
                    )
                else:
                    interrupted_request.append(request_id)
                return
        finally:
            monitor_state.close()

    def _execute_external(
        self,
        job: ProviderJobRecord,
        token: str,
        project: Project,
        topic: TopicRecord,
        summary: str = "",
    ) -> None:
        assert self.adapter is not None
        adapter = self.adapter
        if self.config.claude_image_input and not claude_image_input_supported(
            self.config.claude_file_permissions, self.config.claude_stream_input
        ):
            raise ProviderUnavailableError(
                "claude_image_configuration_conflict",
                "Claude image input cannot be combined with file tools.",
            )
        prepared = prepare_worker_materials(
            self.state,
            state_path=self.config.state_path,
            execution_root=Path(project.root),
            job=job,
            runtime=self.agent.runtime,
            claude_image_input=self.agent.runtime == "claude" and self.config.claude_image_input,
        )
        staging_dir = prepare_worker_staging_directory(Path(project.root), job.job_id)
        claude_session_binding = None
        claude_journal = None
        on_visible_assistant: VisibleAssistantCallback | None = None
        on_quota_observation: QuotaObservationCallback | None = None
        if self.agent.runtime == "claude":
            claude_journal, claude_session_binding = prepare_claude_execution(
                self.state, self.config, job, token, Path(project.root)
            )
            on_visible_assistant, on_quota_observation = claude_stream_observers(
                claude_journal,
                claude_session_binding,
                job.job_id,
                token,
                Path(project.root),
                self._record_event,
            )
        prepare_interrupt = getattr(adapter, "prepare_interruptible_turn", None)
        interrupt_prepared = callable(prepare_interrupt)
        if interrupt_prepared:
            prepare_interrupt()
            if self.agent.runtime == "antigravity":
                self._agy_proof_job = job.job_id
        monitor_stop = threading.Event()
        interrupted_request: list[str] = []

        monitor = self.activity.thread(
            target=lambda: self._monitor_external_stop(
                adapter, job, monitor_stop, interrupted_request
            ),
            name=f"{self.agent.agent_id}-emergency-stop",
            daemon=True,
        )
        monitor.start()
        try:
            from . import acp_queue
            from .claude_permission_host import hosted_claude_launch
            from .worker_claude_activity import claude_process_observation_for_turn
            from .worker_claude_corrections import corrections_for_turn

            with (
                hosted_claude_launch(
                    self.config,
                    self.state,
                    self.agent,
                    job,
                    token,
                    claude_session_binding.session_id if claude_session_binding else None,
                    Path(project.root),
                    is_new=bool(claude_session_binding and claude_session_binding.is_new),
                ) as hosted,
                claude_process_observation_for_turn(
                    self.state,
                    job.job_id,
                    token,
                    claude_session_binding,
                    str(project.root),
                    enabled=self.config.hub_bot is not None
                    and self.config.outbox_runtime == "external",
                ) as on_claude_process_started,
            ):
                if claude_session_binding and job.idempotency_key.startswith("preexecution-retry:"):
                    validate_provider_worker_binding(self.state, job, self.config, project.root)
                result = invoke_external_provider_turn(
                    adapter,
                    job,
                    project,
                    prompt=external_provider_prompt(
                        job,
                        prepared,
                        runtime=self.agent.runtime,
                        full_contract=self._needs_full_telegram_contract(job),
                        staging_dir=staging_dir,
                        contacts=self._turn_notes(job, summary),
                    ),
                    interrupt_prepared=interrupt_prepared,
                    staging_dir=staging_dir,
                    claude_session_binding=claude_session_binding,
                    acp=acp_queue.for_turn(
                        self.config, self.state, self.agent, job, token, Path(project.root)
                    ),
                    antigravity_seconds=self.config.antigravity_turn_seconds,
                    antigravity_progress=ExecutionJournal(
                        self.state, progress_enabled=self.config.outbox_runtime == "external"
                    ).antigravity_reporter(self.agent, job.job_id, token, Path(project.root))
                    if self.agent.runtime == "antigravity"
                    else None,
                    on_visible_assistant=on_visible_assistant,
                    on_quota_observation=on_quota_observation,
                    on_claude_process_started=on_claude_process_started,
                    claude_sandbox=hosted.sandbox if hosted else None,
                    claude_permission_wait=hosted.permission_wait if hosted else None,
                    claude_images=prepared.claude_images,
                    pending_stop_request=lambda: self.state.pending_emergency_stop_for_job(
                        job.job_id
                    ),
                    claude_corrections=corrections_for_turn(
                        self.config,
                        self.state,
                        job,
                        token,
                        Path(project.root),
                        runtime=self.agent.runtime,
                    ),
                )
            if claude_journal is not None and claude_session_binding is not None:
                try:
                    claude_journal.record_claude_completion(
                        job.job_id,
                        token,
                        claude_session_binding.session_id,
                        result.text,
                        cwd=Path(project.root),
                        material_notice=prepared.visible_notice,
                    )
                except Exception as exc:
                    raise ClaudeStreamError("claude completion could not be saved") from exc
        finally:
            monitor_stop.set()
            monitor.join(timeout=2)
        late_request = self.state.pending_emergency_stop_for_job(job.job_id)
        if interrupted_request:
            raise ProviderTurnStopped(interrupted_request[0])
        if late_request is not None:
            raise ProviderTurnStopped(late_request)
        if job.provider_session_id is None and result.provider_session_id is None:
            raise ExternalRuntimeError(
                f"{self.agent.runtime} did not return a provider session id for a new turn"
            )
        artifacts = prepare_worker_artifacts(
            Path(project.root),
            job.job_id,
            self.config.state_path,
            report_rejections=True,
        )
        actual_model = result.model or job.model
        letter = self.letters.prepare(job, result.text, artifacts.artifacts)
        prepared_result = prepare_external_worker_result(
            replace(result, text=letter.text),
            prepared,
            agent_name=self.agent.display_name,
            runtime=self.agent.runtime,
            model=actual_model,
            effort=job.effort,
            session_label=(f"{project.display_name} · {topic.title} · {self.agent.display_name}"),
            artifact_notice=artifacts.visible_notice + letter.notice,
            trim_visible_text=True,
        )
        PreparedResultPublisher(
            state=self.state,
            state_path=self.config.state_path,
            cleanup_error=lambda code, detail: self._record_event("warning", code, detail),
        ).publish(
            PreparedResultPublication(
                job=job,
                project_root=Path(project.root),
                prepared_materials=prepared,
                visible_response=prepared_result.visible_response,
                telegram_html=prepared_result.telegram_html,
                provider_session_id=result.provider_session_id,
                actual_model=actual_model,
                telegram_contract_version=telegram_contract_checkpoint(self.agent.runtime),
                artifacts=artifacts.artifacts,
                safe_metadata_json=prepared_result.safe_metadata_json,
                letter=letter.draft,
            )
        )
