"""Standing per-topic continuation past an unknown final delivery (ADR 0126).

Fictional state only. The policy never changes delivery evidence: the row stays
unknown, nothing is resent and no receipt is invented.
"""

from __future__ import annotations

import io
import json
import unittest
from contextlib import redirect_stdout

from hermes_codex_router.cli import main
from hermes_codex_router.delivery_control_predicates import (
    final_control_reconciled,
    result_ready_control_reconciled,
)
from hermes_codex_router.delivery_hold_predicates import (
    job_blocks_topic_fifo,
    outbox_delivery_hold_released,
)
from hermes_codex_router.session_adoption_state import CodexSessionOrigins
from hermes_codex_router.state import StateError
from hermes_codex_router.state_lanes import LaneState
from tests import test_delivery_control_preview as preview_fixtures


class TopicDeliveryPolicyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fixture = preview_fixtures.DeliveryControlPreviewTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.state = self.fixture.state
        self.db = self.state._connection
        self.job = self.fixture.job
        self.outbox = self.fixture.outbox
        self.topic_id = self.job.topic_id

    def enable(self, topic_id: int | None = None):
        return self.state.set_topic_delivery_policy(topic_id or self.topic_id, enabled=True)

    def queue_released(self) -> bool:
        return bool(
            self.db.execute(
                f"SELECT {outbox_delivery_hold_released('o')} FROM telegram_outbox o "
                "WHERE o.outbox_id=?",
                (self.outbox.outbox_id,),
            ).fetchone()[0]
        )

    def control_released(self) -> bool:
        return bool(
            self.db.execute(
                f"SELECT {final_control_reconciled('o')} FROM telegram_outbox o "
                "WHERE o.outbox_id=?",
                (self.outbox.outbox_id,),
            ).fetchone()[0]
        )

    def fifo_blocks(self) -> bool:
        return bool(
            self.db.execute(
                f"SELECT {job_blocks_topic_fifo('j')} FROM provider_jobs j WHERE j.job_id=?",
                (self.job.job_id,),
            ).fetchone()[0]
        )

    def enqueue_tail(self, message_id: int = 153):
        session = self.state.get_session(self.job.session_id)
        tail, _ = self.state.enqueue_provider_job(
            idempotency_key=f"example-policy-tail-{message_id}",
            chat_id=self.job.chat_id,
            message_id=message_id,
            topic_id=self.job.topic_id,
            agent_id=self.job.agent_id,
            session_id=self.job.session_id,
            session_generation=self.job.session_generation,
            provider_session_id=self.job.provider_session_id,
            model=session.model,
            effort=session.effort,
            payload_text="Example successor",
            context_watermark=None,
            handoff_id=None,
        )
        return tail

    def test_default_is_off_and_the_unknown_final_blocks_queue_and_controls(self) -> None:
        self.assertIsNone(self.state.topic_delivery_policy(self.topic_id))
        purpose = self.db.execute(
            "SELECT purpose FROM telegram_outbox WHERE outbox_id=?", (self.outbox.outbox_id,)
        ).fetchone()[0]
        self.assertEqual(purpose, "provider_result")
        self.assertFalse(self.queue_released())
        self.assertFalse(self.control_released())
        self.assertTrue(self.fifo_blocks())
        self.enqueue_tail()
        self.assertIsNone(self.state.lease_provider_job("opencode", "example-worker"))
        with self.assertRaises(StateError):
            LaneState(self.db)._require_topic_execution_idle_locked(self.topic_id)

    def test_enabled_topic_releases_queue_and_controls_without_touching_evidence(self) -> None:
        tables = (
            "provider_jobs",
            "provider_job_results",
            "telegram_outbox",
            "telegram_outbox_parts",
            "telegram_send_attempts",
            "telegram_delivery_hold_dispositions",
            "telegram_delivery_control_dispositions",
        )
        rows = {t: self.db.execute(f"SELECT * FROM {t}").fetchall() for t in tables}
        policy = self.enable()
        assert policy is not None
        self.assertEqual((policy.topic_id, policy.enabled), (self.topic_id, True))
        self.assertEqual(policy.authority, "local_owner_cli")
        self.assertTrue(self.queue_released())
        self.assertTrue(self.control_released())
        self.assertFalse(self.fifo_blocks())
        for table in tables:
            self.assertEqual(self.db.execute(f"SELECT * FROM {table}").fetchall(), rows[table])
        outbox = self.state.get_telegram_outbox_for_job(self.job.job_id)
        self.assertEqual(outbox.status, "unknown")
        self.assertEqual(self.state.get_provider_job(self.job.job_id).status, "result_ready")

    def test_queue_continues_and_the_unknown_row_is_never_resent(self) -> None:
        from hermes_codex_router.outbox_sender import TelegramOutboxSender
        from tests.test_outbox_sender import Bot

        tail = self.enqueue_tail()
        self.assertIsNone(self.state.lease_provider_job("opencode", "example-worker"))
        self.enable()
        lease = self.state.lease_provider_job("opencode", "example-worker")
        assert lease is not None and lease.lease_token is not None
        self.assertEqual(lease.job_id, tail.job_id)
        self.state.mark_provider_job_executing(tail.job_id, lease.lease_token)
        self.state.commit_provider_result(
            tail.job_id,
            lease.lease_token,
            visible_response="Example tail result",
            sender_agent_id="opencode",
            telegram_html="Example tail result",
        )
        bot = Bot()
        sender = TelegramOutboxSender(
            self.fixture.fixture.config, telegram_bots={"opencode": bot, "antigravity": Bot()}
        )
        self.addCleanup(sender.close)
        self.assertTrue(sender._deliver_one("opencode"))
        self.assertFalse(sender._deliver_one("opencode"))
        self.assertEqual(len(bot.sent), 1)
        self.assertEqual(self.state.get_telegram_outbox_for_job(tail.job_id).status, "delivered")
        self.assertEqual(self.state.get_telegram_outbox_for_job(self.job.job_id).status, "unknown")

    def test_control_waits_release_new_session_lane_and_adoption_guards(self) -> None:
        with self.assertRaises(StateError):
            CodexSessionOrigins(self.state)._topic_idle(self.topic_id)
        self.enable()
        CodexSessionOrigins(self.state)._topic_idle(self.topic_id)
        LaneState(self.db)._require_topic_execution_idle_locked(self.topic_id)
        self.assertTrue(
            self.db.execute(
                f"SELECT {result_ready_control_reconciled('j')} FROM provider_jobs j "
                "WHERE j.job_id=?",
                (self.job.job_id,),
            ).fetchone()[0]
        )
        self.state.activate_agent(self.topic_id, "antigravity", "example-model", "low")

    def test_other_topics_are_unaffected(self) -> None:
        other = self.state.observe_topic(
            project_id="example-other",
            chat_id=self.job.chat_id,
            thread_id=self.fixture.outbox.thread_id + 500,
            title="Other fictional topic",
        )
        self.enable(other.topic_id)
        self.assertFalse(self.queue_released())
        self.assertFalse(self.control_released())
        self.assertTrue(self.fifo_blocks())

    def test_policy_row_must_match_the_topic_destination(self) -> None:
        self.enable()
        with self.db:
            self.db.execute(
                "UPDATE telegram_outbox SET thread_id=thread_id+1 WHERE outbox_id=?",
                (self.outbox.outbox_id,),
            )
        self.assertFalse(self.queue_released())
        self.assertFalse(self.control_released())

    def test_only_a_provider_result_with_a_saved_result_qualifies(self) -> None:
        self.enable()
        self.assertTrue(self.queue_released())
        # Purpose is immutable by trigger, so probe copies of the row with other purposes.
        for purpose in ("legacy", "execution_notice"):
            with self.subTest(purpose=purpose):
                released = self.db.execute(
                    f"""SELECT {outbox_delivery_hold_released("o")} FROM
                        (SELECT outbox_id,job_id,sender_agent_id,chat_id,thread_id,status,
                                ? AS purpose,lease_owner,lease_token,lease_expires_at,send_started_at
                         FROM telegram_outbox WHERE outbox_id=?) o""",
                    (purpose, self.outbox.outbox_id),
                ).fetchone()[0]
                self.assertFalse(released)
        with self.db:
            self.db.execute("DELETE FROM provider_job_results WHERE job_id=?", (self.job.job_id,))
        self.assertFalse(self.queue_released())

    def test_non_unknown_and_non_result_ready_rows_are_not_released_by_policy(self) -> None:
        self.enable()
        with self.db:
            self.db.execute(
                "UPDATE provider_jobs SET status='failed' WHERE job_id=?", (self.job.job_id,)
            )
        self.assertFalse(self.queue_released())
        self.assertFalse(self.control_released())

    def test_progress_deliveries_are_not_covered(self) -> None:
        from hermes_codex_router.delivery_control_predicates import progress_control_reconciled

        progress = self.fixture.progress()
        self.enable()
        self.assertFalse(
            self.db.execute(
                f"SELECT {progress_control_reconciled('p')} FROM provider_progress_deliveries p "
                "WHERE p.progress_id=?",
                (progress,),
            ).fetchone()[0]
        )

    def test_disable_is_a_kill_switch_that_restores_the_barrier(self) -> None:
        self.enable()
        self.assertTrue(self.queue_released())
        policy = self.state.set_topic_delivery_policy(self.topic_id, enabled=False)
        assert policy is not None
        self.assertFalse(policy.enabled)
        self.assertFalse(self.queue_released())
        self.assertFalse(self.control_released())
        self.assertTrue(self.fifo_blocks())

    def test_raw_unknown_counts_stay_visible_and_policy_rows_count_as_released(self) -> None:
        before = self.state.delivery.uncertain_counts()
        self.assertEqual(before["unknown_delivery"], 1)
        self.assertEqual(before["outstanding_delivery_holds"], 1)
        self.enable()
        after = self.state.delivery.uncertain_counts()
        self.assertEqual(after["unknown_delivery"], 1)
        self.assertEqual(after["outstanding_delivery_holds"], 0)
        self.assertEqual(after["released_delivery_holds"], 1)
        self.assertEqual(after["standing_policy_unknown_finals"], 1)

    def test_a_local_writer_still_holds_the_topic(self) -> None:
        self.enable()
        with self.db:
            self.db.execute(
                "UPDATE agent_sessions SET writer_mode='local' WHERE session_id=?",
                (self.job.session_id,),
            )
        with self.assertRaises(StateError):
            LaneState(self.db)._require_topic_execution_idle_locked(self.topic_id)

    def test_setter_validates_the_topic_and_is_idempotent(self) -> None:
        with self.assertRaises(StateError):
            self.state.set_topic_delivery_policy(987654, enabled=True)
        self.assertIsNone(self.state.set_topic_delivery_policy(self.topic_id, enabled=False))
        self.assertEqual(
            self.db.execute("SELECT COUNT(*) FROM topic_delivery_policy_changes").fetchone()[0], 0
        )
        first, second = self.enable(), self.enable()
        assert first is not None and second is not None
        self.assertEqual((first.topic_id, first.enabled), (second.topic_id, second.enabled))
        count = self.db.execute("SELECT COUNT(*) FROM topic_delivery_policies").fetchone()[0]
        self.assertEqual(count, 1)

    def test_cli_previews_by_default_and_applies_only_when_asked(self) -> None:
        topic = self.state.get_topic(self.topic_id)
        arguments = [
            "delivery-policy",
            str(self.fixture.fixture.config.state_path),
            "--chat-id",
            str(topic.chat_id),
            "--thread-id",
            str(topic.thread_id),
        ]
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(main(arguments), 0)
        result = json.loads(output.getvalue())
        self.assertFalse(result["enabled"])
        self.assertFalse(result["automatic_resend"])
        self.assertIsNone(self.state.topic_delivery_policy(self.topic_id))
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(main([*arguments, "--enable"]), 2)
        self.assertIsNone(self.state.topic_delivery_policy(self.topic_id))
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(main([*arguments, "--enable", "--apply"]), 0)
        result = json.loads(output.getvalue())
        self.assertTrue(result["enabled"])
        self.assertFalse(result["productive_replay_authorized"])
        self.assertEqual(self.state.get_telegram_outbox_for_job(self.job.job_id).status, "unknown")
        policy = self.state.topic_delivery_policy(self.topic_id)
        assert policy is not None and policy.enabled


if __name__ == "__main__":
    unittest.main()
