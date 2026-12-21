"""Exercise a real queued Hub request, publication, socket, and the owner callback."""

from __future__ import annotations

import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from dataclasses import replace
from datetime import UTC, datetime
from threading import Event
from typing import Any, cast
from unittest.mock import Mock, patch

from hermes_codex_router import _build_info
from hermes_codex_router.attended_install import endpoint
from hermes_codex_router.hub_config import InstallRoute
from hermes_codex_router.install_card import InstallOffer
from hermes_codex_router.unix_listener_custody import process_identity
from scripts import hub_attended as subject
from scripts import hub_deploy
from scripts.hub_install_request import current_request, publish
from tests.test_topic_panel_controller import (
    CHAT,
    HUB_BOT_ID,
    HubPanelControllerCase,
    message_update,
    press,
)


class InstallListenerTests(HubPanelControllerCase):
    def setUp(self) -> None:
        super().setUp()
        self.service.config = self.config = replace(
            self.config,
            source_path=self.config.registry_path,
            attended_install=InstallRoute(42, "project", CHAT, None),
        )
        self.service._publishes_controller_health = True
        self.now = int(time.time())
        self.offer = InstallOffer("v1.2.58", "a" * 40, "b" * 40, "c" * 64, self.now - 2)
        self.peer = process_identity(os.getpid())
        self.sent = Event()
        self.ready = Event()
        self.withdraw = Event()
        self.published: dict[str, Any] = {}
        self.api = Mock()
        self.api.call.side_effect = self.call
        setattr(self.telegram, "call", self.call)
        self.enterContext(
            patch.multiple(_build_info, PACKAGE_VERSION="1.2.57", GIT_SHA="a" * 40, CLEAN_TREE=True)
        )
        self.path = endpoint(self.config.state_path)
        self.path.parent.mkdir(mode=0o700)
        self.arm = Mock()
        self.recheck = Mock()

    def queue(self, thread: int = 7) -> None:
        raw = message_update(10, "prepare the installation")
        self.source = cast(dict[str, Any], raw["message"])
        self.source["chat"]["is_forum"] = True
        if thread == 1:
            self.source.pop("message_thread_id")
            self.source.pop("is_topic_message")
        self.assertTrue(self.handle(raw))
        job = self.state.lease_provider_job("codex", "worker")
        assert job and job.lease_token
        self.state.mark_provider_job_executing(job.job_id, job.lease_token)
        now = datetime.now(UTC)
        self.state.upsert_runtime_health(
            component="provider_worker",
            instance_id="worker",
            pid=os.getpid(),
            process_start_marker="instance",
            started_at=now,
            heartbeat_at=now,
            runtime="codex",
            agent_id="codex",
            activity_state="executing",
            active_job_id=job.job_id,
            active_lease_expires_at=datetime.fromisoformat(job.lease_expires_at or ""),
        )

    def call(self, method: str, **kw: Any) -> Any:
        if method in ("answerCallbackQuery", "editMessageReplyMarkup"):
            return True
        receipt = {
            "from": {"id": HUB_BOT_ID, "is_bot": True},
            "chat": self.source["chat"],
            "date": self.now,
            "text": kw["text"],
            "message_id": 500,
        }
        if "message_thread_id" in kw:
            receipt.update(message_thread_id=kw["message_thread_id"], is_topic_message=True)
        if "reply_markup" in kw:
            self.assertEqual(
                json.loads(kw["reply_parameters"]),
                {"message_id": 10, "allow_sending_without_reply": False},
            )
            receipt.update(
                reply_markup=json.loads(kw["reply_markup"]),
                message_id=100,
                reply_to_message=self.source,
            )
            self.published = receipt
            self.sent.set()
        return receipt

    def listen(self) -> bool:
        return subject.prepare_and_listen(
            self.config,
            self.api,
            qualify=lambda: (self.path.parent, self.offer, None),
            identify=lambda: self.peer,
            arm=self.arm,
            recheck=self.recheck,
            published=self.ready.set,
            withdrawn=self.withdraw.is_set,
        )

    def exercise(self, thread: int) -> None:
        self.queue(thread)
        with (
            patch.object(subject, "check_plan"),
            ThreadPoolExecutor(max_workers=1) as pool,
            ExitStack() as cleanup,
        ):
            cleanup.callback(self.withdraw.set)
            pending = pool.submit(self.listen)
            if not self.ready.wait(2):
                self.fail(str(pending.result(timeout=1)))
            key = self.published["reply_markup"]["inline_keyboard"][0][0]
            self.assertIn(self.offer.tag, key["text"])
            self.assertLessEqual(len(key["callback_data"].encode()), 64)
            update = cast(dict[str, Any], press("only-once", key["callback_data"], message_id=100))
            update["callback_query"]["message"] = self.published
            self.assertTrue(self.handle(update))
            self.assertTrue(pending.result(timeout=5))
            self.assertFalse(self.handle(update))
        self.assertFalse(self.path.exists())
        self.arm.assert_called_once()
        admitted = self.arm.call_args.args[1]
        self.assertEqual((admitted.route.telegram_thread_id, admitted.request_id), (thread, 10))
        self.assertEqual(self.jobs(), 1)

    def test_owner_can_wait_weeks_after_publication_without_holding_the_job(self) -> None:
        self.queue()
        with (
            patch.object(subject, "check_plan") as check,
            patch("time.time", return_value=self.now) as wall,
            ThreadPoolExecutor(max_workers=1) as pool,
        ):
            pending = pool.submit(self.listen)
            try:
                self.assertTrue(self.ready.wait(2))
                self.assertFalse(pending.done())
                self.assertNotIn("секунд", self.published["text"])
                self.db.execute("DELETE FROM runtime_health")
                self.db.execute(
                    "UPDATE provider_jobs SET status='completed',lease_owner=NULL,"
                    "lease_token=NULL,lease_expires_at=NULL"
                )
                self.db.commit()
                wall.return_value += 21 * 86400
                key = self.published["reply_markup"]["inline_keyboard"][0][0]
                update = cast(dict[str, Any], press("late", key["callback_data"], message_id=100))
                update["callback_query"]["message"] = self.published
                self.assertTrue(self.handle(update))
                self.assertTrue(pending.result(timeout=5))
            finally:
                self.withdraw.set()
        self.arm.assert_called_once()
        self.recheck.assert_called_once_with(self.offer)
        self.assertEqual(check.call_count, 3)
        self.assertFalse(self.path.exists())

    def test_new_release_before_submission_cannot_replace_the_button_target(self) -> None:
        self.recheck.side_effect = hub_deploy.Refused("newest release changed")
        with self.assertRaisesRegex(hub_deploy.Refused, "release changed"):
            self.exercise(7)
        self.recheck.assert_called_once_with(self.offer)
        self.arm.assert_not_called()
        self.assertFalse(self.path.exists())

    def test_failed_release_lookup_refuses_before_the_launcher(self) -> None:
        self.recheck.side_effect = TimeoutError("internal detail")
        with self.assertRaisesRegex(hub_deploy.Refused, "before submission"):
            self.exercise(7)
        self.arm.assert_not_called()

    def test_withdrawal_after_admission_is_an_explicit_refusal(self) -> None:
        receive = subject.receive_install

        def withdraw(*args: Any) -> Any:
            result = receive(*args)
            self.withdraw.set()
            return result

        with (
            patch.object(subject, "receive_install", side_effect=withdraw),
            self.assertRaisesRegex(hub_deploy.Refused, "withdrawn"),
        ):
            self.exercise(7)
        self.recheck.assert_not_called()
        self.arm.assert_not_called()

    def test_withdrawal_during_recheck_refuses_submission(self) -> None:
        self.recheck.side_effect = lambda offer: self.withdraw.set()
        with self.assertRaisesRegex(hub_deploy.Refused, "withdrawn"):
            self.exercise(7)
        self.arm.assert_not_called()

    def test_suspended_machine_cannot_later_submit_an_old_press(self) -> None:
        with patch.object(subject, "time", wraps=time) as clock:
            clock.clock_gettime.side_effect = [100, 3600]
            with self.assertRaisesRegex(hub_deploy.Refused, "stalled"):
                self.exercise(7)
        self.arm.assert_not_called()

    def test_supervisor_withdrawal_retires_the_offer(self) -> None:
        self.queue()
        with patch.object(subject, "check_plan"), ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(self.listen)
            try:
                self.assertTrue(self.ready.wait(2))
            finally:
                self.withdraw.set()
            self.assertFalse(pending.result(timeout=3))
        self.arm.assert_not_called()
        self.assertFalse(self.path.exists())
        self.assertEqual(self.api.call.call_args.args[0], "editMessageReplyMarkup")

    def test_request_topic(self) -> None:
        self.exercise(7)

    def test_general_requires_real_forum_reply(self) -> None:
        self.exercise(1)

    def test_missing_job_stale_worker_and_exact_ceiling(self) -> None:
        with self.assertRaises(hub_deploy.Refused):
            current_request(self.config)
        self.queue()
        with self.assertRaises(hub_deploy.Refused):
            current_request(
                replace(self.config, attended_install=InstallRoute(42, "project", CHAT, 8))
            )
        self.db.execute("UPDATE runtime_health SET heartbeat_at='2001-01-01T00:00:00+00:00'")
        self.db.commit()
        with self.assertRaises(hub_deploy.Refused):
            current_request(self.config)

    def test_handoff_from_delivered_bot_message_refuses_before_qualification(self) -> None:
        self.queue()
        self.db.execute(
            """INSERT INTO telegram_outbox
                (outbox_id,job_id,sender_agent_id,chat_id,thread_id,telegram_html,status,
                 available_at,telegram_message_id,created_at,updated_at,delivered_at)
               SELECT 'example-bot-answer',job_id,agent_id,chat_id,7,'Example','delivered',
                      created_at,message_id,created_at,updated_at,updated_at FROM provider_jobs"""
        )
        self.db.commit()
        with self.assertRaisesRegex(hub_deploy.Refused, "original owner message"):
            current_request(self.config)
        self.api.call.assert_not_called()

    def test_wrong_original_author_and_unconfirmed_publication(self) -> None:
        self.queue()
        request = current_request(self.config)
        self.source["from"]["id"] = 77
        with self.assertRaises(hub_deploy.Refused):
            publish(self.config, self.api, request, self.offer)
        self.api.call.side_effect = None
        self.api.call.return_value = {}
        with self.assertRaises(hub_deploy.Refused):
            publish(self.config, self.api, request, self.offer)
        self.arm.assert_not_called()

    def test_unowned_socket_never_replaced(self) -> None:
        self.queue()
        self.path.write_text("occupied")
        with patch.object(subject, "check_plan"), self.assertRaises(OSError):
            self.listen()
        self.assertEqual(self.path.read_text(), "occupied")
        self.api.call.assert_not_called()

    def test_changed_ownership_during_preparation_refuses_before_send(self) -> None:
        self.queue()

        def qualify():
            self.db.execute("UPDATE runtime_health SET process_start_marker='replacement'")
            self.db.commit()
            return self.path.parent, self.offer, None

        with (
            patch.object(subject, "check_plan"),
            self.assertRaisesRegex(hub_deploy.Refused, "request changed"),
        ):
            subject.prepare_and_listen(
                self.config,
                self.api,
                qualify=qualify,
                identify=lambda: self.peer,
                arm=self.arm,
                recheck=self.recheck,
                published=self.ready.set,
                withdrawn=self.withdraw.is_set,
            )
        self.api.call.assert_not_called()
        self.assertFalse(self.path.exists())

    def test_concurrent_preparation_never_publishes(self) -> None:
        self.queue()
        with hub_deploy._lock({"ops_dir": str(self.path.parent)}, name="prepare.lock"):
            with self.assertRaises(BlockingIOError):
                self.listen()
        self.api.call.assert_not_called()

    def test_two_worker_claims_never_choose_a_destination(self) -> None:
        self.queue()
        worker = self.state.get_runtime_health("provider_worker", "worker")
        assert worker and worker.active_job_id
        now = datetime.now(UTC)
        self.state.upsert_runtime_health(
            component="provider_worker",
            instance_id="second",
            pid=os.getpid(),
            process_start_marker="another",
            started_at=now,
            heartbeat_at=now,
            runtime="codex",
            agent_id="codex",
            activity_state="executing",
            active_job_id=worker.active_job_id,
            active_lease_expires_at=now,
        )
        with self.assertRaisesRegex(hub_deploy.Refused, "exactly one"):
            current_request(self.config)

    def test_keyboard_cleanup_failure_cannot_mask_submission(self) -> None:
        def fail_cleanup(method: str, **kw: Any) -> Any:
            if method == "editMessageReplyMarkup":
                raise ValueError("unexpected response")
            return self.call(method, **kw)

        self.api.call.side_effect = fail_cleanup
        with self.assertLogs(subject.__name__, level="WARNING") as captured:
            self.exercise(7)
        self.assertNotIn("unexpected response", str(captured.output))

    def test_missing_or_mismatched_reply_refuses(self) -> None:
        self.queue()
        request = current_request(self.config)
        for wrong in (None, dict(self.source, message_id=99)):

            def amended(method: str, **kw: Any) -> Any:
                return dict(self.call(method, **kw), reply_to_message=wrong)

            self.api.call.side_effect = amended
            with self.assertRaisesRegex(hub_deploy.Refused, "original owner"):
                publish(self.config, self.api, request, self.offer)

    def test_controller_change_after_publication_stops_listener(self) -> None:
        self.queue()
        with (
            patch.object(subject, "check_plan"),
            patch.object(
                subject,
                "process_identity",
                return_value=replace(self.peer, start_ticks=self.peer.start_ticks + 1),
            ),
        ):
            self.assertFalse(self.listen())
        self.assertTrue(self.sent.is_set())
        self.arm.assert_not_called()
        self.assertFalse(self.path.exists())

    def test_wrong_bot_token_refuses_before_preparation(self) -> None:
        from scripts import hub_attended_prepare as prep

        with (
            patch.object(
                prep.deploy,
                "load_installation",
                return_value={
                    "hub_config": str(self.config.source_path),
                    "state_db": str(self.config.state_path),
                },
            ),
            patch.object(prep, "load_controller_config", return_value=self.config),
            patch.object(prep, "read_telegram_token", return_value="654321:fixture"),
            patch.object(prep, "prepare_and_listen") as listener,
            self.assertRaisesRegex(hub_deploy.Refused, "bot token"),
        ):
            prep.prepare(self.config.registry_path, Mock())
        listener.assert_not_called()
