"""Real Controller and local one-shot receiver. No Telegram or service effects."""

from __future__ import annotations

import io
import json
import multiprocessing
import os
import socket
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from dataclasses import replace
from pathlib import Path
from typing import Any, cast
from unittest.mock import Mock, patch

from hermes_codex_router import _build_info
from hermes_codex_router.attended_install import endpoint, receive_install
from hermes_codex_router.hub_config import InstallRoute
from hermes_codex_router.install_card import InstallCard, InstallOffer, LiveCard
from hermes_codex_router.telegram import TelegramError, _InternalSyntheticTopicUpdate
from hermes_codex_router.unix_listener_custody import process_identity
from tests.test_topic_panel_controller import (
    ACTOR,
    CHAT,
    HUB_BOT_ID,
    HubPanelControllerCase,
    message_update,
    press,
)


class AttendedInstallTests(HubPanelControllerCase):
    def setUp(self) -> None:
        super().setUp()
        self.route = InstallRoute(42, "project", CHAT, 7)
        self.service.config = replace(self.config, attended_install=self.route)
        self.now = int(time.time())
        self.offer = InstallOffer("v1.2.58", "a" * 40, "b" * 40, "c" * 64, self.now - 1)
        self.live = LiveCard(
            self.route,
            self.offer,
            HUB_BOT_ID,
            InstallCard(5, 100, self.now, "1" * 32),
        )
        self.peer = process_identity(os.getpid())
        self.endpoint = endpoint(self.config.state_path)
        self.endpoint.parent.mkdir(mode=0o700)
        self.listener = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        self.addCleanup(self.listener.close)
        self.listener.bind(str(self.endpoint))
        self.listener.listen(2)
        self.listener.settimeout(2)
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.addCleanup(self.pool.shutdown)
        self.receipt: dict[str, Any] = {
            "message_id": 500,
            "is_topic_message": True,
            "message_thread_id": 7,
            "chat": {"id": CHAT, "type": "supergroup"},
            "from": {"id": HUB_BOT_ID, "is_bot": True},
        }
        self.send = Mock(side_effect=lambda method, **kw: {**self.receipt, "text": kw["text"]})
        self.answer = Mock(return_value=True)

        def telegram_call(method: str, **kw: Any) -> Any:
            if method == "answerCallbackQuery":
                return self.answer(**kw)
            return self.send(method, **kw)

        setattr(self.telegram, "call", telegram_call)
        self.enterContext(
            patch.multiple(_build_info, PACKAGE_VERSION="1.2.57", GIT_SHA="a" * 40, CLEAN_TREE=True)
        )

    def update(self, n: int = 1, text: str = "Ставь .58", **kw: Any) -> dict[str, object]:
        return message_update(n, text, date=self.now, **kw)

    def button(self, n: int = 1, **changes: Any) -> dict[str, Any]:
        raw = cast(dict[str, Any], press(str(n), self.live.token, message_id=100, **changes))
        raw["update_id"] = n
        msg = raw["callback_query"]["message"]
        msg.update(text=self.live.text, reply_markup=self.live.markup, date=self.now)
        return raw

    def listen(self) -> Any:
        with self.listener.accept()[0] as conn:
            return receive_install(conn, self.service.config, self.peer, self.live)

    def exchange(self, update: dict[str, object]) -> Any:
        pending = self.pool.submit(self.listen)
        self.assertTrue(self.handle(update))
        self.assertEqual(self.jobs(), 0)
        return pending.result(timeout=4)

    def test_retired_text_never_arms(self) -> None:
        for n, text in enumerate(("Ставь .58", "/install v1.2.58"), 1):
            self.assertTrue(self.handle(self.update(n, text)))
        self.assertEqual((self.jobs(), self.send.call_count), (0, 0))
        self.listener.settimeout(0.02)
        with self.assertRaises(TimeoutError):
            self.listener.accept()

    def test_exact_owner_handoff_and_one_use(self) -> None:
        update = self.button()
        result = self.exchange(update)
        self.assertEqual(result.offer, self.offer)
        self.assertEqual((result.update_id, result.message_id, result.receipt_id), (1, 100, 500))
        self.assertEqual(result.route, self.route)
        self.assertEqual(result.callback_id, "1")
        self.assertFalse(self.handle(update))
        self.assertIsNone(self.exchange(self.button(2)))
        self.assertEqual(self.send.call_count, 1)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM agent_sessions").fetchone()[0], 0)

    def test_wrong_author_origin_or_inaccessible_never_opens_socket(self) -> None:
        for n, changes in enumerate(
            (
                dict(date=0),
                dict(forward_origin={}),
                dict(is_topic_message=False),
                dict(message_thread_id=8),
                dict(via_bot={}),
                dict(edit_date=self.now),
            ),
            1,
        ):
            update = self.button(n)
            update["callback_query"]["message"].update(changes)
            self.handle(update)
        self.handle(self.button(8, sender_id=ACTOR))
        self.handle(self.button(9, author_id=HUB_BOT_ID + 1))
        self.handle(_InternalSyntheticTopicUpdate(self.button(10)))
        self.service.ingress_identity = "codex"
        self.handle(self.button(11))
        self.service.ingress_identity = "hub"
        self.service.config = self.config
        self.handle(self.button(12))
        self.assertEqual((self.jobs(), self.send.call_count), (0, 0))
        self.listener.settimeout(0.02)
        with self.assertRaises(TimeoutError):
            self.listener.accept()

    def test_copied_card_tampered_data_and_misleading_button(self) -> None:
        for n, changes in enumerate(
            (dict(message_id=101), dict(text="other"), dict(reply_markup={})), 1
        ):
            raw = self.button(n)
            raw["callback_query"]["message"].update(changes)
            self.assertIsNone(self.exchange(raw))
        raw = self.button(4)
        raw["callback_query"]["data"] = "hi:" + "0" * 40
        self.assertIsNone(self.exchange(raw))
        raw = self.button(5)
        self.live = replace(self.live, offer=replace(self.offer, plan_sha256="e" * 64))
        self.assertIsNone(self.exchange(raw))
        self.assertEqual(self.send.call_count, 0)

    def test_request_topics_never_follow_a_copied_card(self) -> None:
        self.service.config = replace(
            self.config, attended_install=replace(self.route, telegram_thread_id=None)
        )
        raw = self.button()
        raw["callback_query"]["message"]["message_thread_id"] = 8
        self.assertIsNone(self.exchange(raw))
        self.assertEqual(self.send.call_count, 0)

    def test_other_controller_incarnation_refused(self) -> None:
        self.peer = replace(self.peer, start_ticks=self.peer.start_ticks + 1)
        self.assertIsNone(self.exchange(self.button()))

    def test_controller_must_be_clean_and_target_newer(self) -> None:
        for n, fields in enumerate(
            (dict(CLEAN_TREE=False), dict(GIT_SHA="b" * 40), dict(PACKAGE_VERSION="1.2.58")), 1
        ):
            with patch.multiple(_build_info, **cast(dict[str, Any], fields)):
                self.assertIsNone(self.exchange(self.button(n)))
        self.assertEqual(self.send.call_count, 0)

    def test_future_card_or_qualification_refused(self) -> None:
        live = self.live
        self.live = replace(live, card=replace(live.card, issued_at=self.now + 600))
        self.assertIsNone(self.exchange(self.button()))
        self.live = replace(live, offer=replace(self.offer, ready_at=self.now + 600))
        self.assertIsNone(self.exchange(self.button(2)))
        self.answer.assert_not_called()
        self.send.assert_not_called()

    def test_unanswerable_press_has_no_authority(self) -> None:
        self.answer.side_effect = TelegramError("query is too old")
        self.assertIsNone(self.exchange(self.button()))
        self.answer.assert_called_once()
        self.assertEqual(self.answer.call_args.kwargs["callback_query_id"], "1")
        self.assertEqual(self.telegram.sent[-1][:2], (CHAT, 7))
        self.assertIn("Установка не запущена", self.telegram.sent[-1][2])
        self.send.assert_not_called()
        self.assertFalse((self.endpoint.parent / f"ack-{self.offer.plan_sha256}").exists())
        self.assertIsNone(self.exchange(self.button(2)))
        self.answer.assert_called_once()

    def test_failed_refusal_notice_never_reopens_the_attempt(self) -> None:
        self.answer.side_effect = TelegramError("expired query")
        with (
            patch.object(self.telegram, "send_html", side_effect=TelegramError("offline")),
            self.assertLogs("hermes_codex_router.controller_install", level="WARNING") as logs,
        ):
            self.assertIsNone(self.exchange(self.button()))
        self.assertNotIn("offline", str(logs.output))
        self.assertIsNone(self.exchange(self.button(2)))
        self.answer.assert_called_once()
        self.send.assert_not_called()

    def test_malformed_callback_result_is_not_confirmation(self) -> None:
        self.answer.return_value = 1
        self.assertIsNone(self.exchange(self.button()))
        self.send.assert_not_called()

    def test_stalled_exchange_after_ack_is_not_a_grant(self) -> None:
        clock = time.monotonic()

        def expire(method: str, **kwargs: Any) -> dict[str, Any]:
            nonlocal clock
            clock += 100
            return {**self.receipt, "text": kwargs["text"]}

        self.send.side_effect = expire
        with patch(
            "hermes_codex_router.attended_install.time", time=time.time, monotonic=lambda: clock
        ):
            self.assertIsNone(self.exchange(self.button()))
        self.assertTrue((self.endpoint.parent / f"plan-{self.offer.plan_sha256}").exists())

    def test_fresh_full_version_reaches_separate_process_with_real_peer_identity(self) -> None:
        # The server gets the Controller PID from an independent supervisor, not the packet.
        context = multiprocessing.get_context("fork")
        receiver, sender = context.Pipe(duplex=False)
        self.addCleanup(receiver.close)
        self.addCleanup(sender.close)

        def accept() -> None:
            sender.send((os.getpid(), self.listen()))

        process = context.Process(target=accept)
        process.start()
        try:
            self.assertTrue(self.handle(self.button()))
            self.assertTrue(receiver.poll(4))
            pid, admission = receiver.recv()
            self.assertNotEqual(os.getpid(), pid)
            self.assertEqual(admission.offer, self.offer)
            self.assertEqual(admission.route, self.route)
            self.assertEqual(self.jobs(), 0)
        finally:
            process.join(4)
            if process.is_alive():
                process.terminate()
                process.join(4)
        self.assertEqual(process.exitcode, 0)

    def test_install_does_not_steal_ordinary_prose_or_other_bot_input(self) -> None:
        from hermes_codex_router.controller_install import try_install
        from hermes_codex_router.telegram import parse_topic_message

        def not_reserved(text: str) -> None:
            raw = self.update(text=text)
            message = parse_topic_message(raw)
            assert message is not None
            self.assertIsNone(try_install(self.service, message, raw))

        not_reserved("Ставь .5 сек таймаут")
        self.service.config = self.config
        not_reserved("Ставь .58")
        self.assertTrue(self.handle(self.update(2, "/install v1.2.58")))
        self.assertIn("выключена", self.telegram.sent[-1][2])
        self.service.ingress_identity = "codex"
        not_reserved("/install v1.2.58")
        self.service.ingress_identity = "hub"
        self.service.direct_messages_only = True
        not_reserved("/install v1.2.58")
        self.assertEqual(self.send.call_count, 0)

    def test_lost_final_packet_does_not_resubmit_an_admission(self) -> None:
        from hermes_codex_router.attended_install import read_packet

        def lose_final(conn: socket.socket) -> dict[str, Any]:
            value = read_packet(conn)
            if "accepted" in value:
                raise TimeoutError
            return value

        with patch("hermes_codex_router.controller_install.read_packet", side_effect=lose_final):
            self.assertEqual(self.exchange(self.button()).offer, self.offer)
        self.assertIn("Не повторяйте", self.telegram.sent[-1][2])
        self.assertIsNone(self.exchange(self.button(2)))
        self.assertIn("попытк", self.telegram.callbacks[-1][1])
        self.assertEqual(self.send.call_count, 1)

    def test_wrong_listener_and_uid_cannot_issue_an_offer(self) -> None:
        wrong, other = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        with wrong, other:
            self.assertIsNone(receive_install(wrong, self.service.config, self.peer, self.live))
        self.peer = replace(self.peer, uid=self.peer.uid + 1)
        self.assertIsNone(self.exchange(self.button()))
        self.assertEqual(self.send.call_count, 0)

    def test_real_forward_stays_passive(self) -> None:
        self.handle(self.update(forward_origin={"type": "user"}))
        self.assertEqual((self.jobs(), self.send.call_count), (0, 0))

    def test_ambiguous_telegram_call_stops_and_preserves_fence(self) -> None:
        self.send.side_effect = TelegramError("timeout")
        self.assertIsNone(self.exchange(self.button()))
        self.assertTrue((self.endpoint.parent / f"plan-{self.offer.plan_sha256}").exists())
        self.assertFalse((self.endpoint.parent / f"ack-{self.offer.plan_sha256}").exists())
        self.assertIsNone(self.exchange(self.button(2)))
        self.assertEqual(self.send.call_count, 1)

    def test_wrong_ack_and_updated_offer_cannot_reuse_update_id(self) -> None:
        self.receipt["from"] = {"id": HUB_BOT_ID + 1, "is_bot": True}
        self.assertIsNone(self.exchange(self.button()))
        self.offer = replace(self.offer, plan_sha256="e" * 64)
        self.live = replace(self.live, offer=self.offer)
        self.receipt["from"] = {"id": HUB_BOT_ID, "is_bot": True}
        self.assertIsNone(self.exchange(dict(self.button(2), update_id=1)))
        self.assertEqual(self.send.call_count, 1)


class PreparedPlanTests(HubPanelControllerCase):
    def setUp(self) -> None:
        from scripts import hub_deploy
        from tests.test_hub_deploy import StageFixture

        super().setUp()
        self.stage = stage = StageFixture()
        stage.setUp()
        self.addCleanup(stage.doCleanups)
        self.service.config = replace(
            self.config,
            state_path=stage.db,
            source_path=stage.hub,
            attended_install=InstallRoute(42, "project", CHAT, 7),
        )
        stage.manifest.write_text(json.dumps({"hub_git_sha": stage.old_sha}))
        output = io.StringIO()
        with redirect_stdout(output):
            result = hub_deploy.main(
                ["plan", "--installation", str(stage.input), "--release", "v2.0.0"],
                runner=stage.runner,
                inspect_process=lambda *_: True,
                runtime_owner=lambda _: 0,
                python=Path("/usr/bin/python3"),
            )
        self.assertEqual(result, 0)
        self.directory = Path(json.loads(output.getvalue())["plan_dir"])
        digest = json.loads((self.directory / "plan.json").read_bytes())["sha256"]
        now = int(time.time())
        self.offer = InstallOffer("v2.0.0", stage.old_sha, stage.new_sha, digest, now - 5)

    def test_verified_plan_cannot_be_retargeted(self) -> None:
        from scripts.hub_attended import check_plan
        from scripts.hub_deploy import Refused

        check_plan(self.directory, self.offer, self.stage.db, self.stage.hub)
        for changes in (
            {"tag": "v2.0.1"},
            {"target_sha": "e" * 40},
            {"source_sha": "e" * 40},
            {"plan_sha256": "e" * 64},
        ):
            with self.subTest(changes=changes), self.assertRaises(Refused):
                check_plan(
                    self.directory, replace(self.offer, **changes), self.stage.db, self.stage.hub
                )
        with self.assertRaises(Refused):
            check_plan(self.directory, self.offer, self.stage.hub, self.stage.hub)
        self.stage.hub.write_text("{}")
        with self.assertRaises(Refused):
            check_plan(self.directory, self.offer, self.stage.db, self.stage.hub)

    def test_handoff_rechecks_live_inputs_and_never_retries_arm(self) -> None:
        from scripts.hub_attended import dispatch_prepared
        from scripts.hub_deploy import Refused

        live = LiveCard(
            InstallRoute(42, "project", CHAT, 7),
            self.offer,
            HUB_BOT_ID,
            InstallCard(5, 100, int(time.time()), "1" * 32),
        )
        cfg = self.service.config
        peer = process_identity(os.getpid())
        path = endpoint(cfg.state_path)
        path.parent.mkdir(mode=0o700)
        arm = Mock(side_effect=TimeoutError("uncertain submission"))
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        self.addCleanup(listener.close)
        listener.bind(str(path))
        listener.listen(2)
        listener.settimeout(3)

        def accept() -> bool:
            with listener.accept()[0] as conn:
                return dispatch_prepared(
                    conn,
                    config=cfg,
                    controller=peer,
                    directory=self.directory,
                    live=live,
                    arm=arm,
                    recheck=Mock(),
                    withdrawn=lambda: False,
                )

        def reply(method: str, **kw: Any) -> Any:
            if method == "answerCallbackQuery":
                return True
            return dict(
                text=kw["text"],
                message_id=500,
                is_topic_message=True,
                message_thread_id=7,
                chat=dict(id=CHAT, type="supergroup"),
                **{"from": dict(id=HUB_BOT_ID, is_bot=True)},
            )

        setattr(self.telegram, "call", reply)
        with (
            patch.multiple(
                _build_info, PACKAGE_VERSION="1.0.0", GIT_SHA=self.stage.old_sha, CLEAN_TREE=True
            ),
            ThreadPoolExecutor(max_workers=1) as pool,
        ):

            def submit(n: int) -> bool:
                pending = pool.submit(accept)
                raw = cast(dict[str, Any], press(str(n), live.token, message_id=100))
                raw["callback_query"]["message"].update(
                    text=live.text, reply_markup=live.markup, date=int(time.time())
                )
                self.assertTrue(self.handle(raw))
                return pending.result(timeout=4)

            with self.assertRaisesRegex(TimeoutError, "uncertain submission"):
                submit(1)
            self.assertFalse(submit(2))
            arm.assert_called_once()
            self.assertEqual(arm.call_args.args[1].offer, self.offer)
            self.assertEqual(self.jobs(), 0)
            self.stage.hub.write_text("{}")
            with self.assertRaises(Refused):
                submit(3)
