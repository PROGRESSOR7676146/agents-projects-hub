"""Numeric topic identity, physical worktree separation and exact active-turn input."""

from __future__ import annotations

import subprocess
import unittest
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

from hermes_codex_router.codex_appserver import CodexAppServerClient, StoredTurnOutcome
from hermes_codex_router.codex_live_control import CodexLiveControl
from hermes_codex_router.codex_permissions import CodexPermissionProfileError
from hermes_codex_router.execution_journal import ExecutionJournal
from hermes_codex_router.state import HubState
from tests import test_codex_worker as workers
from tests.test_codex_appserver import FakeTransport
from tests.test_codex_live_control import ControlClient


class FullClient(ControlClient):
    permission_profile = "full"
    transport_mode = "socket"


class FullSteeringTests(unittest.TestCase):
    def setUp(self):
        f = self.f = workers.CodexQueueWorkerTests()
        f.setUp()
        self.addCleanup(f.tearDown)
        f.config = replace(f.config, codex_permission_profile="full")
        parent = f.enqueue()
        self.state = HubState.open(f.config.state_path, codex_permission_profile="full")
        self.addCleanup(self.state.close)
        leased = self.state.lease_provider_job("codex", "example-worker")
        assert leased is not None and leased.lease_token
        token = leased.lease_token
        self.job = self.state.mark_provider_job_executing(parent, token)
        self.state.reconcile_legacy_execution_scopes(
            {"example-project": f.registry.projects[0].root}
        )
        journal = ExecutionJournal(self.state)
        journal.record_thread(
            parent, token, "thread-1", f.registry.projects[0].root, codex_permission_profile="full"
        )
        journal.record_turn(parent, token, "turn-1")
        self.child = f.enqueue(2, "Correction", provider_session_id="thread-1")
        self.client = FullClient()

    def run_control(self, **changes):
        args = dict(
            state_factory=lambda: self.state,
            client_factory=lambda: self.client,
            config=self.f.config,
            job=self.job,
            worker_id="example-worker",
            thread_id="thread-1",
            turn_id="turn-1",
            transport_mode="socket",
            close_owned_turn_client=lambda: None,
        )
        control = CodexLiveControl(**{**args, **changes})
        control._steer(self.state)
        control.raise_deferred_failure()
        return self.state.get_provider_job(self.child).status

    def test_text_joins_exact_live_turn_once(self):
        self.assertEqual(self.run_control(), "completed")
        self.assertEqual(self.run_control(), "completed")
        self.assertEqual(len(self.client.steers), 1)
        self.assertEqual(
            self.client.steers[0],
            dict(
                thread_id="thread-1",
                turn_id="turn-1",
                text="Correction",
                client_user_message_id=self.child,
            ),
        )

    def test_worker_wait_delivers_correction_before_result(self):
        from hermes_codex_router.codex_appserver import TurnResult
        from hermes_codex_router.codex_execution_control import wait_for_controlled_codex_turn

        control = self.client

        class WaitingClient(workers.WorkerClient):
            def wait_for_turn(self, _turn_id: str):
                if not control.steered.wait(5):
                    raise AssertionError("no steering before result")
                return TurnResult("finished", 100, 10)

        result = wait_for_controlled_codex_turn(
            cast(Any, WaitingClient()),
            self.state,
            self.f.config,
            journal=ExecutionJournal(self.state),
            job=self.job,
            worker_id="example-worker",
            thread_id="thread-1",
            turn_id="turn-1",
            transport_mode="socket",
            client_factory=lambda: control,
        )
        self.assertEqual(result.text, "finished")
        self.assertEqual(self.state.get_provider_job(self.child).status, "completed")
        self.assertEqual(len(control.steers), 1)

    def test_real_socket_client_observes_exact_turn_and_appends_once(self):
        thread = dict(id="thread-1", cwd=str(self.f.registry.projects[0].root))
        transport = FakeTransport(
            [
                {"id": 1, "result": {"thread": thread}},
                {
                    "id": 2,
                    "result": {
                        "thread": {**thread, "turns": [{"id": "turn-1", "status": "inProgress"}]}
                    },
                },
                {"id": 3, "result": {"turnId": "turn-1"}},
            ]
        )
        client = CodexAppServerClient(
            transport,
            initialized=True,
            approval_policy="never",
            permission_profile="full",
            transport_mode="socket",
        )
        self.assertEqual(self.run_control(client_factory=lambda: client), "completed")
        self.assertEqual(
            [a["method"] for a in transport.sent], ["thread/read", "thread/read", "turn/steer"]
        )
        self.assertEqual(transport.sent[-1]["params"]["expectedTurnId"], "turn-1")

    def test_stop_observed_after_proof_commit_still_prevents_send(self):
        from unittest.mock import patch

        original = self.state.codex_controls.can_steer_full

        def stop(**kwargs):
            valid = original(**kwargs)
            self.assertTrue(valid)
            self.state.request_emergency_stop(
                topic_id=self.job.topic_id,
                chat_id=self.job.chat_id,
                message_id=9,
                target_agent_id="codex",
            )
            return valid

        with patch.object(self.state.codex_controls, "can_steer_full", side_effect=stop):
            self.assertIn(self.run_control(), ("queued", "cancelled"))
        self.assertFalse(self.client.steers)

    def test_wrong_turn_or_expired_parent_stays_queued(self):
        self.assertEqual(self.run_control(turn_id="other"), "queued")
        self.assertEqual(self.run_control(job=replace(self.job, lease_token="stale")), "queued")
        self.assertEqual(self.run_control(transport_mode="stdio-fallback"), "queued")
        self.assertFalse(self.client.steers)

    def test_inactive_native_turn_is_never_steered(self):
        self.client.read_turn_outcome = lambda **kw: StoredTurnOutcome("unknown")
        self.assertEqual(self.run_control(), "queued")
        self.assertFalse(self.client.steers)

    def test_different_receipt_is_uncertain(self):
        self.client.steer_turn = lambda **kw: "different-turn"
        self.assertEqual(self.run_control(), "indeterminate")

    def test_full_client_requires_socket_and_matching_response(self):
        for mode in ("stdio-fallback", None, "socket"):
            transport = FakeTransport([{"id": 1, "result": {"turnId": "turn-1"}}])
            client = CodexAppServerClient(
                transport,
                initialized=True,
                approval_policy="never",
                permission_profile="full",
                transport_mode=mode,
            )
            args = dict(
                thread_id="thread-1",
                turn_id="turn-1",
                text="Correction",
                client_user_message_id="example-child",
            )
            if mode == "socket":
                self.assertEqual(client.steer_turn(**args), "turn-1")
                self.assertEqual(transport.sent[0]["params"]["expectedTurnId"], "turn-1")
            else:
                with self.assertRaises(CodexPermissionProfileError):
                    client.steer_turn(**args)
                self.assertFalse(transport.sent)

    def test_unavailable_observation_does_not_fail_parent_or_lose_input(self):
        def timeout(**kwargs):
            raise TimeoutError()

        self.client.read_turn_outcome = timeout
        self.assertEqual(self.run_control(), "queued")
        self.assertFalse(self.client.steers)

    def test_stop_during_observation_prevents_send(self):
        def stop(**kwargs):
            self.state.request_emergency_stop(
                topic_id=self.job.topic_id,
                chat_id=self.job.chat_id,
                message_id=9,
                target_agent_id="codex",
            )
            return StoredTurnOutcome("active")

        self.client.read_turn_outcome = stop
        self.assertIn(self.run_control(), ("queued", "cancelled"))
        self.assertFalse(self.client.steers)


class TopicWorktreeTests(unittest.TestCase):
    def setUp(self):
        import tempfile

        from tests.fault_matrix_support import FaultMatrixHarness

        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.h = h = FaultMatrixHarness(Path(d.name))
        h.config = replace(
            h.config,
            topic_worktree_projects=("example-project",),
            max_parallel_roots=8,
            codex_worker_count=8,
        )
        self.root = h.registry.projects[0].root
        (self.root / "same.txt").write_text("base")
        self.git(self.root, "add", "same.txt")
        self.git(self.root, "commit", "-qm", "initial")
        self.c = h.controller()
        self.s = self.c.state
        self.addCleanup(self.s.close)

    @staticmethod
    def git(root, *args):
        return subprocess.run(
            (
                "git",
                "-C",
                str(root),
                "-c",
                "user.name=Example",
                "-c",
                "user.email=example@example.com",
                *args,
            ),
            check=True,
            capture_output=True,
            text=True,
            timeout=5,
        ).stdout.strip()

    def send(self, n, thread, text="working"):
        return self.c.handle_update(self.h.update(n, thread, text))

    def topic(self, n):
        topic = self.s.find_topic(self.h.chat_id, n)
        assert topic is not None
        return topic

    def path(self, n, state=None):
        from hermes_codex_router.topic_execution import resolve_topic_execution_root

        s = state or self.s
        topic = s.find_topic(self.h.chat_id, n)
        assert topic is not None
        return resolve_topic_execution_root(s, self.h.registry, topic)

    def lease(self, n):
        return self.s.lease_provider_job(
            "codex",
            "codex-worker" if n == 1 else f"codex-worker-{n}",
            max_parallel_roots=8,
            agent_capacities={"codex": 8},
        )

    def rename(self, n, title):
        from tests.test_topic_titles import rename_update

        self.c.handle_update(
            rename_update(title, thread_id=n, chat_id=self.h.chat_id, general=n == 1, sender_id=42)
        )

    def direct_job(self, message_id):
        from tests.fault_matrix_support import OWNER_ID

        self.h.config = replace(self.h.config, direct_message_project_id="example-project")
        service = self.h.controller(ingress_identity="codex", direct_messages_only=True)
        self.addCleanup(service.state.close)
        update: Any = self.h.update(message_id, 1, "Private request")
        message = update["message"]
        message["chat"] = {"id": OWNER_ID, "type": "private"}
        message.pop("message_thread_id")
        message.pop("is_topic_message")
        self.assertTrue(service.handle_update(update))
        topic = self.s.find_topic(OWNER_ID, 1)
        assert topic is not None
        self.assertEqual(topic.execution_scope, f"root:{self.root}")
        return self.s.provider_jobs_for_topic(topic.topic_id)[-1]

    def wait_reason(self, job):
        from datetime import datetime, timezone

        with self.s._immediate_transaction():
            return self.s.queue_visibility.wait_snapshot(
                job.job_id, now=datetime.now(timezone.utc)
            ).reason

    def test_direct_request_precedes_later_general_while_two_topic_copies_run(self):
        for slot, thread in enumerate((21, 22), 1):
            self.send(100 + slot, thread)
            running = self.lease(slot)
            assert running and running.lease_token
            self.s.mark_provider_job_executing(running.job_id, running.lease_token)
        direct = self.direct_job(103)
        self.send(104, 1)
        general = self.s.provider_jobs_for_topic(self.topic(1).topic_id)[0]
        self.assertEqual(self.wait_reason(direct), "worker_unknown")
        leased = self.lease(3)
        assert leased
        self.assertEqual(leased.job_id, direct.job_id)
        self.assertEqual(self.wait_reason(general), "root_active")
        self.assertIsNone(self.lease(4))

    def test_direct_lease_allows_managed_topic_but_not_another_primary_writer(self):
        direct = self.direct_job(101)
        first = self.lease(1)
        assert first and first.lease_token
        self.assertEqual(first.job_id, direct.job_id)
        self.send(102, 1)
        self.send(103, 21)
        sibling = self.s.provider_jobs_for_topic(self.topic(21).topic_id)[0]
        self.assertEqual(self.wait_reason(sibling), "worker_unknown")
        leased = self.lease(2)
        assert leased
        self.assertEqual(leased.job_id, sibling.job_id)
        self.assertIsNone(self.lease(3))

    def test_direct_waits_for_general_but_not_independent_uncertainty(self):
        self.send(101, 1)
        general = self.lease(1)
        assert general and general.lease_token
        direct = self.direct_job(102)
        self.assertEqual(self.wait_reason(direct), "root_active")
        self.assertIsNone(self.lease(2))
        self.send(103, 21)
        other = self.lease(2)
        assert other and other.lease_token
        self.s.mark_provider_job_executing(other.job_id, other.lease_token)
        self.s.mark_provider_job_indeterminate(
            other.job_id, other.lease_token, error_code="example", error_detail="example"
        )
        self.s.release_provider_job_lease(general.job_id, general.lease_token)
        self.assertEqual(self.wait_reason(direct), "worker_unknown")
        self.assertIsNotNone(self.lease(3))

    def test_direct_fails_closed_for_mismatched_roots_and_non_project_chats(self):
        from datetime import datetime, timezone

        from hermes_codex_router.personal_chats import PERSONAL_BASE

        self.send(101, 21)
        self.assertIsNotNone(self.lease(1))
        direct = self.direct_job(102)
        db = self.s._connection
        for field, value in (
            ("execution_scope", f"root:{self.root}-other"),
            ("execution_scope", "project:example-project"),
            ("thread_id", 2),
            ("chat_id", PERSONAL_BASE + 1),
            ("chat_id", self.h.chat_id - 1),
        ):
            with self.subTest(field=field, value=value):
                db.execute("BEGIN IMMEDIATE")
                try:
                    db.execute(
                        f"UPDATE topics SET {field}=? WHERE topic_id=?",
                        (value, direct.topic_id),
                    )
                    snapshot = self.s.queue_visibility.wait_snapshot(
                        direct.job_id, now=datetime.now(timezone.utc)
                    )
                    self.assertEqual(snapshot.reason, "root_active")
                finally:
                    db.rollback()
        with self.s._immediate_transaction():
            db.execute(
                "UPDATE worktree_lanes SET branch_name='other' WHERE topic_id=?",
                (self.topic(21).topic_id,),
            )
        self.assertIsNone(self.lease(2))

    def test_eight_distinct_writers_ninth_waits_same_topic_fifo(self):
        for n in range(1, 10):
            self.assertTrue(self.send(100 + n, n))
            if n == 1:
                self.send(200, 1, "second")
        leases = [self.lease(n) for n in range(1, 9)]
        self.assertTrue(all(leases))
        self.assertEqual(len({j.topic_id for j in leases if j}), 8)
        self.assertEqual(len({j.session_id for j in leases if j}), 8)
        self.assertIsNone(self.lease(9))
        self.assertEqual(self.path(1), self.root)
        self.assertEqual(len({self.path(n) for n in range(1, 10)}), 9)

    def test_identical_titles_rename_restart_and_isolated_physical_files(self):
        for n in (1, 21, 22):
            self.rename(n, "../same")
            self.send(n, n)
            self.assertEqual(self.topic(n).title, "../same")
        paths = [self.path(n) for n in (1, 21, 22)]
        self.assertEqual(len(set(paths)), 3)
        for n, path in enumerate(paths):
            (path / "same.txt").write_text(str(n))
        self.assertEqual([(p / "same.txt").read_text() for p in paths], ["0", "1", "2"])
        old = self.s.active_session(self.topic(21).topic_id)
        self.rename(21, "Renamed")
        self.rename(1, "Renamed")
        update: Any = self.h.update(412, 21, "again")
        update["message"]["reply_to_message"] = {
            "message_id": 21,
            "forum_topic_created": {"name": "stale"},
        }
        self.c.handle_update(update)
        other = HubState.open(self.h.config.state_path, codex_permission_profile=None)
        self.addCleanup(other.close)
        other.reconcile_legacy_execution_scopes({"example-project": self.root})
        self.assertEqual(paths, [self.path(n, other) for n in (1, 21, 22)])
        self.assertEqual(self.topic(21).title, "Renamed")
        self.assertEqual(self.topic(1).title, "Renamed")
        after = other.active_session(self.topic(21).topic_id)
        assert old and after
        self.assertEqual(after.session_id, old.session_id)

    def test_branch_drift_refuses_worker_execution(self):
        from hermes_codex_router.registry import ExecutionRootError

        self.send(91, 91)
        root = self.path(91)
        self.git(root, "switch", "-qc", "wrong")
        with self.assertRaises(ExecutionRootError):
            self.path(91)
        self.send(92, 91, "/status")
        self.assertIn("не подтверждена", cast(Any, self.c.telegram).sent[-1][-1])

    def test_existing_foreign_directory_is_never_adopted_or_overwritten(self):
        from hermes_codex_router.worktrees import lane_path

        self.rename(77, "same")
        lane = lane_path(self.h.registry.projects[0], f"hub-topic-{self.topic(77).topic_id}")
        lane.mkdir(parents=True)
        (lane / "example").write_text("retain")
        self.send(707, 77)
        self.assertIsNone(self.lease(1))
        self.assertEqual((lane / "example").read_text(), "retain")
        self.assertIsNone(self.s.active_lane_for_topic(self.topic(77).topic_id))
        self.assertTrue(cast(Any, self.c.telegram).sent)

    def test_existing_native_session_does_not_move_implicitly(self):
        self.h.select_topic_agent(27, "codex")
        session = self.s.active_session(self.topic(27).topic_id)
        assert session
        self.s.bind_provider_session(session.session_id, "existing", None)
        self.send(81, 27)
        self.assertEqual(self.path(27), self.root)
        active = self.s.active_session(self.topic(27).topic_id)
        assert active
        self.assertEqual(active.provider_session_id, "existing")
        self.assertFalse(self.s.list_lanes())
        self.assertIsNotNone(self.lease(1))

    def test_commands_and_untrusted_updates_do_not_create_lanes(self):
        self.rename(44, "new name")
        self.send(42, 44, "/status")
        update: Any = self.h.update(43, 44, "no")
        update["message"]["from"]["id"] = 333
        self.c.handle_update(update)
        self.assertFalse(self.s.list_lanes())
        self.assertEqual(len(list(self.root.glob(".hub/topic-worktrees/hub-topic-*"))), 0)

    def test_two_workers_really_overlap_writes_on_different_branches(self):
        agents = ("opencode", "antigravity")
        for n, agent in enumerate(agents, 10):
            self.h.select_topic_agent(n, agent)
            self.send(n, n)
        self.check_overlapping_writes({a: self.path(n) for n, a in enumerate(agents, 10)})
        self.assertEqual((self.root / "same.txt").read_text(), "base")

    def test_direct_and_topic_workers_write_to_independent_files(self):
        from tests.fault_matrix_support import OWNER_ID

        topic = self.s.observe_topic(
            project_id="example-project",
            chat_id=OWNER_ID,
            thread_id=1,
            title="Direct",
            execution_root=self.root,
        )
        self.s.activate_agent(topic.topic_id, "opencode", "provider-selected", "high")
        self.assertEqual(self.direct_job(101).agent_id, "opencode")
        self.h.select_topic_agent(21, "antigravity")
        self.send(102, 21)
        self.check_overlapping_writes({"opencode": self.root, "antigravity": self.path(21)})

    def check_overlapping_writes(self, roots):
        import threading
        from concurrent.futures import ThreadPoolExecutor

        from hermes_codex_router.external_runtime import ExternalTurnResult

        both = threading.Barrier(2, timeout=8)
        writes: dict[str, Path] = {}

        class Adapter:
            def __init__(self, name):
                self.runtime = name

            def run_turn(self, **kwargs):
                path = Path(kwargs["cwd"]) / "same.txt"
                path.write_text(self.runtime)
                both.wait()
                if path.read_text() == self.runtime:
                    writes[self.runtime] = path
                return ExternalTurnResult(
                    self.runtime, "done", self.runtime + "-session", "example"
                )

        def run(name):
            worker = self.h.worker(name, Adapter(name))
            try:
                return worker.run_cycle()
            finally:
                worker.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(list(pool.map(run, roots)), [True, True])
        self.assertEqual(writes, {name: root / "same.txt" for name, root in roots.items()})

    def test_symlinked_parent_refused_without_outside_write(self):
        target = self.root.parent / "outside"
        target.mkdir()
        (self.root / ".hub").symlink_to(target, target_is_directory=True)
        self.send(451, 45)
        self.assertIsNone(self.lease(1))
        self.assertFalse(list(target.iterdir()))

    def test_mismatched_linked_checkout_is_not_trusted(self):
        from hermes_codex_router.registry import ExecutionRootError

        self.send(31, 31)
        self.send(32, 32)
        first, second = self.path(31), self.path(32)
        (first / ".git").write_bytes((second / ".git").read_bytes())
        with self.assertRaises(ExecutionRootError):
            self.path(31)

    def test_rotation_summary_only_reaches_first_job_of_exact_generation(self):
        from hermes_codex_router.rotation_note import rotation_note
        from hermes_codex_router.topic_workspaces import isolate_topic

        self.h.select_topic_agent(27, "opencode")
        topic = self.topic(27)
        first = self.s.active_session(topic.topic_id)
        assert first
        self.s.bind_provider_session(first.session_id, "existing", None)
        isolate_topic(
            self.h.config,
            self.s,
            topic,
            expected_session_id=first.session_id,
            summary="Earlier visible result",
        )
        self.assertFalse(self.s._connection.execute("SELECT 1 FROM provider_jobs").fetchone())
        self.send(501, 27, "first")
        self.send(501, 27, "first")
        self.send(502, 27, "later")
        self.h.select_topic_agent(28, "opencode")
        self.send(503, 28, "other")
        jobs = [
            self.s.get_provider_job(r[0])
            for r in self.s._connection.execute(
                "SELECT job_id FROM provider_jobs ORDER BY message_id"
            )
        ]
        self.assertEqual([j.payload_text for j in jobs], ["first", "later", "other"])
        worker = self.h.worker("opencode", object())
        self.addCleanup(worker.close)
        self.assertIn("Earlier visible result", rotation_note(worker.state, jobs[0]))
        for j in jobs[1:]:
            self.assertNotIn("Earlier visible result", rotation_note(worker.state, j))
        self.assertFalse(list(self.root.rglob("*rotation-note*")))
        self.assertFalse(self.s._connection.execute("SELECT 1 FROM pending_handoffs").fetchone())
        (note,) = self.h.config.state_path.parent.glob("*.rotation-note-*")
        self.assertEqual(note.stat().st_mode & 0o777, 0o600)
        note.chmod(0o644)
        from hermes_codex_router.state import StateError

        with self.assertRaises(StateError):
            rotation_note(worker.state, jobs[0])

    def test_rotation_note_visible_in_adapter_separate_from_current_input(self):
        from hermes_codex_router.external_runtime import ExternalTurnResult
        from hermes_codex_router.topic_workspaces import isolate_topic

        prompts = []

        class Adapter:
            runtime = "opencode"

            def run_turn(self, **kwargs):
                prompts.append(kwargs["prompt"])
                return ExternalTurnResult("opencode", "done", "new-native", "example")

        self.h.select_topic_agent(27, "opencode")
        topic = self.topic(27)
        active = self.s.active_session(topic.topic_id)
        assert active
        isolate_topic(
            self.h.config,
            self.s,
            topic,
            expected_session_id=active.session_id,
            summary="Prior decision",
        )
        self.send(501, 27, "new task")
        worker = self.h.worker("opencode", Adapter())
        self.addCleanup(worker.close)
        self.assertTrue(worker.run_cycle())
        self.assertEqual(len(prompts), 1)
        self.assertEqual(prompts[0].count("Prior decision"), 1)
        self.assertTrue(prompts[0].endswith("CURRENT USER TURN:\nnew task"))

    def test_bad_note_refuses_before_execution_and_leaves_other_work_available(self):
        from hermes_codex_router.topic_workspaces import isolate_topic

        self.h.select_topic_agent(27, "opencode")
        topic = self.topic(27)
        first = self.s.active_session(topic.topic_id)
        assert first
        isolate_topic(
            self.h.config,
            self.s,
            topic,
            expected_session_id=first.session_id,
            summary="Prior decision",
        )
        (note,) = self.h.config.state_path.parent.glob("*.rotation-note-*")
        note.chmod(0o644)
        self.send(501, 27, "first")
        self.h.select_topic_agent(28, "codex")
        self.send(502, 28, "independent")
        worker = self.h.worker("opencode", object())
        self.addCleanup(worker.close)
        self.assertTrue(worker.run_cycle())
        job = self.h.one_job(27)
        self.assertEqual((job.status, job.error_class), ("failed", "pre_execution"))
        self.assertIsNone(job.provider_started_at)
        self.assertEqual(job.error_code, "rotation_note_invalid")
        self.assertIsNotNone(self.lease(1))

    def test_failed_note_write_rolls_back_lane_and_session(self):
        from unittest.mock import patch

        from hermes_codex_router.topic_workspaces import isolate_topic

        self.h.select_topic_agent(27, "codex")
        topic = self.topic(27)
        first = self.s.active_session(topic.topic_id)
        assert first
        with patch("hermes_codex_router.topic_workspaces.save_note", side_effect=OSError):
            with self.assertRaises(OSError):
                isolate_topic(
                    self.h.config,
                    self.s,
                    topic,
                    expected_session_id=first.session_id,
                    summary="Prior decision",
                )
        self.assertEqual(self.s.active_session(topic.topic_id), first)
        self.assertFalse(self.s.list_lanes())
        self.assertEqual(len(list(self.root.glob(".hub/topic-worktrees/hub-topic-*"))), 1)

    def test_rotation_summary_validation_precedes_git_and_history_changes(self):
        from hermes_codex_router.state import StateError
        from hermes_codex_router.topic_workspaces import isolate_topic

        self.h.select_topic_agent(27, "codex")
        topic = self.topic(27)
        previous = self.s.active_session(topic.topic_id)
        assert previous
        for bad in ("  ", "a" * 2001, "\x00bad"):
            with self.assertRaises(StateError):
                isolate_topic(
                    self.h.config,
                    self.s,
                    topic,
                    expected_session_id=previous.session_id,
                    summary=bad,
                )
        self.assertEqual(previous, self.s.active_session(topic.topic_id))
        self.assertFalse(self.s.list_lanes())
        self.assertFalse((self.root / ".hub/topic-worktrees").exists())

    def test_explicit_idle_rotation_archives_old_native_sessions_atomically(self):
        from hermes_codex_router.state import StateError
        from hermes_codex_router.topic_workspaces import isolate_topic

        self.h.select_topic_agent(27, "codex")
        topic = self.topic(27)
        first = self.s.active_session(topic.topic_id)
        assert first
        self.s.bind_provider_session(first.session_id, "existing", None)
        second = self.s.activate_agent(topic.topic_id, "opencode", "sample-model", "high")
        self.s.bind_provider_session(second.session_id, "other", None)
        with self.assertRaises(StateError):
            isolate_topic(self.h.config, self.s, topic, expected_session_id=first.session_id)
        self.assertFalse(self.s.list_lanes())
        isolate_topic(self.h.config, self.s, topic, expected_session_id=second.session_id)
        new = self.s.active_session(topic.topic_id)
        assert new
        self.assertEqual(
            (new.agent_id, new.model, new.provider_session_id), ("opencode", "sample-model", None)
        )
        self.assertNotEqual(self.path(27), self.root)
        for original in (first, second):
            saved = self.s.get_session(original.session_id)
            self.assertEqual(saved.status, "archived")
            self.assertTrue(saved.provider_session_id)

    def test_queued_job_blocks_rotation_before_git_effects(self):
        from hermes_codex_router.state import StateError
        from hermes_codex_router.topic_workspaces import isolate_topic

        self.h.select_topic_agent(27, "codex")
        topic = self.topic(27)
        active = self.s.active_session(topic.topic_id)
        assert active
        self.s.bind_provider_session(active.session_id, "existing", None)
        self.send(51, 27)
        with self.assertRaises(StateError):
            isolate_topic(self.h.config, self.s, topic, expected_session_id=active.session_id)
        self.assertFalse(self.s.list_lanes())
        self.assertFalse((self.root / ".hub" / "topic-worktrees").exists())
        self.assertEqual(self.s.get_session(active.session_id).status, "active")

    def test_five_per_provider_and_shared_limit_of_eight(self):
        for n in range(1, 11):
            if n > 5:
                self.h.select_topic_agent(n, "opencode")
            self.send(n, n)

        def take(agent, slot):
            return self.s.lease_provider_job(
                agent,
                f"example-{agent}-{slot}",
                max_parallel_roots=8,
                agent_capacities={"codex": 5, "opencode": 5},
            )

        for slot in range(5):
            self.assertIsNotNone(take("codex", slot))
        for slot in range(3):
            self.assertIsNotNone(take("opencode", slot))
        self.assertIsNone(take("opencode", 3))

    def test_interruption_after_effect_preserves_checkout_and_inspects_once(self):
        from types import SimpleNamespace

        from hermes_codex_router.owner_decision_callback import handle_owner_decision_callback
        from hermes_codex_router.telegram import TopicCallback
        from hermes_codex_router.uncertain_decision import CONTINUATION_PROMPT, parse_prompt_part
        from tests import test_uncertain_decision as fixtures
        from tests.fault_matrix_support import OWNER_ID

        self.h.select_topic_agent(28, "antigravity")
        self.send(501, 28, "apply once")
        topic = self.topic(28)
        job = self.s.lease_provider_job("antigravity", "example")
        assert job and job.lease_token
        self.s.mark_provider_job_executing(job.job_id, job.lease_token)
        effect = self.path(28) / "effect.txt"
        effect.write_text("once")
        with fixtures.enabled():
            self.s.terminate_provider_job_with_notice(
                job.job_id,
                job.lease_token,
                status="indeterminate",
                error_class="ambiguous_execution",
                error_code="ExampleError",
                sender_agent_id="antigravity",
                telegram_html="Interrupted",
                decision_prompt=True,
            )
            db = self.s._connection
            part = db.execute(
                "SELECT outbox_id,part_index,telegram_html FROM telegram_outbox_parts ORDER BY part_index DESC LIMIT 1"
            ).fetchone()
            snapshot = parse_prompt_part(part["telegram_html"])
            assert snapshot
            with db:
                db.execute(
                    "UPDATE telegram_outbox_parts SET telegram_message_id=905,receipt_validation_version=1 WHERE outbox_id=? AND part_index=?",
                    (part[0], part[1]),
                )
            self.send(502, 29, "unrelated")
            sibling = self.lease(2)
            assert sibling
            self.assertEqual(sibling.topic_id, self.topic(29).topic_id)
            self.assertFalse((self.path(29) / "effect.txt").exists())
            bot = self.h.config.hub_bot
            assert bot
            service = SimpleNamespace(
                config=replace(self.h.config, hub_bot=replace(bot, telegram_user_id=777000)),
                state=self.s,
                registry=self.h.registry,
                telegram=fixtures.FakeTelegram(),
            )
            cb = TopicCallback(
                callback_id="decision",
                chat_id=topic.chat_id,
                thread_id=28,
                message_id=905,
                sender_id=OWNER_ID,
                message_sender_id=777000,
                data=f"ud:c:{snapshot}",
            )
            for _ in range(2):
                handle_owner_decision_callback(service, cb)
            jobs = self.s.provider_jobs_for_topic(topic.topic_id)
            self.assertEqual(len(jobs), 2, service.telegram.answers)
            self.assertEqual(jobs[0].status, "indeterminate")
            self.assertEqual(jobs[0].attempt_count, 1)
            self.assertEqual(jobs[1].session_id, job.session_id)
            self.assertEqual(jobs[1].payload_text, CONTINUATION_PROMPT)
            self.assertEqual(effect.read_text(), "once")

    def test_uncertainty_and_held_tail_do_not_block_independent_worktrees(self):
        self.send(101, 10)
        lease = self.lease(1)
        self.send(102, 10, "second")
        self.send(103, 11)
        assert lease and lease.lease_token
        self.s.mark_provider_job_executing(lease.job_id, lease.lease_token)
        self.s.mark_provider_job_indeterminate(
            lease.job_id, lease.lease_token, error_code="example", error_detail="example"
        )
        self.assertEqual(self.s.materialize_held_provider_jobs(), 1)
        self.assertEqual(self.s.held_provider_job_count(self.topic(10).topic_id), 1)
        self.assertEqual(self.s.held_provider_job_count(self.topic(11).topic_id), 0)
        self.assertIsNotNone(self.s.root_blocker_for_topic(self.topic(10).topic_id))
        self.assertIsNone(self.s.root_blocker_for_topic(self.topic(11).topic_id))
        self.send(104, 11, "new request")
        self.send(105, 12, "fresh checkout")
        self.assertTrue(self.s.provider_jobs_for_topic(self.topic(12).topic_id))
        sibling = self.s.provider_jobs_for_topic(self.topic(11).topic_id)[0]
        self.assertEqual(self.wait_reason(sibling), "worker_unknown")
        restarted = HubState.open(self.h.config.state_path, codex_permission_profile=None)
        try:
            chosen = restarted.lease_provider_job(
                "codex", "codex-worker-2", max_parallel_roots=8, agent_capacities={"codex": 8}
            )
            assert chosen is not None
            self.assertEqual(chosen.job_id, sibling.job_id)
            self.assertEqual(restarted.get_provider_job(lease.job_id).status, "indeterminate")
            self.assertEqual(restarted.get_provider_job(lease.job_id).attempt_count, 1)
        finally:
            restarted.close()
        self.s.resolve_indeterminate_job(lease.job_id, "acknowledged")
        third = self.lease(3)
        assert third
        self.assertEqual(third.topic_id, self.topic(12).topic_id)
        self.assertIsNone(self.lease(4))

    def test_unknown_execution_requires_a_complete_lane_pair_and_distinct_roots(self):
        self.send(101, 10)
        self.send(102, 11)
        active = self.lease(1)
        assert active and active.lease_token
        self.s.mark_provider_job_executing(active.job_id, active.lease_token)
        self.s.mark_provider_job_indeterminate(
            active.job_id, active.lease_token, error_code="example", error_detail="example"
        )
        topic = self.topic(11)
        db = self.s._connection
        for sql, args in (
            ("UPDATE worktree_lanes SET branch_name='other' WHERE topic_id=?", (topic.topic_id,)),
            ("UPDATE topics SET execution_scope=NULL WHERE topic_id=?", (topic.topic_id,)),
            (
                "UPDATE topics SET execution_scope=?,project_id='other' WHERE topic_id=?",
                (self.topic(10).execution_scope, topic.topic_id),
            ),
        ):
            with self.subTest(sql=sql):
                db.execute("SAVEPOINT invalid_lane")
                try:
                    db.execute(sql, args)
                    self.assertIsNotNone(self.s.root_blocker_for_topic(topic.topic_id))
                finally:
                    db.execute("ROLLBACK TO invalid_lane")
                    db.execute("RELEASE invalid_lane")

    def test_exact_archived_scope_can_be_retired_only_by_local_rotation(self):
        from hermes_codex_router.topic_workspaces import isolate_topic, prepare_topic_workspace

        self.h.select_topic_agent(27, "codex")
        topic = self.topic(27)
        old = self.root.parent / "example-project-retired"
        old.mkdir()
        self.s.register_lane(
            lane_id="retired",
            project_id=topic.project_id,
            worktree_path=old,
            branch_name="example-retired",
            topic_id=topic.topic_id,
        )
        self.s.archive_lane("retired", project_id=topic.project_id, project_root=self.root)
        old.rmdir()
        # Reproduce an old database that retained its archived checkout scope.
        with self.s._immediate_transaction():
            self.s._connection.execute(
                "UPDATE topics SET execution_scope=? WHERE topic_id=?",
                ("root:" + str(old), topic.topic_id),
            )
        stale = self.topic(27)
        active = self.s.active_session(topic.topic_id)
        assert active
        self.assertFalse(prepare_topic_workspace(self.h.config, self.s, stale, 42))
        self.assertFalse(self.s.active_lane_for_topic(topic.topic_id))
        isolate_topic(self.h.config, self.s, stale, expected_session_id=active.session_id)
        self.assertNotEqual(self.path(27), self.root)
        self.assertEqual(self.s.get_lane("retired")["status"], "archived")

    def test_arbitrary_orphan_scope_never_authorizes_rotation(self):
        from hermes_codex_router.topic_workspaces import isolate_topic
        from hermes_codex_router.worktrees import WorktreeError

        self.h.select_topic_agent(27, "codex")
        topic = self.topic(27)
        active = self.s.active_session(topic.topic_id)
        assert active
        with self.s._immediate_transaction():
            self.s._connection.execute(
                "UPDATE topics SET execution_scope=? WHERE topic_id=?",
                ("root:" + str(self.root.parent / "unverified"), topic.topic_id),
            )
        with self.assertRaises(WorktreeError):
            isolate_topic(
                self.h.config, self.s, self.topic(27), expected_session_id=active.session_id
            )
        self.assertFalse(self.s.list_lanes())

    def test_explicit_archive_returns_to_serialized_base_even_after_cleanup(self):
        from hermes_codex_router.topic_workspaces import prepare_topic_workspace, workspace_status
        from hermes_codex_router.worktrees import cleanup_worktree

        self.h.select_topic_agent(42, "codex")
        topic = self.topic(42)
        self.assertTrue(prepare_topic_workspace(self.h.config, self.s, topic, 42))
        path = self.path(42)
        lane = f"hub-topic-{topic.topic_id}"
        self.s.archive_lane(lane, project_id=topic.project_id, project_root=self.root)
        cleanup_worktree(self.h.registry.projects[0], lane, recorded_path=path)
        self.s.mark_lane_cleaned(lane)
        self.assertIn("архив", workspace_status(self.h.config, self.s, self.topic(42)))
        self.send(101, 42)
        self.assertEqual(self.path(42), self.root)
        self.assertFalse(path.exists())
        self.assertIsNotNone(self.lease(1))
        self.send(102, 1)
        self.assertIsNone(self.lease(2))

    def test_manual_sibling_with_previously_legal_name_keeps_its_path_and_lock(self):
        from hermes_codex_router.worktrees import cleanup_worktree

        self.h.select_topic_agent(42, "codex")
        topic = self.topic(42)
        lane = f"hub-topic-{topic.topic_id}"
        path = self.root.with_name(self.root.name + "-" + lane)
        branch = f"hub/topic-{topic.topic_id}"
        self.git(self.root, "worktree", "add", "-b", branch, str(path))
        self.s.register_lane(
            lane_id=lane,
            project_id=topic.project_id,
            worktree_path=path,
            branch_name=branch,
            topic_id=topic.topic_id,
        )
        self.assertEqual(self.path(42), path)
        self.s.archive_lane(lane, project_id=topic.project_id, project_root=self.root)
        cleanup_worktree(self.h.registry.projects[0], lane, recorded_path=path)
        self.assertFalse(path.exists())

    def test_relative_gitdir_backlink_must_resolve_to_the_exact_pointer(self):
        import os

        from hermes_codex_router.registry import ExecutionRootError

        self.send(42, 42)
        root = self.path(42)
        admin = Path(self.git(root, "rev-parse", "--absolute-git-dir"))
        from unittest.mock import patch

        # Git < 2.48 cannot list worktrees with a relative backlink. Keep the
        # real registration and vary only the backlink read by our validator.
        read = Path.read_text

        def backlink(path, *args, **kwargs):
            return (
                os.path.relpath(target, admin) + "\n"
                if path == admin / "gitdir"
                else read(path, *args, **kwargs)
            )

        with patch.object(Path, "read_text", backlink):
            target = root / ".git"
            self.assertEqual(self.path(42), root)
            target = self.root / ".git"
            with self.assertRaises(ExecutionRootError):
                self.path(42)

    def test_interrupted_checkout_is_not_reused_or_routed_to_base(self):
        from unittest.mock import patch

        real = subprocess.run
        attempts = []

        def interrupted(argv, *args, **kwargs):
            if "worktree" in argv and "add" in argv:
                real(argv, *args, **kwargs)
                attempts.append(argv)
                raise subprocess.TimeoutExpired(argv, 15)
            return real(argv, *args, **kwargs)

        with patch("subprocess.run", side_effect=interrupted):
            self.send(42, 42)
            self.send(43, 42)
        self.assertEqual(len(attempts), 1)
        self.assertIsNone(self.lease(1))
        self.assertIsNone(self.s.active_lane_for_topic(self.topic(42).topic_id))
        self.assertTrue(Path(attempts[0][-2]).is_dir())
