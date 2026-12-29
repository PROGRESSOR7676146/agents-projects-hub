from __future__ import annotations

import multiprocessing
import os
import sqlite3
import tempfile
import unittest
import zipfile
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

import test_codex_worker as fixtures
import test_embedded_queue_service as embedded_fixtures
from schema_fixtures import remove_adoption_schema
from test_codex_appserver import FakeTransport

from hermes_codex_router.codex_appserver import CodexAppServerClient, CodexTurnError, TurnResult
from hermes_codex_router.codex_permissions import CodexPermissionPolicyDriftError
from hermes_codex_router.codex_worker import CodexQueueWorker
from hermes_codex_router.state import HubState, StateError


def crash_worker(config: Any, registry: Any, phase: str) -> None:
    class Client(fixtures.WorkerClient):
        def start_turn(self, **kwargs: Any) -> str:
            if phase == "unacknowledged":
                os._exit(17)
            return super().start_turn(**kwargs)

        def wait_for_turn(self, turn_id: str) -> TurnResult:
            if phase != "accepted":
                cast(Any, self).on_visible_item("visible-1", "Saved progress", "commentary")
            if phase == "completed":
                cast(Any, self).on_completed(TurnResult("Saved final", None, None))
            os._exit(17)

    worker = CodexQueueWorker(
        config,
        registry=registry,
        supervisor=cast(Any, fixtures.WorkerSupervisor(Client())),
        worker_id="crash-worker",
    )
    worker.run_cycle()


class ExecutionJournalTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fixture = fixtures.CodexQueueWorkerTests()
        self.fixture.setUp()

    def tearDown(self) -> None:
        self.fixture.tearDown()

    def test_execution_journal_migration_is_additive_and_preserves_queued_work(self) -> None:
        from hermes_codex_router.migrations import LATEST_SCHEMA_VERSION, migrate_database

        job_id = self.fixture.enqueue()
        path = self.fixture.config.state_path
        with closing(sqlite3.connect(path)) as con, con:
            remove_adoption_schema(con)
            con.execute("DROP TABLE IF EXISTS provider_visible_items")
            con.execute("DROP TABLE IF EXISTS provider_execution_checkpoints")
            con.execute("PRAGMA user_version = 21")
        migrated = migrate_database(path)
        self.assertEqual(
            (migrated.previous_version, migrated.current_version),
            (21, LATEST_SCHEMA_VERSION),
        )
        assert migrated.backup_path is not None
        with closing(sqlite3.connect(migrated.backup_path)) as con, con:
            self.assertEqual(con.execute("PRAGMA user_version").fetchone()[0], 21)
        state = HubState.open(path, codex_permission_profile=None)
        try:
            self.assertEqual(state.get_provider_job(job_id).status, "queued")
        finally:
            state.close()

    def test_abrupt_exit_recovers_completed_or_partial_without_reinvocation(self) -> None:
        for phase in ("unacknowledged", "accepted", "partial", "completed"):
            with self.subTest(phase=phase):
                fixture = fixtures.CodexQueueWorkerTests()
                fixture.setUp()
                try:
                    job_id = fixture.enqueue()
                    process = multiprocessing.get_context("fork").Process(
                        target=crash_worker, args=(fixture.config, fixture.registry, phase)
                    )
                    process.start()
                    process.join(8)
                    if process.is_alive():
                        process.kill()
                        process.join(3)
                    self.assertEqual(process.exitcode, 17)
                    state = HubState.open(fixture.config.state_path, codex_permission_profile=None)
                    job = state.get_provider_job(job_id)
                    self.assertIsNotNone(state.get_session(job.session_id).provider_session_id)
                    assert job.lease_token is not None
                    state.heartbeat_provider_job(
                        job_id,
                        job.lease_token,
                        lease_seconds=1,
                        now=datetime.now(timezone.utc) - timedelta(seconds=10),
                    )
                    state.close()

                    class Reader(fixtures.WorkerClient):
                        reads = 0

                        def read_completed_turn(self, **kwargs: Any) -> None:
                            self.reads += 1
                            return None

                    client = Reader()
                    worker = fixture.worker(client)
                    try:
                        worker.run_cycle()
                        result = worker.state.get_provider_job(job_id)
                        self.assertEqual(
                            result.status,
                            "result_ready" if phase == "completed" else "indeterminate",
                        )
                        outbox = worker.state.get_telegram_outbox_for_job(job_id)
                        if phase in {"partial", "completed"}:
                            self.assertIn(
                                "Saved final" if phase == "completed" else "Saved progress",
                                outbox.telegram_html,
                            )
                        self.assertEqual(client.turns, 0)
                        self.assertEqual(client.reads, 1 if phase in {"accepted", "partial"} else 0)
                        self.assertEqual(worker.run_cycle(), phase in {"accepted", "partial"})
                        self.assertFalse(worker.run_cycle())
                    finally:
                        worker.close()
                finally:
                    fixture.tearDown()

    def test_thread_read_checks_exact_identity_and_excludes_tool_output(self) -> None:
        thread = {
            "id": "thread-1",
            "cwd": str(self.fixture.registry.projects[0].root),
            "turns": [
                {
                    "id": "turn-1",
                    "status": "completed",
                    "items": [
                        {"id": "tool", "type": "commandExecution", "text": "private tool output"},
                        {"id": "visible", "type": "agentMessage", "text": "Recovered final"},
                    ],
                }
            ],
        }
        for sid, turn, expected in (
            ("thread-1", "turn-1", True),
            ("thread-1", "other-turn", False),
        ):
            transport = FakeTransport(
                [
                    {"id": 1, "result": {"thread": {"id": thread["id"], "cwd": thread["cwd"]}}},
                    {"id": 2, "result": {"thread": thread}},
                ]
            )
            client = CodexAppServerClient(transport, initialized=True)
            result = client.read_completed_turn(
                thread_id=sid, turn_id=turn, cwd=self.fixture.registry.projects[0].root
            )
            self.assertEqual(
                result.text if result else None, "Recovered final" if expected else None
            )
            self.assertEqual([x["method"] for x in transport.sent], ["thread/read"] * 2)

    def test_exact_turn_read_distinguishes_terminal_active_and_unknown_without_model(self) -> None:
        root = self.fixture.registry.projects[0].root
        for stored, expected in (
            ("failed", "failed"),
            ("interrupted", "interrupted"),
            ("inProgress", "active"),
            ("completed", "completed"),
            ("futureStatus", "error"),
        ):
            with self.subTest(status=stored):
                transport = FakeTransport(
                    [
                        {
                            "id": 1,
                            "result": {"thread": {"id": "thread-1", "cwd": str(root)}},
                        },
                        {
                            "id": 2,
                            "result": {
                                "thread": {
                                    "id": "thread-1",
                                    "cwd": str(root),
                                    "turns": [{"id": "turn-1", "status": stored, "items": []}],
                                }
                            },
                        },
                    ]
                )
                client = CodexAppServerClient(transport, initialized=True)
                if expected == "error":
                    with self.assertRaisesRegex(Exception, "status is unrecognized"):
                        client.read_turn_outcome(thread_id="thread-1", turn_id="turn-1", cwd=root)
                else:
                    outcome = client.read_turn_outcome(
                        thread_id="thread-1", turn_id="turn-1", cwd=root
                    )
                    self.assertEqual(outcome.status, expected)
                self.assertEqual([call["method"] for call in transport.sent], ["thread/read"] * 2)

    def test_embedded_restart_recovers_checkpoint_before_dispatching_new_work(self) -> None:
        class Client(embedded_fixtures.QueueClient):
            def wait_for_turn(self, turn_id: str) -> TurnResult:
                cast(Any, self).on_completed(TurnResult("Embedded recovered final", None, None))
                os._exit(17)

        fixture = embedded_fixtures.EmbeddedQueueServiceTests()
        fixture.setUp()
        client = Client()
        service, telegram = fixture.service(client)
        try:
            service.handle_update(embedded_fixtures.update(1, "Fictional task"))
            process = multiprocessing.get_context("fork").Process(
                target=service.run_embedded_queue_cycle
            )
            process.start()
            process.join(8)
            if process.is_alive():
                process.kill()
                process.join(3)
            self.assertEqual(process.exitcode, 17)
            topic = service.state.find_topic(-1001234567890, 77)
            assert topic is not None
            job = service.state.provider_jobs_for_topic(topic.topic_id)[0]
            assert job.lease_token
            service.state.heartbeat_provider_job(
                job.job_id,
                job.lease_token,
                lease_seconds=1,
                now=datetime.now(timezone.utc) - timedelta(seconds=10),
            )
            self.assertTrue(service.run_embedded_queue_cycle())
            self.assertEqual(service.state.get_provider_job(job.job_id).status, "result_ready")
            self.assertTrue(service.run_embedded_queue_cycle())
            self.assertEqual(service.state.get_provider_job(job.job_id).status, "completed")
            self.assertTrue(any("Embedded recovered final" in text for text in telegram.sent))
            self.assertEqual(client.turn_threads, [])
        finally:
            service.close()
            fixture.tearDown()

    def test_provider_read_recovers_after_acceptance_without_reinvocation(self) -> None:
        from hermes_codex_router.execution_journal import ExecutionJournal

        job_id = self.fixture.enqueue()
        state = HubState.open(self.fixture.config.state_path, codex_permission_profile=None)
        lease = state.lease_provider_job("codex", "old-worker")
        assert lease and lease.lease_token
        state.mark_provider_job_executing(job_id, lease.lease_token)
        journal = ExecutionJournal(state)
        journal.record_thread(
            job_id, lease.lease_token, "thread-1", self.fixture.registry.projects[0].root
        )
        journal.record_turn(job_id, lease.lease_token, "turn-1")
        state.heartbeat_provider_job(
            job_id,
            lease.lease_token,
            lease_seconds=1,
            now=datetime.now(timezone.utc) - timedelta(seconds=10),
        )
        state.close()

        class Reader(fixtures.WorkerClient):
            reads = 0

            def read_completed_turn(self, **kwargs: Any) -> TurnResult:
                self.reads += 1
                return TurnResult("Recovered by exact ID", None, None)

        client = Reader()
        worker = self.fixture.worker(client)
        try:
            self.assertTrue(worker.run_cycle())
            self.assertEqual(client.reads, 1)
            self.assertEqual(client.turns, 0)
            self.assertEqual(worker.state.get_provider_job(job_id).status, "result_ready")
        finally:
            worker.close()

    def test_embedded_completed_drift_recovery_keeps_warning(self) -> None:
        class Client(embedded_fixtures.QueueClient):
            def wait_for_turn(self, turn_id: str) -> TurnResult:
                raise CodexTurnError(CodexPermissionPolicyDriftError(), "Example partial")

            def read_completed_turn(self, **_kwargs: Any) -> TurnResult:
                return TurnResult("Recovered embedded result", None, None)

        fixture = embedded_fixtures.EmbeddedQueueServiceTests()
        fixture.setUp()
        self.addCleanup(fixture.tearDown)
        client = Client()
        service, telegram = fixture.service(client)
        self.addCleanup(service.close)
        with patch.object(service, "_start_embedded_queue_consumer"):
            self.assertTrue(service.handle_update(embedded_fixtures.update(1, "Fictional task")))
        self.assertTrue(service.run_embedded_queue_cycle())
        topic = service.state.find_topic(-1001234567890, 77)
        assert topic is not None
        job = service.state.provider_jobs_for_topic(topic.topic_id)[0]
        self.assertEqual(job.status, "completed")
        self.assertTrue(any("сменилась настройка прав" in text for text in telegram.sent))
        self.assertTrue(any("Recovered embedded result" in text for text in telegram.sent))
        self.assertEqual(len(client.turn_threads), 1)

    def test_owner_direct_job_recovery_uses_exact_configured_project(self) -> None:
        from hermes_codex_router.execution_journal import ExecutionJournal

        self.fixture.config = replace(
            self.fixture.config, direct_message_project_id="example-project"
        )
        job_id = self.fixture.enqueue()
        state = HubState.open(self.fixture.config.state_path, codex_permission_profile=None)
        job = state.get_provider_job(job_id)
        state._connection.execute("UPDATE topics SET chat_id=42 WHERE topic_id=?", (job.topic_id,))
        state._connection.execute("UPDATE provider_jobs SET chat_id=42 WHERE job_id=?", (job_id,))
        state._connection.commit()
        lease = state.lease_provider_job("codex", "old-direct-worker")
        assert lease and lease.lease_token
        state.mark_provider_job_executing(job_id, lease.lease_token)
        journal = ExecutionJournal(state)
        journal.record_thread(
            job_id, lease.lease_token, "thread-direct", self.fixture.registry.projects[0].root
        )
        journal.record_turn(job_id, lease.lease_token, "turn-direct")
        state.heartbeat_provider_job(
            job_id,
            lease.lease_token,
            lease_seconds=1,
            now=datetime.now(timezone.utc) - timedelta(seconds=10),
        )
        state.close()

        class Reader(fixtures.WorkerClient):
            def read_completed_turn(self, **kwargs: Any) -> TurnResult:
                return TurnResult("Recovered direct result", None, None)

        client = Reader()
        worker = self.fixture.worker(client)
        try:
            self.assertTrue(worker.run_cycle())
            self.assertEqual(client.turns, 0)
            self.assertEqual(worker.state.get_provider_job(job_id).status, "result_ready")
        finally:
            worker.close()

    def test_completed_lane_checkpoint_recovers_without_provider_access(self) -> None:
        from hermes_codex_router.codex_recovery import recover_codex_job
        from hermes_codex_router.execution_journal import ExecutionJournal
        from hermes_codex_router.worktrees import create_worktree

        state = HubState.open(self.fixture.config.state_path, codex_permission_profile=None)
        project = self.fixture.registry.projects[0]
        lane_root, branch = create_worktree(project, "recovery")
        try:
            topic = state.observe_topic(
                project_id=project.project_id,
                chat_id=-1001234567890,
                thread_id=78,
                title="Fictional lane",
                execution_root=project.root,
            )
            state.register_lane(
                lane_id="recovery",
                project_id=project.project_id,
                worktree_path=lane_root,
                branch_name=branch,
            )
            state.bind_lane("recovery", topic.topic_id)
            session = state.activate_agent(topic.topic_id, "codex", "gpt-5.6-sol", "high")
            job, _ = state.enqueue_provider_job(
                idempotency_key="lane:recovery",
                chat_id=-1001234567890,
                message_id=78,
                topic_id=topic.topic_id,
                agent_id="codex",
                session_id=session.session_id,
                session_generation=session.generation,
                model=session.model,
                effort=session.effort,
                payload_text="fictional recovery task",
            )
            lease = state.lease_provider_job("codex", "lost-worker")
            assert lease is not None and lease.lease_token is not None
            state.mark_provider_job_executing(job.job_id, lease.lease_token)
            journal = ExecutionJournal(state)
            journal.record_thread(job.job_id, lease.lease_token, "lane-thread", lane_root)
            journal.record_turn(job.job_id, lease.lease_token, "lane-turn")
            journal.record_completion(job.job_id, lease.lease_token, "Recovered lane result")
            state.heartbeat_provider_job(
                job.job_id,
                lease.lease_token,
                lease_seconds=1,
                now=datetime.now(timezone.utc) - timedelta(seconds=10),
            )

            self.assertTrue(
                recover_codex_job(
                    state,
                    self.fixture.config,
                    self.fixture.registry,
                    "codex",
                    "recovery-worker",
                    lambda: self.fail("completed checkpoint must not access a provider"),
                )
            )
            self.assertEqual(state.get_provider_job(job.job_id).status, "result_ready")
        finally:
            state.close()

    def test_recovered_result_of_a_stopped_turn_is_cancelled_not_published(self) -> None:
        from hermes_codex_router.codex_recovery import recover_codex_job
        from hermes_codex_router.execution_journal import ExecutionJournal

        job_id = self.fixture.enqueue()
        state = HubState.open(self.fixture.config.state_path, codex_permission_profile=None)
        try:
            lease = state.lease_provider_job("codex", "lost-worker")
            assert lease is not None and lease.lease_token is not None
            state.mark_provider_job_executing(job_id, lease.lease_token)
            journal = ExecutionJournal(state)
            root = self.fixture.registry.projects[0].root.resolve()
            journal.record_thread(job_id, lease.lease_token, "stopped-thread", root)
            journal.record_turn(job_id, lease.lease_token, "stopped-turn")
            journal.record_completion(job_id, lease.lease_token, "Result nobody should see")
            # The owner stopped the turn; the worker died before it could act.
            _, _, pending = state.request_emergency_stop(
                topic_id=lease.topic_id,
                chat_id=-1001234567890,
                message_id=79,
                target_agent_id="codex",
            )
            self.assertTrue(pending)
            state.heartbeat_provider_job(
                job_id,
                lease.lease_token,
                lease_seconds=1,
                now=datetime.now(timezone.utc) - timedelta(seconds=10),
            )

            self.assertTrue(
                recover_codex_job(
                    state,
                    self.fixture.config,
                    self.fixture.registry,
                    "codex",
                    "recovery-worker",
                    lambda: self.fail("completed checkpoint must not access a provider"),
                )
            )

            job = state.get_provider_job(job_id)
            self.assertEqual((job.status, job.error_code), ("cancelled", "emergency_stop"))
            with self.assertRaisesRegex(StateError, "has no result"):
                state.get_provider_result(job_id)
            pending_stops = state._connection.execute(
                "SELECT COUNT(*) FROM provider_stop_requests WHERE status = 'pending'"
            ).fetchone()[0]
            self.assertEqual(pending_stops, 0)
        finally:
            state.close()

    def test_wrong_thread_root_and_unfinished_turn_never_become_success(self) -> None:
        from hermes_codex_router.codex_appserver import RpcError

        root = self.fixture.registry.projects[0].root
        for thread_id, cwd, status in (
            ("other-thread", str(root), "completed"),
            ("thread-1", str(root.parent), "completed"),
            ("thread-1", str(root), "inProgress"),
        ):
            transport = FakeTransport(
                [
                    {
                        "id": 1,
                        "result": {"thread": {"id": thread_id, "cwd": cwd}},
                    },
                    {
                        "id": 2,
                        "result": {
                            "thread": {
                                "id": thread_id,
                                "cwd": cwd,
                                "turns": [{"id": "turn-1", "status": status, "items": []}],
                            }
                        },
                    },
                ]
            )
            client = CodexAppServerClient(transport, initialized=True)
            if status == "inProgress":
                self.assertIsNone(
                    client.read_completed_turn(thread_id="thread-1", turn_id="turn-1", cwd=root)
                )
            else:
                with self.assertRaises(RpcError):
                    client.read_completed_turn(thread_id="thread-1", turn_id="turn-1", cwd=root)

    def test_migration_ddl_failure_restores_schema_21_in_place(self) -> None:
        from hermes_codex_router.migrations import migrate_database

        path = self.fixture.config.state_path
        self.fixture.enqueue()
        with closing(sqlite3.connect(path)) as con, con:
            remove_adoption_schema(con)
            con.execute("DROP TABLE provider_visible_items")
            con.execute("DROP TABLE provider_execution_checkpoints")
            con.execute("PRAGMA user_version = 21")
        with patch(
            "hermes_codex_router.migrations.MIGRATION_22",
            "CREATE TABLE checkpoint_probe (id INTEGER); INVALID DDL;",
        ):
            with self.assertRaises(sqlite3.DatabaseError):
                migrate_database(path)
        with closing(sqlite3.connect(path)) as con, con:
            self.assertEqual(con.execute("PRAGMA user_version").fetchone()[0], 21)
            self.assertEqual(
                con.execute(
                    "SELECT name FROM sqlite_master WHERE name='checkpoint_probe'"
                ).fetchall(),
                [],
            )

    def test_rollout_rejects_old_rollback_and_rehearses_current_schema_artifacts(self) -> None:
        from hermes_codex_router import migrations as migrations_module
        from hermes_codex_router.deployment_manifest import DeploymentManifestError
        from hermes_codex_router.migrations import LATEST_SCHEMA_VERSION
        from hermes_codex_router.release_dry_run import run_release_dry_run
        from tests.test_deployment_manifest import _wheel

        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            artifacts = []
            package = Path(migrations_module.__file__).resolve().parent
            for version, sha, declaration in (
                ("0.7.0", "a" * 40, True),
                ("0.6.0", "b" * 40, False),
            ):
                wheel = _wheel(
                    base / f"agents_projects_hub-{version}-py3-none-any.whl",
                    version=version,
                    git_sha=sha,
                    schema_max=LATEST_SCHEMA_VERSION,
                    explicit_artifact_loss_declaration=declaration,
                )
                with zipfile.ZipFile(wheel, "a") as archive:
                    for name in (
                        "__init__.py",
                        "migrations.py",
                        "database_backup.py",
                        "migration_sql.py",
                        "models.py",
                        "registry.py",
                        "schema_task_lifecycle.py",
                        "schema_task_activity.py",
                        "schema_claude_permissions.py",
                        "schema_claude_activity.py",
                        "schema_claude_material_notice.py",
                        "schema_claude_corrections.py",
                        "schema_delivery_hold_telegram.py",
                        "schema_uncertain_decisions.py",
                        "schema_delivery_certainty.py",
                        "schema_delivery_receipts.py",
                        "schema_artifact_losses.py",
                        "schema_artifact_retirements.py",
                        "schema_topic_panels.py",
                        "schema_agent_letters.py",
                        "schema_private_turn_widgets.py",
                        "schema_topic_delivery_policies.py",
                        "schema_topic_recovery.py",
                        "schema_topic_rescue.py",
                        "schema_recovery_cards.py",
                        "schema_decision_cards.py",
                        "schema_delivery_holds.py",
                        "schema_delivery_control.py",
                        "schema_delivery_control_activation.py",
                        "schema_codex_turn_controls.py",
                        "schema_telegram_ingress.py",
                        "schema_telegram_turn_provenance.py",
                        "schema_ingress_assessments.py",
                        "schema_ingress_control.py",
                        "schema_outcome_assessments.py",
                        "schema_codex_permissions.py",
                        "schema_preacceptance_approvals.py",
                        "schema_preexecution_retry.py",
                        "delivery_receipts.py",
                    ):
                        archive.writestr(
                            f"hermes_codex_router/{name}", (package / name).read_text()
                        )
                artifacts.append(wheel)
            report = run_release_dry_run(*artifacts)
            self.assertEqual(report.schema_after_rollout, LATEST_SCHEMA_VERSION)
            self.assertEqual(report.schema_after_rollback, LATEST_SCHEMA_VERSION)
            self.assertTrue(report.durable_work_preserved)
            for old_schema in (21, 45, 46, 47, 48, 49, 50):
                old = _wheel(
                    base / f"example-old-schema-{old_schema}.whl",
                    version="0.5.0",
                    git_sha="c" * 40,
                    schema_max=old_schema,
                )
                with (
                    self.subTest(old_schema=old_schema),
                    self.assertRaises(DeploymentManifestError),
                ):
                    run_release_dry_run(artifacts[0], old)

    def test_checkpoint_lease_identity_and_visible_only_guards(self) -> None:
        from hermes_codex_router.execution_journal import ExecutionJournal

        job_id = self.fixture.enqueue()
        state = HubState.open(self.fixture.config.state_path, codex_permission_profile=None)
        try:
            lease = state.lease_provider_job("codex", "worker")
            assert lease and lease.lease_token
            state.mark_provider_job_executing(job_id, lease.lease_token)
            journal = ExecutionJournal(state)
            cwd = self.fixture.registry.projects[0].root
            journal.record_thread(job_id, lease.lease_token, "thread-1", cwd)
            journal.record_turn(job_id, lease.lease_token, "turn-1")
            self.assertIsNone(state.get_provider_job(job_id).provider_session_id)
            journal.record_item(job_id, lease.lease_token, "item-1", "visible", "commentary")
            journal.record_item(job_id, lease.lease_token, "item-1", "visible", "commentary")
            self.assertEqual(journal.partial_text(job_id), "visible")
            with self.assertRaises(StateError):
                journal.record_item(job_id, "wrong-token", "item-2", "x", "commentary")
            with self.assertRaises(StateError):
                journal.record_item(job_id, lease.lease_token, "item-2", "x", "reasoning")
            with self.assertRaises(StateError):
                journal.record_turn(job_id, lease.lease_token, "other-turn")
            with self.assertRaises(StateError):
                journal.record_item(
                    job_id, lease.lease_token, "large-item", "x" * 200_000, "commentary"
                )
            state.heartbeat_provider_job(
                job_id,
                lease.lease_token,
                lease_seconds=1,
                now=datetime.now(timezone.utc) - timedelta(seconds=10),
            )
            recovered = journal.claim_stale("codex", "recovery-worker")
            assert recovered is not None
            self.assertEqual(recovered.attempt_count, 1)
            with self.assertRaises(StateError):
                journal.record_completion(job_id, lease.lease_token, "Late stale result")
            self.assertEqual(journal.partial_text(job_id), "visible")
        finally:
            state.close()
