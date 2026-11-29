import json
import tempfile
import unittest
import zlib
from datetime import UTC, datetime, timedelta
from pathlib import Path

from hermes_codex_router.private_turn_widget_view import (
    WIDGET_HTML,
    private_widget_caption,
    private_widget_data,
)
from hermes_codex_router.state import HubState

CHAT = -1001234567890
PROJECT = "example-project"
ANSWER = "Отчёт по испытаниям готов."


class PrivateTurnWidgetViewTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.state = HubState.open(self.root / "state.db", codex_permission_profile=None)
        self.addCleanup(self.state.close)
        self.db = self.state._connection
        self.now = datetime.now(UTC)
        self.names = {"codex": "Codex"}

    def job(self, thread=7, *, chat=CHAT, project=PROJECT, status="completed"):
        self.db.commit()
        topic = self.state.observe_topic(
            project_id=project,
            chat_id=chat,
            thread_id=thread,
            title="Fictional",
            execution_root=self.root,
        )
        session = self.state.activate_agent(topic.topic_id, "codex", "example-model", "high")
        message = self.db.execute("SELECT count(*) + 41 FROM provider_jobs").fetchone()[0]
        job, _ = self.state.enqueue_provider_job(
            idempotency_key=f"example:{message}",
            chat_id=chat,
            message_id=message,
            topic_id=topic.topic_id,
            agent_id="codex",
            session_id=session.session_id,
            session_generation=session.generation,
            model="example-model",
            effort="high",
            payload_text="SENSITIVE USER REQUEST",
        )
        if status == "executing":
            lease = self.state.lease_provider_job("codex", "example-worker")
            assert lease is not None and lease.lease_token is not None
            self.state.mark_provider_job_executing(job.job_id, lease.lease_token)
        else:
            self.db.execute(
                "UPDATE provider_jobs SET status=? WHERE job_id=?", (status, job.job_id)
            )
        return job

    def outbox(self, job, status="delivered", purpose="provider_result", text=ANSWER):
        at = self.now.isoformat()
        delivered_at = at if status == "delivered" else None
        self.db.execute(
            """INSERT INTO telegram_outbox
               (outbox_id,job_id,sender_agent_id,chat_id,thread_id,telegram_html,status,
                available_at,created_at,updated_at,telegram_message_id,delivered_at,purpose)
               SELECT ?,?,j.agent_id,j.chat_id,t.thread_id,?,?,?,?,?,?,?,?
               FROM provider_jobs j JOIN topics t USING(topic_id) WHERE j.job_id=?""",
            (
                job.job_id,
                job.job_id,
                text,
                status,
                at,
                at,
                at,
                72 if delivered_at else None,
                delivered_at,
                purpose,
                job.job_id,
            ),
        )
        self.db.execute(
            """INSERT INTO telegram_outbox_parts(outbox_id,part_index,telegram_html,
               telegram_message_id,delivered_at,receipt_validation_version) VALUES (?,1,?,?,?,?)""",
            (job.job_id, text, 71 if delivered_at else None, delivered_at, int(bool(delivered_at))),
        )

    def data(self, **kwargs):
        return private_widget_data(
            self.db,
            project_id=PROJECT,
            chat_id=CHAT,
            agent_names=self.names,
            now=kwargs.get("now", self.now),
        )

    def test_delivered_summary_links_to_first_answer_part_and_counts_only_receipted_files(self):
        job = self.job()
        self.outbox(job)
        self.db.execute(
            """INSERT INTO telegram_outbox_parts
               (outbox_id,part_index,part_type,telegram_html,telegram_message_id,
                delivered_at,receipt_validation_version,file_path,file_name,file_size,file_sha256)
               VALUES (?,2,'document','report',72,?,1,'example/report.txt','report.txt',12,?)""",
            (job.job_id, self.now.isoformat(), "a" * 64),
        )
        data = self.data()
        self.assertIn(ANSWER, data)
        self.assertIn("Файлов: 1", data)
        self.assertIn("https://t.me/c/1234567890/7/71", data)
        self.assertIn("Открыть результат", data)
        self.assertNotIn("report.txt", data)
        self.assertIn(ANSWER, private_widget_caption(data))
        self.assertNotIn("https:", private_widget_caption(data))

    def test_unconfirmed_answer_never_exposes_body_or_reports_delivery(self):
        job = self.job(status="result_ready")
        self.outbox(job, status="pending")
        data = self.data()
        self.assertNotIn(ANSWER, data)
        self.assertIn("доставка не подтверждена", data)
        self.assertNotIn("Открыть результат", data)

    def test_current_work_precedes_old_results_even_after_newer_topic_is_observed(self):
        self.job(status="executing")
        self.outbox(self.job(8))
        before = self.db.total_changes
        data = self.data()
        self.assertIn("Агент работает", data)
        self.assertIn("Codex", data)
        self.assertIn("https://t.me/c/1234567890/7", data)
        self.assertNotIn(ANSWER, data)
        self.assertNotIn("SENSITIVE", data)
        self.assertEqual(before, self.db.total_changes)
        self.assertEqual(data, self.data(now=self.now + timedelta(minutes=2)))

    def test_local_writer_link_points_to_the_session_owning_the_shared_root(self):
        first = self.job(thread=7)
        self.job(thread=8)
        self.db.execute(
            "UPDATE agent_sessions SET writer_mode='local' WHERE session_id=?", (first.session_id,)
        )
        card = json.loads(self.data())
        self.assertEqual(card["status"], "Работа в локальном терминале")
        self.assertEqual(card["url"], "https://t.me/c/1234567890/7")

    def test_recent_final_receipt_wins_over_a_later_started_finished_topic(self):
        first = self.job(thread=7)
        self.job(thread=8, status="cancelled")
        self.now += timedelta(minutes=20)
        self.outbox(first)
        card = json.loads(self.data())
        self.assertEqual(card["label"], "Открыть результат")
        self.assertEqual(card["url"], "https://t.me/c/1234567890/7/71")

    def test_uncertain_job_links_only_to_delivered_exact_decision_prompt(self):
        job = self.job(status="indeterminate")
        self.outbox(job, purpose="execution_notice", text="[[hub-uncertain:v1:aaaaaaaaaaaaaaaa]]")
        data = self.data()
        self.assertIn("Исход не подтверждён", data)
        self.assertIn("К запросу", data)
        self.assertIn("https://t.me/c/1234567890/7/71", data)

    def test_closed_uncertainty_supersedes_older_answer_without_requesting_another_decision(self):
        self.outbox(self.job())
        job = self.job(status="indeterminate")
        self.db.execute(
            "INSERT INTO provider_job_resolutions(job_id,resolution,resolved_at) VALUES (?,?,?)",
            (job.job_id, "acknowledged", self.now.isoformat()),
        )
        data = self.data()
        self.assertIn("Исход не подтверждён", data)
        self.assertNotIn("К запросу", data)
        self.assertNotIn(ANSWER, data)

    def test_queued_request_held_after_blocker_closed_does_not_show_idle(self):
        cause = self.job(status="cancelled")
        job = self.job(status="queued")
        self.db.execute(
            "INSERT INTO provider_job_holds(job_id,cause_job_id,held_at,decision) "
            "VALUES(?,?,?,'pending')",
            (job.job_id, cause.job_id, self.now.isoformat()),
        )
        self.assertIn("Запрос на паузе", self.data())

    def test_isolates_registered_project_and_group(self):
        self.outbox(self.job(project="other-project"))
        self.job(chat=-1002222222222, status="executing")
        data = self.data()
        self.assertNotIn(ANSWER, data)
        self.assertNotIn("Codex", data)
        self.assertNotIn("Открыть результат", data)

    def test_technical_material_is_not_copied_into_card_or_caption(self):
        job = self.job()
        self.outbox(job, text="Пароль от стенда example-pass.\nДальше — результат.")
        self.assertNotIn("example-pass", self.data())
        self.assertIn("Открыть результат", self.data())

    def test_html_and_chat_state_fit_telegram_limits_and_do_not_treat_text_as_markup(self):
        self.job(status="executing")
        self.names["codex"] = "🟣" * 1500
        data = self.data()
        self.assertIsInstance(json.loads(data), dict)
        self.assertLessEqual(len(data.encode()), 1024)
        self.assertLessEqual(len(zlib.compress(WIDGET_HTML.encode(), 9)), 4096)
        self.assertIn("chatDataChanged", WIDGET_HTML)
        self.assertNotIn("innerHTML", WIDGET_HTML)
