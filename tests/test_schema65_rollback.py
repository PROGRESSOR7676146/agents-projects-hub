"""The maintenance reader must never act on an install build's private offer."""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock

from hermes_codex_router import artifact_capabilities
from hermes_codex_router.hub_config import HubTelegramBot
from hermes_codex_router.state import HubState
from tests.hub_service_harness import OWNER_ID, HubHarness
from tests.test_telegram_delivery_hold_ux import _callback_update, _topic_update


class RollbackReaderTests(TestCase):
    def setUp(self):
        self.hub = HubHarness(Path(self.enterContext(TemporaryDirectory())))
        self.addCleanup(self.hub.close)
        self.hub.with_config(
            hub_bot=HubTelegramBot("example_hub_bot", self.hub.root / "bot", telegram_user_id=700),
            queue_runtime="external",
            outbox_runtime="external",
            external_worker_agent_ids=("codex",),
            message_batch_quiet_ms=5000,
        )
        self.svc = self.hub.service
        self.svc.ingress_identity = "hub"
        self.svc._publishes_controller_health = True
        self.state = self.svc.state

    def test_no_new_authority_or_spool_deletion(self):
        self.assertFalse(artifact_capabilities.EXPLICIT_ARTIFACT_LOSS_DECLARATION)
        self.assertFalse(artifact_capabilities.RECEIPT_BOUND_ARTIFACT_CLEANUP)
        self.assertFalse(hasattr(self.state.delivery, "rescue"))
        self.svc.telegram = Mock()
        update = _callback_update(912, "saved:example", chat_id=OWNER_ID, thread_id=1)
        query = update["callback_query"]
        assert isinstance(query, dict)
        query["message"]["chat"]["type"] = "private"
        self.assertTrue(self.svc.handle_update(update))
        self.svc.telegram.answer_callback.assert_called_once()
        self.assertIn("недоступна", self.svc.telegram.answer_callback.call_args.args[1])
        self.svc.telegram.send_html.assert_not_called()
        self.svc.telegram.send_document.assert_not_called()

    def test_new_input_cannot_join_a_batch_with_a_private_recipient(self):
        self.assertTrue(self.svc.handle_update(_topic_update(201, "original")))
        db = self.state._connection
        job = db.execute("SELECT job_id FROM provider_jobs").fetchone()[0]
        db.execute("INSERT INTO telegram_request_owners VALUES (?,?,?)", (job, OWNER_ID, 700))
        db.commit()
        self.assertTrue(self.svc.handle_update(_topic_update(202, "unattributed")))
        self.assertEqual(db.execute("SELECT COUNT(*) FROM provider_jobs").fetchone()[0], 2)
        self.assertEqual(
            [tuple(row) for row in db.execute("SELECT * FROM telegram_request_owners")],
            [(job, OWNER_ID, 700)],
        )

    def test_parked_result_and_claim_survive_repeated_opens(self):
        self.assertTrue(self.svc.handle_update(_topic_update(203, "original")))
        from datetime import datetime, timedelta, timezone

        job = self.state.lease_provider_job(
            "codex", "worker", now=datetime.now(timezone.utc) + timedelta(minutes=1)
        )
        assert job and job.lease_token
        self.state.mark_provider_job_executing(job.job_id, job.lease_token)
        self.state.commit_provider_result(
            job.job_id,
            job.lease_token,
            visible_response="stored",
            telegram_html="stored",
            sender_agent_id="codex",
        )
        outbox = self.state.get_telegram_outbox_for_job(job.job_id)
        db = self.state._connection
        db.execute(
            "UPDATE telegram_outbox SET status='failed', error_code='topic_unavailable', attempt_count=1 WHERE outbox_id=?",
            (outbox.outbox_id,),
        )
        db.execute(
            "INSERT INTO telegram_request_owners VALUES (?,?,?)", (job.job_id, OWNER_ID, 700)
        )
        db.execute(
            "INSERT INTO telegram_private_rescues VALUES (?,?,?,?,?,?,?,?)",
            (
                outbox.outbox_id,
                job.job_id,
                "example",
                "a" * 64,
                "2026-01-01",
                "2026-01-08",
                "2026-01-01",
                912,
            ),
        )
        db.commit()
        self.assertTrue(self.svc.handle_update(_topic_update(204, "later")))
        for _ in range(2):
            state = HubState.open(self.svc.config.state_path, codex_permission_profile=None)
            try:
                self.assertEqual(state.reliability_snapshot()["unavailable_topic_results"], 1)
                self.assertIsNone(
                    state.lease_provider_job(
                        "codex", "worker", now=datetime.now(timezone.utc) + timedelta(minutes=5)
                    )
                )
                row = state.get_telegram_outbox_for_job(job.job_id)
                self.assertEqual(
                    (row.status, row.error_code, row.attempt_count),
                    ("failed", "topic_unavailable", 1),
                )
                self.assertEqual(
                    tuple(
                        state._connection.execute(
                            "SELECT token, started, message_id FROM telegram_private_rescues"
                        ).fetchone()
                    ),
                    ("example", "2026-01-01", 912),
                )
            finally:
                state.close()
