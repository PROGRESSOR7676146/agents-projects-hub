"""ACP uses real Telegram admission, queue persistence and the external worker."""

from __future__ import annotations

import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from typing import Any

from hermes_codex_router.external_runtime import ExternalRuntimeError
from tests.fault_matrix_support import FaultMatrixHarness, RecordingAdapter


class WorkerTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.h = h = FaultMatrixHarness(base)
        h.config = replace(
            h.config,
            agents=tuple(
                replace(
                    a,
                    default_model="gemini-3.8-flash",
                    default_effort="low",
                    runtime_home=base,
                    acp_route_environment=base / "private.env",
                )
                if a.runtime == "antigravity"
                else a
                for a in h.config.agents
            ),
        )
        h.select_topic_agent(936, "antigravity")
        self.n = 535
        self.enqueue("Inspect the project")

    def enqueue(self, text):
        controller = self.h.controller()
        self.n += 1
        try:
            self.assertTrue(controller.handle_update(self.h.update(self.n, 936, text)))
            topic = controller.state.find_topic(self.h.chat_id, 936)
            assert topic
            controller.state.flush_message_batch(topic.topic_id)
        finally:
            controller.close()

    def run_job(self, exercise):
        class Adapter(RecordingAdapter):
            def run_turn(self, **kwargs: Any):
                exercise(kwargs.get("acp"))
                return super().run_turn(**kwargs)

        worker = self.h.worker("antigravity", Adapter("antigravity"))
        try:
            self.assertTrue(worker.run_cycle())
        finally:
            worker.close()

    def statuses(self):
        c = self.h.controller()
        try:
            return [
                r[0]
                for r in c.state._connection.execute(
                    "SELECT status FROM provider_jobs ORDER BY topic_sequence"
                )
            ]
        finally:
            c.close()

    def test_qualified_pairs_only_and_single_catalog_snapshot(self):
        from unittest.mock import Mock

        from hermes_codex_router.acp_queue import for_turn
        from hermes_codex_router.external_runtime import ExternalCliAdapter
        from hermes_codex_router.served_models import LaunchRoute

        checked = []

        def exercise(parent):
            for model, levels in (
                ("gemini-3.8-flash", ("low", "medium", "high")),
                ("gemini-4-neon", ("low", "medium", "high", "xhigh")),
                ("gemini-4-carbon", ("low", "medium", "high")),
                ("gemini-4-hydrogen", ("low", "medium", "high", "xhigh")),
                ("gemini-4-hydrogen-tiered", ()),
                ("gemini-4-argon", ()),
            ):
                for level in ("low", "medium", "high", "xhigh", "default", "max", None):
                    job = replace(parent.job, model=model, effort=level)
                    queue = for_turn(
                        parent.config, parent.state, parent.agent, job, parent.token, parent.root
                    )
                    if level not in levels:
                        self.assertIsNone(queue)
                        continue
                    assert queue is not None
                    exact = model if "flash" in model else f"{model}-{level}"
                    route = Mock(return_value=LaunchRoute(frozenset({model, exact}), True))
                    adapter = ExternalCliAdapter("antigravity", route_ids=route)
                    argv = adapter.build_argv(
                        cwd=parent.root, prompt="text", model=model, effort=level, acp=queue
                    )
                    route.assert_called_once_with()
                    self.assertIn("gemini-api://" + exact, argv)
                    assert queue.target is not None
                    self.assertEqual(queue.target.route_id, exact)
                    checked.append((model, level))

        self.run_job(exercise)
        self.assertEqual(len(checked), 14)
        self.assertEqual(self.statuses(), ["result_ready"])

    def test_unserved_or_mismatched_launch_cannot_bind_a_route(self):
        from hermes_codex_router.acp_dialogue import ProtocolError
        from hermes_codex_router.external_runtime import (
            ExternalCliAdapter,
            ProviderUnavailableError,
        )
        from hermes_codex_router.served_models import LaunchRoute

        def exercise(queue):
            model = queue.job.model
            served = frozenset({model + "-high"})
            adapter = ExternalCliAdapter("antigravity", route_ids=lambda: LaunchRoute(served, True))
            with self.assertRaises(ProviderUnavailableError):
                adapter.build_argv(
                    cwd=queue.root, prompt="text", model=model, effort="low", acp=queue
                )
            self.assertIsNone(queue.target)
            with self.assertRaises(ProtocolError):
                adapter.build_argv(
                    cwd=queue.root, prompt="text", model=model, effort="high", acp=queue
                )
            self.assertIsNone(queue.target)
            queue.bind_route(model, "low", None)
            self.assertEqual(queue.target.route_id, model)
            with self.assertRaises(ProtocolError):
                queue.bind_route(model, "low", frozenset({model + "-low"}))

        self.run_job(exercise)
        self.assertEqual(self.statuses(), ["result_ready"])

    def test_order_and_reopen(self):
        seen = []

        def steer(acp):
            self.enqueue("blue")
            self.enqueue("red")
            for _ in range(2):
                seen.append(acp.claim("antigravity-session-1"))
                self.assertIsNone(acp.claim("antigravity-session-1"))
                acp.receipt()

        self.run_job(steer)
        self.assertEqual(seen, ["blue", "red"])
        self.assertEqual(self.statuses(), ["result_ready", "completed", "completed"])

    def test_disconnect_does_not_requeue_an_attempt(self):
        def interrupt(acp):
            self.enqueue("might have been sent")
            self.enqueue("unsent")
            acp.claim("antigravity-session-1")
            raise ExternalRuntimeError("lost transport")

        self.run_job(interrupt)
        self.assertEqual(self.statuses(), ["indeterminate", "indeterminate", "queued"])

    def test_incompatible_head_is_not_skipped(self):
        seen = []

        def steer(acp):
            self.enqueue("first")
            self.enqueue("second")
            with acp.state._immediate_transaction():
                acp.state._connection.execute(
                    "UPDATE provider_jobs SET effort='high' WHERE message_id=537"
                )
            seen.append(acp.claim("antigravity-session-1"))

        self.run_job(steer)
        self.assertEqual(seen, [None])
        self.assertEqual(self.statuses(), ["result_ready", "queued", "queued"])

    def test_worker_lost_after_claim_recovers_without_replaying(self):
        from datetime import datetime, timedelta, timezone
        from unittest.mock import patch

        from hermes_codex_router.acp_queue import AcpQueue

        def interrupt(acp):
            self.enqueue("attempted")
            self.enqueue("unsent")
            acp.claim("antigravity-session-1")
            raise ExternalRuntimeError("worker lost")

        with patch.object(AcpQueue, "close"):
            self.run_job(interrupt)
        self.assertEqual(self.statuses(), ["indeterminate", "executing", "queued"])
        c = self.h.controller()
        try:
            c.state.recover_stale_provider_jobs(now=datetime.now(timezone.utc) + timedelta(hours=1))
        finally:
            c.close()
        self.assertEqual(self.statuses(), ["indeterminate", "indeterminate", "queued"])

    def test_stale_owner_cannot_ack(self):
        from hermes_codex_router.state_errors import StateError

        outcomes = []

        def steer(acp):
            self.enqueue("attempted")
            acp.claim("antigravity-session-1")
            acp.token = "stale"
            try:
                acp.receipt()
            except StateError:
                outcomes.append("rejected")
            raise ExternalRuntimeError("lost owner")

        self.run_job(steer)
        self.assertEqual(outcomes, ["rejected"])
        self.assertEqual(self.statuses(), ["indeterminate", "indeterminate"])
