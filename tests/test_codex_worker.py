from __future__ import annotations

import json
import tempfile
import threading
import unittest
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal, cast
from unittest.mock import patch

from hermes_codex_router import codex_recovery as codex_recovery_module
from hermes_codex_router import external_worker as external_worker_module
from hermes_codex_router.cli import main
from hermes_codex_router.codex_appserver import (
    CodexAppServerClient,
    CodexThread,
    CodexTurnError,
    RateLimits,
    RpcRejectedError,
    StoredTurnOutcome,
    TurnResult,
)
from hermes_codex_router.codex_permissions import CodexPermissionPolicyDriftError
from hermes_codex_router.codex_worker import CodexQueueWorker
from hermes_codex_router.external_runtime import ExternalTurnResult
from hermes_codex_router.hub_config import (
    AgentDefinition,
    HubConfig,
    ProjectBinding,
    TerminalSettings,
)
from hermes_codex_router.models import Project, ProjectRegistry
from hermes_codex_router.root_blockers import persistent_root_blocker
from hermes_codex_router.service import ProjectHubService
from hermes_codex_router.state import HubState
from tests.git_fixtures import init_git_root
from tests.stop_fixtures import pending_stop
from tests.test_codex_appserver import FakeTransport


class WorkerClient:
    transport_mode: str | None = "socket"

    def __init__(self, *, fail_after_start: bool = False) -> None:
        self.fail_after_start = fail_after_start
        self.turns = 0
        self.turn_id_offset = 0

    def start_thread(self, **kwargs: object) -> CodexThread:
        return CodexThread("thread-1", Path(str(kwargs["cwd"])), "gpt-5.6-sol", "openai")

    def resume_thread(self, **kwargs: object) -> CodexThread:
        return self.start_thread(**kwargs)

    def start_turn(self, **_kwargs: object) -> str:
        self.turns += 1
        if self.fail_after_start:
            raise RuntimeError("provider may have accepted the turn")
        return f"turn-{self.turn_id_offset + self.turns}"

    def wait_for_turn(self, _turn_id: str) -> TurnResult:
        return TurnResult("Visible answer", 1000, 100)

    def consume_completed_connection(self, *, thread_id: str, turn_id: str) -> bool:
        return False

    def read_rate_limits(self, *, deadline: float | None = None) -> RateLimits:
        return RateLimits(None, None)

    def close(self) -> None:
        pass


class WorkerSupervisor:
    transport_mode = "socket"

    def __init__(self, client: WorkerClient) -> None:
        self.client_value = client
        self.stopped = False
        self.started = False
        self.transport_mode = type(self).transport_mode
        if isinstance(client, WorkerClient):
            client.transport_mode = self.transport_mode

    def start(self) -> None:
        self.started = True

    def client(self, *, allow_fallback: bool = True, deadline: float | None = None) -> WorkerClient:
        return self.client_value

    def stop(self) -> None:
        self.stopped = True


class CodexQueueWorkerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory()
        base = Path(self.tempdir.name)
        root = base / "project"
        init_git_root(root)
        self.config = HubConfig(
            schema_version=1,
            owner_user_ids=(42,),
            registry_path=base / "projects.json",
            state_path=base / "state.db",
            codex_socket_path=base / "codex.sock",
            manage_codex_server=False,
            terminal=TerminalSettings("tmux-only", None, "Ubuntu"),
            projects=(ProjectBinding("example-project", -1001234567890),),
            agents=(
                AgentDefinition(
                    "codex",
                    "Codex",
                    "example_codex_bot",
                    "codex",
                    None,
                    True,
                    False,
                    "gpt-5.6-sol",
                    "high",
                ),
            ),
            dispatch_mode="queue",
            queue_runtime="external",
        )
        self.registry = ProjectRegistry(
            1, (base,), (Project("example-project", "Example", "Example", root),)
        )
        self.config.registry_path.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "allowed_roots": [str(base)],
                    "projects": [
                        {
                            "project_id": "example-project",
                            "display_name": "Example",
                            "topic_name": "Example",
                            "root": str(root),
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )

    def tearDown(self) -> None:
        self.tempdir.cleanup()

    def enqueue(
        self,
        message_id: int = 1,
        payload: str = "durable task",
        provider_session_id: str | None = None,
    ) -> str:
        state = HubState.open(
            self.config.state_path, codex_permission_profile=self.config.codex_permission_profile
        )
        try:
            topic = state.observe_topic(
                project_id="example-project",
                chat_id=-1001234567890,
                thread_id=77,
                title="Example",
            )
            session = state.activate_agent(topic.topic_id, "codex", "gpt-5.6-sol", "high")
            if provider_session_id is not None:
                session = state.bind_provider_session(session.session_id, provider_session_id, None)
            job, _ = state.enqueue_provider_job(
                idempotency_key=f"telegram:-1001234567890:{message_id}",
                chat_id=-1001234567890,
                message_id=message_id,
                topic_id=topic.topic_id,
                agent_id="codex",
                session_id=session.session_id,
                session_generation=session.generation,
                provider_session_id=provider_session_id,
                model=session.model,
                effort=session.effort,
                payload_text=payload,
                context_watermark=None,
                handoff_id=None,
            )
            return job.job_id
        finally:
            state.close()

    def test_custom_profile_refusal_is_durable_pre_execution_failure_without_replay(self) -> None:
        job_id = self.enqueue(provider_session_id="example-existing-thread")
        transport = FakeTransport(
            [
                {
                    "id": 1,
                    "result": {
                        "thread": {"id": "example-existing-thread"},
                        "cwd": str(self.registry.require_project("example-project").root),
                        "approvalPolicy": "on-request",
                        "sandbox": {"type": "workspaceWrite", "networkAccess": False},
                        "activePermissionProfile": {
                            "id": "example-private-profile",
                            "extends": ":workspace",
                        },
                    },
                },
            ]
        )
        client = CodexAppServerClient(transport, initialized=True, transport_mode="socket")

        class Supervisor(WorkerSupervisor):
            transport_mode = "socket"

        worker = CodexQueueWorker(
            self.config,
            registry=self.registry,
            supervisor=cast(Any, Supervisor(cast(Any, client))),
            worker_id="test-codex-profile",
        )
        try:
            self.assertTrue(worker.run_cycle())
            failed = worker.state.get_provider_job(job_id)
            self.assertEqual((failed.status, failed.error_class), ("failed", "pre_execution"))
            self.assertEqual(
                failed.error_code, "UnsupportedCodexPermissionProfileError", failed.error_detail
            )
            self.assertEqual(failed.provider_session_id, "example-existing-thread")
            outbox = worker.state.get_telegram_outbox_for_job(job_id)
            assert outbox is not None
            self.assertIn("профиль прав, который Hub не поддерживает", outbox.telegram_html)
            self.assertIn("Ничего не выполнялось", outbox.telegram_html)
            self.assertNotIn("example-private-profile", outbox.telegram_html)
            self.assertNotIn("на паузе", outbox.telegram_html)
            self.assertFalse(worker.run_cycle())
            self.assertEqual([message["method"] for message in transport.sent], ["thread/resume"])
            self.assertEqual(worker.state.get_provider_job(job_id).status, "failed")
        finally:
            worker.close()

    def test_changed_profile_refuses_queued_job_before_materials_staging_or_client(self) -> None:
        self.assert_changed_profile_refused("example-project-policy")

    def test_full_refuses_legacy_queued_job_before_provider_work(self) -> None:
        self.assert_changed_profile_refused("full")

    def assert_changed_profile_refused(self, profile: str) -> None:
        job_id = self.enqueue()
        worker = CodexQueueWorker(
            replace(self.config, codex_permission_profile=profile),
            registry=self.registry,
            supervisor=cast(Any, WorkerSupervisor(WorkerClient())),
        )
        self.addCleanup(worker.close)
        with (
            patch.object(external_worker_module, "prepare_worker_materials") as materials,
            patch.object(external_worker_module, "prepare_worker_staging_directory") as staging,
            patch.object(worker, "_client") as client,
        ):
            self.assertTrue(worker.run_cycle())
        materials.assert_not_called()
        staging.assert_not_called()
        client.assert_not_called()
        failed = worker.state.get_provider_job(job_id)
        self.assertEqual(
            (failed.status, failed.error_class, failed.error_code),
            ("failed", "pre_execution", "CodexPermissionProfileError"),
        )
        self.assertFalse(worker.run_cycle())

    def test_permission_drift_keeps_journaled_turn_indeterminate_without_retry(self) -> None:
        job_id = self.enqueue()

        class DriftingClient(WorkerClient):
            def wait_for_turn(self, _turn_id: str) -> TurnResult:
                raise CodexTurnError(CodexPermissionPolicyDriftError(), "Example partial")

        client = DriftingClient()
        worker = CodexQueueWorker(
            self.config,
            registry=self.registry,
            supervisor=cast(Any, WorkerSupervisor(client)),
        )
        self.addCleanup(worker.close)
        self.assertTrue(worker.run_cycle())
        failed = worker.state.get_provider_job(job_id)
        self.assertEqual(failed.status, "indeterminate")
        outbox = worker.state.get_telegram_outbox_for_job(job_id)
        assert outbox is not None
        self.assertIn("сменилась настройка прав", outbox.telegram_html)
        checkpoint = worker.state._connection.execute(
            "SELECT provider_turn_id FROM provider_execution_checkpoints WHERE job_id=?", (job_id,)
        ).fetchone()
        self.assertEqual(checkpoint["provider_turn_id"], "turn-1")
        worker.run_cycle()  # Passive uncertainty reconciliation may count as work.
        self.assertEqual(worker.state.get_provider_job(job_id).status, "indeterminate")
        self.assertEqual(worker.state.get_provider_job(job_id).attempt_count, 1)
        self.assertEqual(client.turns, 1)

    def test_completed_drift_recovery_preserves_warning_without_reinvocation(self) -> None:
        job_id = self.enqueue()

        class DriftingClient(WorkerClient):
            def wait_for_turn(self, _turn_id: str) -> TurnResult:
                raise CodexTurnError(CodexPermissionPolicyDriftError(), "Example partial")

            def read_completed_turn(self, **kwargs: object) -> TurnResult:
                self.last_read = kwargs
                return TurnResult("Recovered final", None, None)

        client = DriftingClient()
        worker = self.worker(client)
        self.assertTrue(worker.run_cycle())
        recovered = worker.state.get_provider_job(job_id)
        self.assertEqual(recovered.status, "result_ready")
        outbox = worker.state.get_telegram_outbox_for_job(job_id)
        assert outbox is not None
        self.assertIn("Recovered final", outbox.telegram_html)
        self.assertIn("сменилась настройка прав", outbox.telegram_html)
        self.assertIn("Проверьте итог и изменения в проекте", outbox.telegram_html)
        self.assertEqual(client.last_read["turn_id"], "turn-1")
        self.assertEqual(client.turns, 1)
        worker.close()
        with closing(HubState.open(self.config.state_path, codex_permission_profile=None)) as state:
            retained = state.get_telegram_outbox_for_job(job_id)
            assert retained is not None
            self.assertEqual(retained.telegram_html, outbox.telegram_html)

    def test_stdio_fallback_starts_a_new_thread_with_bounded_visible_context(self) -> None:
        state = HubState.open(self.config.state_path, codex_permission_profile=None)
        try:
            topic = state.observe_topic(
                project_id="example-project",
                chat_id=-1001234567890,
                thread_id=77,
                title="Example",
            )
            state.record_visible_turn(
                topic.topic_id,
                agent_id="codex",
                provider="codex",
                model="gpt-5.6-sol",
                user_excerpt="Earlier question",
                response_excerpt="Earlier answer",
                provider_session_id="shared-thread",
            )
        finally:
            state.close()
        job_id = self.enqueue(1, "Current question", provider_session_id="shared-thread")
        started: list[str] = []
        prompts: list[str] = []

        class Client(WorkerClient):
            def start_thread(self, **kwargs: object) -> CodexThread:
                started.append("new")
                return super().start_thread(**kwargs)

            def resume_thread(self, **_kwargs: object) -> CodexThread:
                raise AssertionError("fallback must not resume a shared-socket thread")

            def start_turn(self, **kwargs: object) -> str:
                prompts.append(str(kwargs["text"]))
                return super().start_turn(**kwargs)

        class Supervisor(WorkerSupervisor):
            transport_mode = "stdio-fallback"

        worker = CodexQueueWorker(
            self.config,
            registry=self.registry,
            supervisor=cast(Any, Supervisor(Client())),
            worker_id="test-codex-worker",
        )
        try:
            self.assertTrue(worker.run_cycle())
            self.assertEqual(worker.state.get_provider_job(job_id).status, "result_ready")
            self.assertEqual(started, ["new"])
            self.assertIn("Earlier question", prompts[0])
            self.assertIn("Earlier answer", prompts[0])
            self.assertTrue(prompts[0].endswith("CURRENT USER MESSAGE:\nCurrent question"))
        finally:
            worker.close()

    def test_notice_continuation_refuses_stdio_fallback_before_new_thread(self) -> None:
        job_id = self.enqueue(
            1, "Inspect current fictional project", provider_session_id="thread-1"
        )
        state = HubState.open(self.config.state_path, codex_permission_profile=None)
        try:
            with state._immediate_transaction():
                state._connection.execute(
                    "UPDATE provider_jobs SET idempotency_key = ? WHERE job_id = ?",
                    ("continuation:fictional-source", job_id),
                )
        finally:
            state.close()

        class Client(WorkerClient):
            def start_thread(self, **_kwargs: object) -> CodexThread:
                raise AssertionError("continuation must not create a new thread")

            def resume_thread(self, **_kwargs: object) -> CodexThread:
                raise AssertionError("continuation must not use fallback")

        class Supervisor(WorkerSupervisor):
            transport_mode = "stdio-fallback"

        client = Client()
        worker = CodexQueueWorker(
            self.config,
            registry=self.registry,
            supervisor=cast(Any, Supervisor(client)),
            worker_id="fictional-continuation-worker",
        )
        try:
            self.assertTrue(worker.run_cycle())
            self.assertEqual(worker.state.get_provider_job(job_id).status, "failed")
            self.assertEqual(client.turns, 0)
        finally:
            worker.close()

    def test_codex_v2_contract_uses_native_thread_instructions(self) -> None:
        job_id = self.enqueue(1, "Current question", provider_session_id="thread-1")
        state = HubState.open(self.config.state_path, codex_permission_profile=None)
        try:
            job = state.get_provider_job(job_id)
            state.acknowledge_telegram_contract(job.session_id, 1)
        finally:
            state.close()
        resume_calls: list[dict[str, object]] = []
        turn_prompts: list[str] = []

        class Client(WorkerClient):
            def resume_thread(self, **kwargs: object) -> CodexThread:
                resume_calls.append(kwargs)
                return CodexThread("thread-1", Path(str(kwargs["cwd"])), "gpt-5.6-sol", "openai")

            def start_turn(self, **kwargs: object) -> str:
                turn_prompts.append(str(kwargs["text"]))
                return super().start_turn(**kwargs)

        class Supervisor(WorkerSupervisor):
            transport_mode = "socket"

        worker = CodexQueueWorker(
            self.config,
            registry=self.registry,
            supervisor=cast(Any, Supervisor(Client())),
            worker_id="test-codex-worker",
        )
        try:
            self.assertTrue(worker.run_cycle())
            instructions = str(resume_calls[0]["developer_instructions"])
            self.assertIn("TELEGRAM INTERACTION CONTRACT v3", instructions)
            self.assertNotIn("TELEGRAM INTERACTION CONTRACT", turn_prompts[0])
            self.assertNotIn("TELEGRAM TRANSPORT REMINDER", turn_prompts[0])
            self.assertIn("Questions reach Telegram in your final reply", turn_prompts[0])
            self.assertIn("CURRENT USER TURN:\nCurrent question", turn_prompts[0])
            job = worker.state.get_provider_job(job_id)
            self.assertEqual(worker.state.telegram_contract_version(job.session_id), 3)
        finally:
            worker.close()

    def test_running_codex_turn_absorbs_ready_followup_via_turn_steer(self) -> None:
        parent_id = self.enqueue(1, "first")
        entered = threading.Event()
        release = threading.Event()
        cancelled = threading.Event()
        steered: list[str] = []

        class MainClient(WorkerClient):
            def wait_for_turn(self, _turn_id: str) -> TurnResult:
                entered.set()
                self.release = release
                if not release.wait(30):
                    raise AssertionError("follow-up was not steered into the running turn")
                return TurnResult("Combined answer", 1000, 100)

        class ControlClient:
            def steer_turn(self, **kwargs: object) -> str:
                steered.append(str(kwargs["text"]))
                release.set()
                return str(kwargs["turn_id"])

            def close(self) -> None:
                pass

            def stop(self) -> None:
                pass

        class Supervisor:
            transport_mode = "socket"

            def __init__(self) -> None:
                self.main = MainClient()
                self.calls = 0

            def start(self) -> None:
                pass

            def client(
                self, *, allow_fallback: bool = True, deadline: float | None = None
            ) -> object:
                self.calls += 1
                return self.main if self.calls == 1 else ControlClient()

            def stop(self) -> None:
                pass

        supervisor = Supervisor()
        worker = CodexQueueWorker(
            self.config,
            registry=self.registry,
            supervisor=cast(Any, supervisor),
            worker_id="test-codex-worker",
        )
        child_ids: list[str] = []

        def send_followup() -> None:
            if entered.wait(30) and not cancelled.is_set():
                child_ids.append(self.enqueue(2, "follow up now"))

        sender = threading.Thread(target=send_followup)
        try:
            sender.start()
            self.assertTrue(worker.run_cycle())
            sender.join(30)
            self.assertFalse(sender.is_alive(), "follow-up sender did not finish")
            self.assertEqual(len(child_ids), 1)
            child_id = child_ids[0]
            self.assertEqual(steered, ["follow up now"])
            self.assertEqual(worker.state.get_provider_job(parent_id).status, "result_ready")
            self.assertEqual(worker.state.get_provider_job(child_id).status, "completed")
        finally:
            cancelled.set()
            entered.set()
            release.set()
            sender.join(30)
            worker.close()

    def test_stop_after_a_follow_up_lease_never_steers_it_into_the_turn(self) -> None:
        parent_id = self.enqueue(1, "first")
        entered = threading.Event()
        release = threading.Event()
        interrupted = threading.Event()
        steered: list[str] = []

        class MainClient(WorkerClient):
            def wait_for_turn(self, _turn_id: str) -> TurnResult:
                entered.set()
                release.wait(5)
                return TurnResult("Interrupted answer", 1000, 100)

        class ControlClient:
            def steer_turn(self, **kwargs: object) -> str:
                steered.append(str(kwargs["text"]))
                return str(kwargs["turn_id"])

            def read_turn_outcome(self, **_kwargs: object) -> StoredTurnOutcome:
                return StoredTurnOutcome("active")

            def interrupt_turn(self, **_kwargs: object) -> None:
                interrupted.set()
                release.set()

            def close(self) -> None:
                pass

        class Supervisor:
            transport_mode = "socket"

            def __init__(self) -> None:
                self.main = MainClient()
                self.calls = 0

            def start(self) -> None:
                pass

            def client(
                self, *, allow_fallback: bool = True, deadline: float | None = None
            ) -> object:
                self.calls += 1
                return self.main if self.calls == 1 else ControlClient()

            def stop(self) -> None:
                pass

        worker = CodexQueueWorker(
            self.config,
            registry=self.registry,
            supervisor=cast(Any, Supervisor()),
            worker_id="test-codex-worker",
        )
        original_lease = HubState.lease_steer_followup
        state_path = self.config.state_path
        stops: list[str] = []

        def lease_then_stop(state: HubState, *args: Any, **kwargs: Any) -> Any:
            leased = original_lease(state, *args, **kwargs)
            if leased is not None and not stops:
                # The owner's stop lands after the lease, before the start.
                peer = HubState.open(state_path, codex_permission_profile=None)
                try:
                    request_id, _, _ = peer.request_emergency_stop(
                        topic_id=leased.topic_id,
                        chat_id=-1001234567890,
                        message_id=99,
                        target_agent_id="codex",
                    )
                    stops.append(request_id)
                finally:
                    peer.close()
            return leased

        follow_ups: list[str] = []

        def send_follow_up() -> None:
            if entered.wait(2):
                follow_ups.append(self.enqueue(2, "follow up now"))

        sender = threading.Thread(target=send_follow_up)
        try:
            with patch.object(HubState, "lease_steer_followup", lease_then_stop):
                sender.start()
                self.assertTrue(worker.run_cycle())
            sender.join(2)
            self.assertEqual(len(stops), 1)
            self.assertEqual(steered, [])
            self.assertTrue(interrupted.is_set())
            self.assertEqual(worker.state.get_provider_job(parent_id).status, "cancelled")
            self.assertEqual(worker.state.get_provider_job(follow_ups[0]).status, "cancelled")
            topic = worker.state.find_topic(-1001234567890, 77)
            assert topic is not None
            self.assertIsNone(pending_stop(worker.state, topic.topic_id, "codex"))
        finally:
            release.set()
            sender.join(1)
            worker.close()

    def test_follow_up_rejected_during_a_stop_never_runs_later(self) -> None:
        parent_id = self.enqueue(1, "first")
        entered = threading.Event()
        release = threading.Event()
        state_path = self.config.state_path
        turns: list[str] = []

        class MainClient(WorkerClient):
            def start_turn(self, **kwargs: object) -> str:
                turns.append("started")
                return super().start_turn(**kwargs)

            def wait_for_turn(self, _turn_id: str) -> TurnResult:
                entered.set()
                release.wait(5)
                return TurnResult("Interrupted answer", 1000, 100)

        class ControlClient:
            def steer_turn(self, **_kwargs: object) -> str:
                # The owner's stop lands while the steering call is in flight,
                # and the app-server then rejects the call.
                peer = HubState.open(state_path, codex_permission_profile=None)
                try:
                    topic = peer.find_topic(-1001234567890, 77)
                    assert topic is not None
                    peer.request_emergency_stop(
                        topic_id=topic.topic_id,
                        chat_id=-1001234567890,
                        message_id=99,
                        target_agent_id="codex",
                    )
                finally:
                    peer.close()
                raise RpcRejectedError("fictional rejection")

            def interrupt_turn(self, **_kwargs: object) -> None:
                release.set()

            def close(self) -> None:
                pass

        class Supervisor:
            transport_mode = "socket"

            def __init__(self) -> None:
                self.main = MainClient()
                self.calls = 0

            def start(self) -> None:
                pass

            def client(
                self, *, allow_fallback: bool = True, deadline: float | None = None
            ) -> object:
                self.calls += 1
                return self.main if self.calls == 1 else ControlClient()

            def stop(self) -> None:
                pass

        worker = CodexQueueWorker(
            self.config,
            registry=self.registry,
            supervisor=cast(Any, Supervisor()),
            worker_id="test-codex-worker",
        )
        follow_ups: list[str] = []

        def send_follow_up() -> None:
            if entered.wait(2):
                follow_ups.append(self.enqueue(2, "follow up now"))

        sender = threading.Thread(target=send_follow_up)
        try:
            sender.start()
            self.assertTrue(worker.run_cycle())
            sender.join(2)
            self.assertEqual(worker.state.get_provider_job(parent_id).status, "cancelled")
            self.assertEqual(worker.state.get_provider_job(follow_ups[0]).status, "queued")
            # The rejected follow-up existed before the stop; it must not run later.
            worker.run_cycle()
            self.assertEqual(worker.state.get_provider_job(follow_ups[0]).status, "cancelled")
            self.assertEqual(turns, ["started"])
            topic = worker.state.find_topic(-1001234567890, 77)
            assert topic is not None
            self.assertIsNone(pending_stop(worker.state, topic.topic_id, "codex"))
        finally:
            release.set()
            sender.join(1)
            worker.close()

    def test_emergency_stop_acknowledgement_cannot_confirm_terminal_turn(self) -> None:
        self._check_stop_health("active", transport_failure=True)

    def test_confirmed_owner_interrupt_keeps_worker_available_without_claiming_success(self):
        self._check_stop_health("interrupted")

    def test_stop_ack_and_interrupted_stream_without_saved_proof_still_fail(self):
        self._check_stop_health("active")

    def test_stop_ack_does_not_hide_unrelated_transport_failure(self):
        self._check_stop_health("interrupted", transport_failure=True)

    def _check_stop_health(
        self, after: Literal["active", "interrupted"], *, transport_failure: bool = False
    ) -> None:
        job_id = self.enqueue()
        release = threading.Event()
        interrupted = threading.Event()

        class MainClient(WorkerClient):
            def wait_for_turn(self, _turn_id: str) -> TurnResult:
                # Submit only after native acceptance, without racing worker
                # preparation against a one-second sender-thread deadline.
                request_stop()
                release.wait(3)
                if transport_failure:
                    raise RuntimeError("interrupted transport")
                turn = {"id": _turn_id, "status": "interrupted"}
                stream = FakeTransport([{"method": "turn/completed", "params": {"turn": turn}}])
                return CodexAppServerClient(stream, initialized=True).wait_for_turn(_turn_id)

        class ControlClient:
            def read_turn_outcome(self, **_kwargs: object) -> StoredTurnOutcome:
                return StoredTurnOutcome(after if interrupted.is_set() else "active")

            def interrupt_turn(self, **_kwargs: object) -> None:
                interrupted.set()
                release.set()

            def close(self) -> None:
                pass

        class Supervisor:
            transport_mode = "socket"

            def __init__(self) -> None:
                self.main = MainClient()
                self.calls = 0

            def human_approvals_available(self) -> bool:
                return True

            def start(self) -> None:
                pass

            def client(
                self, *, allow_fallback: bool = True, deadline: float | None = None
            ) -> object:
                self.calls += 1
                return self.main if self.calls == 1 else ControlClient()

            def stop(self) -> None:
                pass

        worker = CodexQueueWorker(
            self.config,
            registry=self.registry,
            supervisor=cast(Any, Supervisor()),
            worker_id="test-codex-worker",
        )
        requested = threading.Event()

        def request_stop() -> None:
            state = HubState.open(self.config.state_path, codex_permission_profile=None)
            try:
                topic = state.find_topic(-1001234567890, 77)
                assert topic is not None
                state.request_emergency_stop(
                    topic_id=topic.topic_id,
                    chat_id=-1001234567890,
                    message_id=99,
                    target_agent_id="codex",
                )
                requested.set()
            finally:
                state.close()

        try:
            self.assertTrue(worker.run_cycle())
            self.assertTrue(requested.is_set())
            topic = worker.state.find_topic(-1001234567890, 77)
            assert topic is not None
            self.assertTrue(interrupted.wait(2))
            self.assertEqual(worker.state.get_provider_job(job_id).status, "indeterminate")
            health = worker.state._connection.execute(
                "SELECT error_code,provider_state,success_at FROM runtime_health "
                "WHERE instance_id=?",
                (worker.worker_id,),
            ).fetchone()
            assert health is not None
            if after == "interrupted" and not transport_failure:
                self.assertEqual(tuple(health), (None, "ready", None))
                evidence = worker.state._connection.execute(
                    "SELECT terminal_status FROM provider_turn_terminal_evidence WHERE job_id=?",
                    (job_id,),
                ).fetchone()
                self.assertEqual(evidence[0], "interrupted")
            else:
                self.assertTrue(health["error_code"])
                self.assertEqual(health["provider_state"], "unavailable")
        finally:
            release.set()
            worker.close()

    def test_stdio_stop_transport_eof_retains_unknown_turn_exclusion(self) -> None:
        job_id = self.enqueue()
        entered = threading.Event()
        closed = threading.Event()
        clients: list[WorkerClient] = []

        class Client(WorkerClient):
            def wait_for_turn(self, _turn_id: str) -> TurnResult:
                entered.set()
                closed.wait(3)
                raise EOFError("private stdio app-server closed")

            def close(self) -> None:
                closed.set()
                # Let wait_for_turn observe EOF before the monitor records that
                # close was caused by the durable stop request.
                threading.Event().wait(0.05)

        class Supervisor:
            transport_mode = "stdio-fallback"

            def start(self) -> None:
                pass

            def client(
                self, *, allow_fallback: bool = True, deadline: float | None = None
            ) -> WorkerClient:
                client: WorkerClient = Client() if not clients else WorkerClient()
                client.transport_mode = self.transport_mode
                clients.append(client)
                return client

            def stop(self) -> None:
                pass

        worker = CodexQueueWorker(
            self.config,
            registry=self.registry,
            supervisor=cast(Any, Supervisor()),
            worker_id="test-codex-worker",
        )

        def request_stop() -> None:
            if not entered.wait(1):
                return
            state = HubState.open(self.config.state_path, codex_permission_profile=None)
            try:
                topic = state.find_topic(-1001234567890, 77)
                assert topic is not None
                state.request_emergency_stop(
                    topic_id=topic.topic_id,
                    chat_id=-1001234567890,
                    message_id=100,
                    target_agent_id="codex",
                )
            finally:
                state.close()

        sender = threading.Thread(target=request_stop)
        try:
            sender.start()
            self.assertTrue(worker.run_cycle())
            sender.join(1)
            topic = worker.state.find_topic(-1001234567890, 77)
            assert topic is not None
            self.assertEqual(worker.state.get_provider_job(job_id).status, "indeterminate")
            self.assertTrue(worker.run_cycle())  # bounded read-only observation, no new turn
            self.assertIsNotNone(
                persistent_root_blocker(worker.state._connection, topic_id=topic.topic_id)
            )
            self.assertEqual(sum(client.turns for client in clients), 1)
        finally:
            closed.set()
            sender.join(1)
            worker.close()

    def test_an_unfinished_older_stop_never_stops_later_codex_work(self) -> None:
        old_id = self.enqueue(message_id=102)
        state = HubState.open(self.config.state_path, codex_permission_profile=None)
        try:
            leased = state.lease_provider_job("codex", "crashed-worker")
            assert leased is not None and leased.lease_token is not None
            self.assertEqual(leased.job_id, old_id)
            state.mark_provider_job_executing(leased.job_id, leased.lease_token)
            _, _, pending = state.request_emergency_stop(
                topic_id=leased.topic_id,
                chat_id=-1001234567890,
                message_id=103,
                target_agent_id="codex",
            )
            self.assertTrue(pending)
            # The worker died after cancelling, before completing the stop.
            state.cancel_active_provider_job(leased.job_id, leased.lease_token)
        finally:
            state.close()
        later_id = self.enqueue(message_id=104, payload="after the crash")
        worker = self.worker(WorkerClient())
        try:
            self.assertTrue(worker.run_cycle())
            self.assertEqual(worker.state.get_provider_job(later_id).status, "result_ready")
        finally:
            worker.close()

    def worker(self, client: WorkerClient) -> CodexQueueWorker:
        return CodexQueueWorker(
            self.config,
            registry=self.registry,
            supervisor=cast(Any, WorkerSupervisor(client)),
            worker_id="test-codex-worker",
        )

    def test_a_stop_that_wins_the_recovery_commit_is_not_a_provider_failure(self) -> None:
        # The turn completed, a later step failed, and recovery found the
        # result; a stop recorded meanwhile wins the recovery commit (R-021).
        job_id = self.enqueue()
        worker = self.worker(WorkerClient())
        spool = codex_recovery_module.spool_staged_artifacts

        def stop_then_spool(*args: Any, **kwargs: Any) -> Any:
            job = worker.state.get_provider_job(job_id)
            _, _, pending = worker.state.request_emergency_stop(
                topic_id=job.topic_id,
                chat_id=-1001234567890,
                message_id=990,
                target_agent_id="codex",
            )
            self.assertTrue(pending)
            return spool(*args, **kwargs)

        try:
            with (
                patch.object(
                    external_worker_module,
                    "prepare_worker_artifacts",
                    side_effect=OSError("fictional artifact failure"),
                ),
                patch.object(codex_recovery_module, "spool_staged_artifacts", stop_then_spool),
            ):
                self.assertTrue(worker.run_cycle())
            job = worker.state.get_provider_job(job_id)
            self.assertEqual((job.status, job.error_code), ("cancelled", "emergency_stop"))
            self.assertIsNone(pending_stop(worker.state, job.topic_id, "codex"))
            codes = [
                str(row[0])
                for row in worker.state._connection.execute(
                    "SELECT code FROM runtime_events WHERE component = 'codex'"
                )
            ]
            self.assertIn("provider_turn_stopped", codes)
            self.assertNotIn("queued_provider_error", codes)
            self.assertEqual(worker._provider_state, "ready")
        finally:
            worker.close()

    def test_worker_has_no_telegram_capability_and_uses_its_own_state_connection(self) -> None:
        controller_state = HubState.open(self.config.state_path, codex_permission_profile=None)
        worker = self.worker(WorkerClient())
        try:
            self.assertFalse(hasattr(worker, "telegram"))
            self.assertIsNot(worker.state, controller_state)
        finally:
            worker.close()
            controller_state.close()

    def test_numbered_workers_have_distinct_identity_and_connections(self) -> None:
        config = replace(self.config, codex_worker_count=3)
        workers = [
            CodexQueueWorker(
                config,
                registry=self.registry,
                supervisor=cast(Any, WorkerSupervisor(WorkerClient())),
                worker_slot=slot,
            )
            for slot in (1, 2, 3)
        ]
        try:
            self.assertEqual(
                [worker.worker_id for worker in workers],
                ["codex-worker", "codex-worker-2", "codex-worker-3"],
            )
            self.assertEqual(len({id(worker.state) for worker in workers}), 3)
            self.assertEqual(len({id(worker.supervisor) for worker in workers}), 3)
        finally:
            for worker in workers:
                worker.close()

    def test_cli_starts_only_configured_codex_slot(self) -> None:
        config = replace(self.config, codex_worker_count=3)
        started_slots: list[int] = []

        class FakeWorker:
            def __init__(
                self, _config: HubConfig, _agent_id: str, *, worker_slot: int = 1, **_: object
            ) -> None:
                started_slots.append(worker_slot)

            def run_forever(self, *, poll_seconds: float) -> None:
                self.poll_seconds = poll_seconds

            def close(self) -> None:
                pass

            def shutdown_receipt(self) -> dict[str, object]:
                return {"event": "worker_shutdown_complete"}

        with (
            patch("hermes_codex_router.cli.load_external_worker_config", return_value=config),
            patch("hermes_codex_router.cli.ExternalQueueWorker", FakeWorker),
        ):
            self.assertEqual(main(["worker", "example.json", "--slot", "2"]), 0)
            self.assertEqual(main(["worker", "example.json", "--slot", "4"]), 2)
        self.assertEqual(started_slots, [2])

    def test_worker_starts_supervisor_and_is_stoppable(self) -> None:
        supervisor = WorkerSupervisor(WorkerClient())
        worker = CodexQueueWorker(
            self.config,
            registry=self.registry,
            supervisor=cast(Any, supervisor),
            worker_id="test-codex-worker",
        )
        try:
            worker.stop()
            worker.run_forever(poll_seconds=0.01)
            self.assertTrue(supervisor.started)
        finally:
            worker.close()

    def test_worker_restart_recovers_pre_execution_lease_and_commits_result_without_delivery(
        self,
    ) -> None:
        job_id = self.enqueue()
        first = self.worker(WorkerClient())
        try:
            leased = first.state.lease_provider_job("codex", "lost-worker", lease_seconds=1)
            assert leased is not None
            first.state.heartbeat_provider_job(
                job_id,
                leased.lease_token or "",
                lease_seconds=1,
                now=datetime.now(timezone.utc) - timedelta(seconds=10),
            )
        finally:
            first.close()

        client = WorkerClient()
        resumed = self.worker(client)
        try:
            self.assertTrue(resumed.run_cycle())
            self.assertEqual(client.turns, 1)
            self.assertEqual(resumed.state.get_provider_job(job_id).status, "result_ready")
            self.assertEqual(resumed.state.get_telegram_outbox_for_job(job_id).status, "pending")
        finally:
            resumed.close()

    def test_provider_failure_after_execution_begins_is_indeterminate_and_never_retried(
        self,
    ) -> None:
        job_id = self.enqueue()
        worker = self.worker(WorkerClient(fail_after_start=True))
        try:
            self.assertTrue(worker.run_cycle())
            failed = worker.state.get_provider_job(job_id)
            self.assertEqual(failed.status, "indeterminate")
            self.assertEqual(failed.error_detail, "provider may have accepted the turn")
            self.assertFalse(worker.run_cycle())
        finally:
            worker.close()

    def test_controller_external_mode_leaves_delivery_to_sender(self) -> None:
        job_id = self.enqueue()
        worker = self.worker(WorkerClient())
        try:
            self.assertTrue(worker.run_cycle())
        finally:
            worker.close()

        controller = cast(Any, ProjectHubService.__new__(ProjectHubService))
        controller.config = self.config
        controller.external_services = {}
        self.assertFalse(controller.run_embedded_queue_cycle())
        controller.config = replace(self.config, outbox_runtime="external")
        self.assertFalse(controller.run_controller_outbox_cycle())
        state = HubState.open(self.config.state_path, codex_permission_profile=None)
        try:
            self.assertEqual(state.get_provider_job(job_id).status, "result_ready")
            self.assertEqual(state.get_telegram_outbox_for_job(job_id).status, "pending")
        finally:
            state.close()

    def test_external_codex_mode_keeps_embedded_non_codex_compatibility(self) -> None:
        opencode = AgentDefinition(
            "opencode",
            "OpenCode",
            "example_open_bot",
            "opencode",
            None,
            False,
            False,
            "provider-selected",
            "high",
            executable="opencode",
        )
        config = replace(self.config, agents=self.config.agents + (opencode,))
        state = HubState.open(config.state_path, codex_permission_profile=None)
        try:
            topic = state.observe_topic(
                project_id="example-project",
                chat_id=-1001234567890,
                thread_id=77,
                title="Example",
            )
            session = state.activate_agent(topic.topic_id, "opencode", "provider-selected", "high")
            state.enqueue_provider_job(
                idempotency_key="telegram:-1001234567890:open",
                chat_id=-1001234567890,
                message_id=2,
                topic_id=topic.topic_id,
                agent_id="opencode",
                session_id=session.session_id,
                session_generation=session.generation,
                provider_session_id=None,
                model=session.model,
                effort=session.effort,
                payload_text="external compatibility task",
                context_watermark=None,
                handoff_id=None,
            )
        finally:
            state.close()

        class Telegram:
            def send_html(self, *_args: object, **_kwargs: object) -> int:
                return 1

        class Adapter:
            def __init__(self) -> None:
                self.turns = 0

            def run_turn(self, **_kwargs: object) -> ExternalTurnResult:
                self.turns += 1
                return ExternalTurnResult("opencode", "Open answer", "open-1", "open-model")

        class External:
            def __init__(self) -> None:
                self.adapter = Adapter()
                self.telegram = Telegram()

        class ForbiddenSupervisor:
            def client(
                self, *, allow_fallback: bool = True, deadline: float | None = None
            ) -> object:
                raise AssertionError("controller called Codex RPC")

        external = External()
        controller = cast(Any, ProjectHubService.__new__(ProjectHubService))
        controller.config = config
        controller.registry = self.registry
        controller.telegram = Telegram()
        controller.external_services = {"opencode": external}
        controller.supervisor = ForbiddenSupervisor()
        controller._codex_client = None
        self.assertTrue(controller.run_embedded_queue_cycle())
        self.assertEqual(external.adapter.turns, 1)

    def test_external_controller_does_not_start_or_own_codex_supervisor(self) -> None:
        class Telegram:
            def updates(self, **_kwargs: object) -> list[object]:
                raise KeyboardInterrupt

        class ForbiddenSupervisor:
            def start(self) -> None:
                raise AssertionError("controller started Codex supervisor")

            def client(
                self, *, allow_fallback: bool = True, deadline: float | None = None
            ) -> object:
                raise AssertionError("controller called Codex RPC")

        controller = cast(Any, ProjectHubService.__new__(ProjectHubService))
        controller.config = self.config
        controller.state = HubState.open(self.config.state_path, codex_permission_profile=None)
        controller.agent = self.config.require_agent("codex")
        controller.telegram = Telegram()
        controller.supervisor = ForbiddenSupervisor()
        controller._codex_client = None
        controller.external_services = {}
        controller._start_controller_outbox_delivery = lambda: None  # type: ignore[method-assign]
        try:
            with self.assertRaises(KeyboardInterrupt):
                controller.run_forever()
        finally:
            controller.state.close()

    def test_external_controller_enqueues_codex_without_provider_rpc(self) -> None:
        class Telegram:
            def send_html(self, *_args: object, **_kwargs: object) -> int:
                return 1

        class ForbiddenSupervisor:
            def client(
                self, *, allow_fallback: bool = True, deadline: float | None = None
            ) -> object:
                raise AssertionError("controller called Codex RPC")

        controller = cast(Any, ProjectHubService.__new__(ProjectHubService))
        controller.config = self.config
        controller.registry = self.registry
        controller.state = HubState.open(self.config.state_path, codex_permission_profile=None)
        controller.agent = self.config.require_agent("codex")
        controller.telegram = Telegram()
        controller.supervisor = ForbiddenSupervisor()
        controller._codex_client = None
        controller.usernames = {"codex": "example_codex_bot"}
        controller.external_services = {}
        try:
            update = {
                "update_id": 1,
                "message": {
                    "message_id": 1,
                    "message_thread_id": 77,
                    "is_topic_message": True,
                    "from": {"id": 42, "is_bot": False},
                    "chat": {"id": -1001234567890, "type": "supergroup", "title": "Example"},
                    "text": "enqueue only",
                },
            }
            self.assertTrue(controller.handle_update(update))
            topic = controller.state.find_topic(-1001234567890, 77)
            assert topic is not None
            jobs = controller.state.provider_jobs_for_topic(topic.topic_id)
            self.assertEqual(len(jobs), 1)
            self.assertEqual(jobs[0].status, "queued")
        finally:
            controller.state.close()

    def test_inline_rollback_cannot_overtake_existing_queued_work(self) -> None:
        self.enqueue()

        class Telegram:
            def __init__(self) -> None:
                self.sent: list[str] = []

            def send_html(self, _chat: int, _thread: int, text: str, **_kwargs: object) -> int:
                self.sent.append(text)
                return len(self.sent)

        controller = cast(Any, ProjectHubService.__new__(ProjectHubService))
        controller.config = replace(self.config, dispatch_mode="inline", queue_runtime="embedded")
        controller.registry = self.registry
        controller.state = HubState.open(self.config.state_path, codex_permission_profile=None)
        controller.agent = self.config.require_agent("codex")
        controller.telegram = Telegram()
        controller._codex_client = None
        controller.usernames = {"codex": "example_codex_bot"}
        controller.external_services = {}
        try:
            self.assertTrue(
                controller.handle_update(
                    {
                        "update_id": 2,
                        "message": {
                            "message_id": 2,
                            "message_thread_id": 77,
                            "is_topic_message": True,
                            "from": {"id": 42, "is_bot": False},
                            "chat": {
                                "id": -1001234567890,
                                "type": "supergroup",
                                "title": "Example",
                            },
                            "text": "must not overtake",
                        },
                    }
                )
            )
            self.assertTrue(
                any("queued work still exists" in item for item in controller.telegram.sent)
            )
        finally:
            controller.state.close()
