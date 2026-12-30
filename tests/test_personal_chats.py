from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

from hermes_codex_router.hub_config import HubConfigError, load_provider_service_config
from hermes_codex_router.outbox_sender import TelegramOutboxSender
from hermes_codex_router.project_resolution import ProjectResolutionError
from hermes_codex_router.service import ProjectHubService, QueueAcceptanceError
from hermes_codex_router.worker_execution import resolve_external_worker_target
from tests.git_fixtures import init_git_root
from tests.test_controller_identity import FakeTelegram

BOTS = {"codex": 123456, "claude": 654321}


OPENED = 1_700_000_000


class InboxTelegram(FakeTelegram):
    def call(self, method: str, **kwargs: Any) -> Any:
        assert method == "sendMessage" and kwargs["chat_id"] == 42
        assert kwargs["disable_notification"]
        return {
            "message_id": 5,
            "date": OPENED,
            "text": kwargs["text"],
            "chat": {"id": 42, "type": "private"},
            "from": {"id": int(self.token.split(":")[0]), "is_bot": True},
        }


class PersonalChatTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.path = self.base / "hub.json"
        project = self.base / "project"
        init_git_root(project)
        registry = self.base / "registry.json"
        registry.write_text(
            json.dumps(
                dict(
                    schema_version=1,
                    allowed_roots=[str(project)],
                    projects=[
                        dict(
                            project_id="example",
                            root=str(project),
                            display_name="Example",
                            topic_name="Example",
                        )
                    ],
                )
            )
        )
        self.doc: dict[str, Any] = dict(
            schema_version=1,
            owner_user_ids=[42, 43],
            registry_path=str(registry),
            state_path=str(self.base / "state.db"),
            projects=[dict(project_id="example", telegram_chat_id=-1001234567890)],
            direct_message_project_id="example",
            agents=[],
            dispatch_mode="queue",
            queue_runtime="external",
            outbox_runtime="external",
            external_worker_agent_ids=list(BOTS),
            personal_chats=[],
            hub_bot=dict(
                telegram_username="example_hub_bot", token_file=str(self.base / "hub-token")
            ),
        )
        for agent, bot in BOTS.items():
            token = self.base / f"{agent}-token"
            token.write_text(f"{bot}:example-secret")
            token.chmod(0o600)
            self.doc["agents"].append(
                dict(
                    agent_id=agent,
                    display_name=agent.title(),
                    runtime=agent,
                    telegram_username=f"example_{agent}_bot",
                    token_file=str(token),
                    default_model="sonnet" if agent == "claude" else "model",
                )
            )
            root = self.base / agent
            init_git_root(root)
            root.chmod(0o700)
            self.doc["personal_chats"].append(
                dict(
                    agent_id=agent,
                    owner_user_id=42,
                    bot_user_id=bot,
                    root=str(root),
                    device=root.stat().st_dev,
                    inode=root.stat().st_ino,
                )
            )
        self.save()

    def save(self) -> None:
        self.path.write_text(json.dumps(self.doc))

    def open_bot(self, agent: str) -> ProjectHubService:
        config = load_provider_service_config(self.path, agent)
        with patch("hermes_codex_router.service.TelegramBotApi", InboxTelegram):
            service = ProjectHubService(config, ingress_identity=agent, direct_messages_only=True)
        self.addCleanup(service.close)
        return service

    @staticmethod
    def message(number: int, text: str, owner: int = 42) -> dict[str, Any]:
        return dict(
            update_id=number,
            message=dict(
                message_id=number,
                date=OPENED + 1,
                text=text,
                chat=dict(id=owner, type="private"),
                **{"from": dict(id=owner, is_bot=False)},
            ),
        )

    @staticmethod
    def press(data: str, bot: int = 654321, query: str = "q") -> dict[str, Any]:
        return {
            "update_id": 31,
            "callback_query": {
                "id": query,
                "from": {"id": 42, "is_bot": False},
                "data": data,
                "message": {
                    "message_id": 30,
                    "date": OPENED + 1,
                    "from": {"id": bot, "is_bot": True},
                    "chat": {"id": 42, "type": "private"},
                },
            },
        }

    def test_two_bots_same_message_restart_worker_delivery(self) -> None:
        services = {agent: self.open_bot(agent) for agent in BOTS}
        for agent, service in services.items():
            self.assertTrue(service.handle_update(self.message(11, agent)))
            self.assertFalse(service.handle_update(self.message(11, agent)))
            self.assertFalse(self.open_bot(agent).handle_update(self.message(11, agent)))
        bots = {name: FakeTelegram() for name in (*BOTS, "hub")}
        sender = TelegramOutboxSender(services["codex"].config, telegram_bots=cast(Any, bots))
        self.addCleanup(sender.close)
        for agent in BOTS:
            state = sender.state
            job = state.lease_provider_job(agent, "worker")
            assert job and job.lease_token
            self.assertEqual(job.payload_text, agent)
            target = resolve_external_worker_target(sender.config, state, job)
            self.assertEqual(target.project.root, self.base / agent)
            state.mark_provider_job_executing(job.job_id, job.lease_token)
            state.commit_provider_result(
                job.job_id,
                job.lease_token,
                visible_response=agent,
                sender_agent_id=agent,
                telegram_html=agent,
            )
            self.assertTrue(sender._deliver_one(agent))
            self.assertEqual(bots[agent].sent[-1][:3], (42, 1, agent))
        self.assertEqual(bots["hub"].sent, [])

    def test_new_keeps_files_and_rejects_foreign_and_stale_buttons(self) -> None:
        service = self.open_bot("claude")
        self.assertFalse(service.handle_update(self.message(9, "private", 43)))
        service.handle_update(self.message(10, "/start"))
        telegram = cast(Any, service.telegram)
        self.assertIn("Claude", telegram.sent[-1][2])
        service.handle_update(self.message(11, "/new"))
        self.assertIn("файлы", telegram.sent[-1][2])
        markup = telegram.sent[-1][3]
        data = markup["inline_keyboard"][0][0]["callback_data"]
        draft = self.base / "claude" / "draft"
        draft.write_text("yesterday")
        self.assertFalse(service.handle_update(self.press(data, 123456)))
        self.assertTrue(service.handle_update(self.press(data)))
        service.handle_update(self.press(data, query="stale"))
        service.handle_update(self.message(12, "today"))
        job = service.state.lease_provider_job("claude", "worker")
        assert job
        self.assertEqual(job.session_generation, 2)
        self.assertEqual(job.payload_text, "today")
        self.assertEqual(draft.read_text(), "yesterday")

    def test_swapped_directory_fails_at_ingress_and_lease(self) -> None:
        service = self.open_bot("claude")
        self.assertTrue(service.handle_update(self.message(10, "before")))
        root = self.base / "claude"
        root.rename(self.base / "old")
        init_git_root(root)
        root.chmod(0o700)
        service.handle_update(self.message(11, "after"))
        self.assertIn("папк", cast(Any, service.telegram).sent[-1][2].lower())
        job = service.state.lease_provider_job("claude", "worker")
        assert job
        with self.assertRaises(ProjectResolutionError):
            resolve_external_worker_target(service.config, service.state, job)
        self.assertEqual(len(service.state.provider_jobs_for_topic(job.topic_id)), 1)

    def test_ambiguous_mapping_is_rejected(self) -> None:
        self.doc["personal_chats"].append(self.doc["personal_chats"][0])
        self.save()
        with self.assertRaises(HubConfigError):
            load_provider_service_config(self.path, "codex")

    def test_private_worker_and_model_buttons(self) -> None:
        from hermes_codex_router.external_worker import ExternalQueueWorker
        from tests.test_external_worker import Adapter

        service = self.open_bot("claude")
        telegram = cast(Any, service.telegram)
        service.handle_update(self.message(9, "/model"))
        first = telegram.sent[-1][3]["inline_keyboard"][0][0]["callback_data"]
        self.assertTrue(first.startswith("choose:claude:"))
        self.assertTrue(service.handle_update(self.press(first)))
        use = telegram.sent[-1][3]["inline_keyboard"][0][0]["callback_data"]
        self.assertTrue(use.startswith("use:claude:"))
        self.assertTrue(service.handle_update(self.press(use, query="use")))
        self.assertFalse(service.handle_update(self.press("agent:codex", query="switch")))
        self.assertTrue(service.handle_update(self.message(11, "one")))
        adapter = Adapter("claude")
        worker = ExternalQueueWorker(service.config, "claude", adapter=cast(Any, adapter))
        self.addCleanup(worker.close)
        self.assertTrue(worker.run_cycle())
        self.assertEqual(adapter.last_cwd, self.base / "claude")
        self.assertIn("CURRENT USER TURN:\none", adapter.last_prompt)
        self.assertFalse(worker.run_cycle())
        self.assertEqual(adapter.calls, 1)

    def test_attachment_and_stop_stay_in_their_chat(self) -> None:
        from tests.test_inbound_materials import InboundRecordingBot

        services = {agent: self.open_bot(agent) for agent in BOTS}
        for name, service in services.items():
            bot = InboundRecordingBot({"file": name.encode()})
            with patch.object(service.telegram, "download_file", bot.download_file, create=True):
                msg = self.message(21, "read")
                msg["message"]["document"] = dict(
                    file_id="file",
                    file_unique_id="same",
                    file_name="note.txt",
                    mime_type="text/plain",
                    file_size=len(name),
                )
                self.assertTrue(service.handle_update(msg))
                self.assertEqual(bot.downloads, ["file"])
        (self.base / "claude").rename(self.base / "removed")
        self.assertTrue(services["claude"].handle_update(self.message(22, "стоп")))
        state = services["codex"].state
        self.assertIsNone(state.lease_provider_job("claude", "worker"))
        job = state.lease_provider_job("codex", "worker")
        assert job
        materials = state.incoming_materials_for_job(job.job_id)
        self.assertEqual(len(materials), 1)
        assert materials[0].storage_path
        self.assertEqual(Path(materials[0].storage_path).read_text(), "codex")

    def test_wrong_bot_token_not_used(self) -> None:
        (self.base / "claude-token").write_text("123456:example-secret")
        with self.assertRaisesRegex(ValueError, "identity mismatch"):
            self.open_bot("claude")

    def test_local_preparation_creates_only_new_private_roots(self) -> None:
        from hermes_codex_router.prepare_personal_chat import prepare

        self.doc.pop("personal_chats")
        self.save()
        config = load_provider_service_config(self.path, "claude")
        with patch.object(Path, "home", return_value=self.base):
            chat = prepare(config, "claude", 42)
            self.assertEqual(chat.root, self.base / "Chats" / "Claude")
            self.assertTrue((chat.root / ".git").is_dir())
            self.assertEqual(chat.root.stat().st_mode & 0o077, 0)
            with self.assertRaises(FileExistsError):
                prepare(config, "claude", 42)
        self.assertNotIn("personal_chats", json.loads(self.path.read_text()))

    def add_external_bot(self, name: str, number: int) -> Path:
        root = self.base / name
        init_git_root(root)
        root.chmod(0o700)
        token = self.base / f"{name}-token"
        token.write_text(f"{555000 + number}:example-secret")
        token.chmod(0o600)
        self.doc["agents"].append(
            dict(
                agent_id=name,
                runtime=name,
                display_name=name,
                telegram_username=f"example_{name}_bot",
                token_file=str(token),
            )
        )
        self.doc["external_worker_agent_ids"].append(name)
        self.doc["personal_chats"].append(
            dict(
                agent_id=name,
                owner_user_id=42,
                bot_user_id=555000 + number,
                root=str(root),
                device=root.stat().st_dev,
                inode=root.stat().st_ino,
            )
        )
        self.save()
        return root

    def test_antigravity_local_rechecks_the_personal_folder_and_returns(self) -> None:
        from hermes_codex_router import antigravity_local

        root = self.add_external_bot("antigravity", 2)
        hub_token = self.base / "hub-token"
        hub_token.write_text("987654:example-secret")
        hub_token.chmod(0o600)
        service = self.open_bot("antigravity")
        self.assertTrue(service.handle_update(self.message(10, "/start")))
        assert service.personal
        topic = service.state.find_topic(service.personal.chat_id, 1)
        assert topic
        session = service.state.active_session(topic.topic_id)
        assert session
        service.state.bind_provider_session(session.session_id, "example-conversation", None)
        self.assertTrue(service.handle_update(self.message(11, "/local")))
        self.assertEqual(service.state.get_session(session.session_id).writer_mode, "local")
        args = ["agy-local", "--config", str(self.path), session.session_id]
        with patch("sys.argv", args), patch.object(antigravity_local, "subprocess") as runner:
            runner.run.return_value.returncode = 0
            self.assertEqual(antigravity_local.main(), 0)
            self.assertEqual(runner.run.call_args.kwargs["cwd"], root)
            self.assertIn("example-conversation", runner.run.call_args.args[0])
            moved = root.with_name("moved")
            root.rename(moved)
            init_git_root(root)
            root.chmod(0o700)
            with self.assertRaises(ProjectResolutionError):
                antigravity_local.main()
            runner.run.assert_called_once()
            root.rename(root.with_name("replacement"))
            moved.rename(root)
        self.assertTrue(service.handle_update(self.message(12, "/return")))
        self.assertEqual(service.state.get_session(session.session_id).writer_mode, "telegram")
        self.assertEqual(service.state.provider_jobs_for_topic(topic.topic_id), ())

    def test_claude_return_button_respects_the_cli_and_private_workspace(self) -> None:
        from hermes_codex_router.claude_local import session_writer_lock
        from tests.claude_local_fixture import finish_host_turn

        store = self.base / "sessions"
        self.doc["claude_file_permissions"] = dict(
            profile="host",
            provider_home=str(store),
            route_environment=str(self.base / "route.environment"),
        )
        self.save()
        service = self.open_bot("claude")
        self.assertTrue(service.handle_update(self.message(10, "Example")))
        assert service.personal
        topic = service.state.find_topic(service.personal.chat_id, 1)
        assert topic
        root = self.base / "claude"
        home = finish_host_turn(service.state, topic, root, store)
        saved = service.state.active_session(topic.topic_id)
        assert saved
        self.assertTrue(service.handle_update(self.message(11, "/local")))
        local = service.state.get_session(saved.session_id)
        self.assertEqual(local.writer_mode, "local")
        self.assertTrue(service.handle_update(self.message(12, "/menu")))
        keyboard = cast(Any, service.telegram).sent[-1][3]["inline_keyboard"]
        data = next(
            b["callback_data"]
            for row in keyboard
            for b in row
            if b["callback_data"].startswith("menu:return~")
        )
        with session_writer_lock(home):
            self.assertTrue(service.handle_update(self.press(data)))
            self.assertEqual(service.state.get_session(saved.session_id), local)
        self.assertFalse(service.handle_update(self.press(data)))
        self.assertFalse(service.handle_update(self.press(data, bot=123456, query="foreign")))
        moved = root.with_name("moved")
        root.rename(moved)
        init_git_root(root)
        root.chmod(0o700)
        service.handle_update(self.message(13, "/return"))
        self.assertEqual(service.state.get_session(saved.session_id), local)
        root.rename(root.with_name("replacement"))
        moved.rename(root)
        self.assertTrue(service.handle_update(self.press(data, query="fresh")))
        self.assertEqual(service.state.get_session(saved.session_id), saved)
        self.assertEqual(len(service.state.provider_jobs_for_topic(topic.topic_id)), 1)

    def test_claude_local_refuses_changed_or_foreign_personal_bindings(self) -> None:
        from dataclasses import replace

        from hermes_codex_router import claude_local
        from hermes_codex_router.state import HubState

        hub_token = self.base / "hub-token"
        hub_token.write_text("987654:example-secret")
        hub_token.chmod(0o600)
        self.doc["claude_file_permissions"] = dict(
            profile="host",
            provider_home=str(self.base / "sessions"),
            route_environment=str(self.base / "route.environment"),
        )
        self.save()
        service = self.open_bot("claude")
        other = self.open_bot("codex")
        for bot in (service, other):
            self.assertTrue(bot.handle_update(self.message(10, "/start")))
        assert service.personal and other.personal
        topic = service.state.find_topic(service.personal.chat_id, 1)
        foreign = service.state.find_topic(other.personal.chat_id, 1)
        assert topic and foreign
        session = service.state.active_session(topic.topic_id)
        assert session
        service.state.bind_provider_session(session.session_id, "example-conversation", None)
        local = service.state.set_writer_mode(session.session_id, "local")
        args = ["--config", str(self.path), session.session_id]
        with (
            patch.object(claude_local.os, "execve") as execute,
            patch.object(claude_local, "_fail", return_value=1) as refused,
            patch.object(
                claude_local, "host_session_home", side_effect=ValueError("past root check")
            ) as home,
        ):
            # A valid registration reaches the next stage. Refusals must stop earlier.
            self.assertEqual(claude_local.main(args), 1)
            home.assert_called_once()
            home.reset_mock()

            def check_refusal() -> None:
                refused.reset_mock()
                self.assertEqual(claude_local.main(args), 1)
                self.assertIn("ProjectResolutionError", refused.call_args.args[0])
                home.assert_not_called()
                execute.assert_not_called()

            with patch.object(
                HubState, "get_session", return_value=replace(local, topic_id=foreign.topic_id)
            ):
                check_refusal()
            registrations = self.doc.pop("personal_chats")
            self.save()
            check_refusal()
            self.doc["personal_chats"] = registrations
            self.save()
            root = service.personal.root
            root.rename(self.base / "old")
            init_git_root(root)
            root.chmod(0o700)
            check_refusal()

    def poll_personal(
        self, service: ProjectHubService, *pages: list[Any], release: Path | None = None
    ) -> list[int | None]:
        offsets: list[int | None] = []
        health = service._publish_runtime_health

        def publish(**kwargs: Any) -> None:
            health(**kwargs)
            if release and release.exists():
                self.assertFalse(offsets)
                release.unlink()
            if service._health_last_error_code == "personal_inbox_pending":
                service.stop()

        def read(*, offset: int | None, timeout: int) -> list[Any]:
            if len(offsets) == len(pages):
                service.stop()
                return []
            offsets.append(offset)
            return pages[len(offsets) - 1]

        with (
            patch.object(service, "_publish_runtime_health", side_effect=publish),
            patch.object(service._stop, "wait", side_effect=lambda _: service._stop.is_set()),
            patch.object(service.telegram, "updates", side_effect=read, create=True),
        ):
            service.run_forever()
        return offsets

    def test_ambiguous_personal_control_is_not_replayed(self) -> None:
        service = self.open_bot("codex")
        row = self.message(11, "/new")
        with patch.object(service, "handle_update", side_effect=RuntimeError("uncertain")) as run:
            self.poll_personal(service, [], [row], [row])
            run.assert_called_once_with(row)
        again = self.open_bot("codex")
        with patch.object(again, "handle_update") as replay:
            self.poll_personal(again, [row])
            replay.assert_not_called()
        self.assertIsNone(service.state.get_bot_offset("codex"))

    def test_conflicting_owner_messages_do_not_allow_a_prefix_or_stop(self) -> None:
        service = self.open_bot("claude")
        self.poll_personal(service, [], [self.message(10, "active")])
        job = service.state.lease_provider_job("claude", "worker")
        assert job
        again = self.open_bot("claude")
        stop = self.message(13, "/stop")
        stop["message"]["message_id"] = 12
        with patch.object(again, "handle_update") as dispatch:
            self.poll_personal(again, [self.message(12, "work"), stop])
            dispatch.assert_not_called()
        self.assertIsNone(service.state.pending_emergency_stop_for_job(job.job_id))
        self.assertEqual(service.state.get_bot_offset("claude"), 11)

    def test_late_page_never_dispatches_even_a_fresh_prefix(self) -> None:
        self.add_external_bot("opencode", 1)
        self.add_external_bot("antigravity", 2)
        for agent in ("codex", "claude", "opencode", "antigravity"):
            with self.subTest(agent=agent):
                service = self.open_bot(agent)
                self.poll_personal(service, [])
                restarted = self.open_bot(agent)
                old = self.message(12, "/new")
                old["message"]["date"] = OPENED - 7200
                with patch.object(restarted, "handle_update") as dispatch:
                    self.poll_personal(restarted, [self.message(11, "fresh"), old])
                    dispatch.assert_not_called()
                self.assertIsNone(restarted.state.get_bot_offset(agent))
                again = self.open_bot(agent)
                self.poll_personal(again, [], [self.message(13, "new")])
                self.assertIsNone(again.state.lease_provider_job(agent, "worker"))
                self.assertIsNone(again.state.get_bot_offset(agent))

    def test_uncertain_or_old_owner_inputs_are_never_work_or_controls(self) -> None:
        for where, field, value in (
            ("message", "date", OPENED),
            ("message", "date", None),
            ("message", "date", True),
            ("message", "message_id", 5),
            ("callback_query", "date", OPENED - 1),
            ("callback_query", "date", 0),
            ("callback_query", "message_id", 4),
        ):
            with self.subTest(where=where, field=field, value=value):
                service = self.open_bot("claude")
                row = self.press("new:1") if where == "callback_query" else self.message(11, "old")
                body = row[where]["message"] if where == "callback_query" else row[where]
                body[field] = value
                assert service.personal
                service.state.replace_runtime_counter(
                    f"personal-marker:{service.personal.project_id}", 0
                )
                hold = self.base / "state.db.hold-ingress"
                hold.touch(mode=0o600)
                with patch.object(service, "handle_update") as dispatch:
                    self.poll_personal(service, [], [row], release=hold)
                    self.assertEqual(service._health_last_error_code, "personal_inbox_paused")
                    dispatch.assert_not_called()
                self.assertIsNone(service.state.get_bot_offset("claude"))

    def test_no_opening_on_unknown_send_or_wrong_telegram_receipt(self) -> None:
        from hermes_codex_router.telegram import TelegramError

        for error in (TelegramError("timeout"), {"message_id": 1, "date": OPENED}, None):
            service = self.open_bot("codex")
            hold = self.base / "state.db.hold-ingress"
            hold.touch(mode=0o600)
            with patch.object(service.telegram, "call", side_effect=[error]) as send:
                self.poll_personal(service, [], [self.message(11, "fresh")], release=hold)
                send.assert_called_once()
            again = self.open_bot("codex")
            self.assertEqual(self.poll_personal(again, [], [self.message(11, "new")]), [])
            self.assertIsNone(again.state.get_bot_offset("codex"))

    def test_queue_failure_does_not_hide_stop_or_replay_earlier_work(self) -> None:
        service = self.open_bot("codex")
        self.poll_personal(service, [], [self.message(10, "active")])
        job = service.state.lease_provider_job("codex", "worker")
        assert job and job.lease_token
        service.state.mark_provider_job_executing(job.job_id, job.lease_token)
        page = [self.message(11, "not admitted"), self.message(12, "/stop")]
        restarted = self.open_bot("codex")
        with patch.object(restarted, "handle_update", side_effect=QueueAcceptanceError("full")):
            self.poll_personal(restarted, page)
        stop = service.state.pending_emergency_stop_for_job(job.job_id)
        self.assertIsNotNone(stop)
        self.assertEqual(service.state.get_bot_offset("codex"), 11)
        again = self.open_bot("codex")
        self.poll_personal(again, page, page)
        self.assertEqual(service.state.pending_emergency_stop_for_job(job.job_id), stop)
        self.assertEqual(service.state.get_bot_offset("codex"), 11)
        self.assertEqual(len(service.state.provider_jobs_for_topic(job.topic_id)), 1)

    def test_pinned_owner_stop_beyond_full_failed_page_without_ack(self) -> None:
        service = self.open_bot("claude")
        self.poll_personal(service, [], [self.message(10, "active")])
        job = service.state.lease_provider_job("claude", "worker")
        assert job and job.lease_token
        service.state.mark_provider_job_executing(job.job_id, job.lease_token)
        page = [self.message(i, "pending") for i in range(11, 111)]
        actor = self.open_bot("claude")
        pin = self.message(203, "/stop")["message"]
        pin["date"] = OPENED + 103
        pin["reply_to_message"] = self.message(10, "active")["message"]

        def call(method: str, **params: Any) -> Any:
            self.assertEqual(params["chat_id"], 42)
            if method == "sendMessage":
                return dict(
                    InboxTelegram("654321:test").call(method, **params),
                    message_id=201,
                    date=OPENED + 100,
                )
            self.assertEqual(method, "getChat")
            return dict(id=42, type="private", pinned_message=pin)

        with (
            patch.object(cast(Any, actor.telegram).bots["claude"], "call", side_effect=call),
            patch.object(actor, "handle_update", side_effect=QueueAcceptanceError("full")),
        ):
            self.poll_personal(actor, page, page, page)
        self.assertIsNotNone(service.state.pending_emergency_stop_for_job(job.job_id))
        self.assertEqual(service.state.get_bot_offset("claude"), 11)
        self.assertEqual(len(service.state.provider_jobs_for_topic(job.topic_id)), 1)

    def test_full_page_rejects_untrusted_pins_and_does_not_repeat_warning(self) -> None:
        service = self.open_bot("codex")
        self.poll_personal(service, [], [self.message(10, "active")])
        job = service.state.lease_provider_job("codex", "worker")
        assert job and job.lease_token
        service.state.mark_provider_job_executing(job.job_id, job.lease_token)
        page = [self.message(i, "pending") for i in range(11, 111)]
        page[0]["message"]["date"] = OPENED
        pending = self.open_bot("codex")

        def notice(method: str, **params: Any) -> Any:
            if method == "getChat":
                return {}
            return dict(
                InboxTelegram("123456:test").call(method, **params),
                message_id=201,
                date=OPENED + 100,
            )

        with patch.object(cast(Any, pending.telegram).bots["codex"], "call", side_effect=notice):
            self.poll_personal(pending, page)
        again = self.open_bot("codex")
        pin = dict(self.message(203, "/stop")["message"], date=OPENED + 101)
        cases = [
            dict(id=42, type="private", pinned_message=pin | change)
            for change in (
                {"date": OPENED + 100},
                {"message_id": 201},
                {"text": "/stop please"},
                {"from": {"id": 43, "is_bot": False}},
                {"from": {"id": 42, "is_bot": True}},
                {"message_thread_id": True},
                {"message_thread_id": 2},
                {"via_bot": {}},
                {"chat": {"id": 43, "type": "private"}},
                {"forward_date": OPENED},
                {"edit_date": OPENED + 102},
                {"business_connection_id": "example"},
                {"message_id": True},
                {"text": "continue", "reply_to_message": {"text": "/stop"}},
            )
        ]
        cases += [
            dict(id=43, type="private", pinned_message=pin),
            dict(id=42, type="group", pinned_message=pin),
        ]
        with patch.object(
            cast(Any, again.telegram).bots["codex"], "call", side_effect=cases
        ) as calls:
            self.poll_personal(again, *([page] * len(cases)))
            self.assertEqual(len(cases), calls.call_count)
            self.assertTrue(all(c.args == ("getChat",) for c in calls.call_args_list))
        self.assertIsNone(service.state.pending_emergency_stop_for_job(job.job_id))
        self.assertEqual(service.state.get_bot_offset("codex"), 11)

    def test_late_stop_or_wrong_sender_cannot_halt_an_open_job(self) -> None:
        service = self.open_bot("codex")
        self.poll_personal(service, [], [self.message(10, "active")])
        job = service.state.lease_provider_job("codex", "worker")
        assert job
        again = self.open_bot("codex")
        stale = self.message(11, "/stop")
        stale["message"]["date"] = OPENED
        forwarded = self.message(12, "/stop")
        forwarded["message"]["forward_origin"] = {}
        duplicate = self.message(14, "/stop")
        duplicate["message"]["message_id"] = 12
        self.poll_personal(again, [stale, forwarded, self.message(13, "/stop", 43), duplicate])
        self.assertIsNone(service.state.pending_emergency_stop_for_job(job.job_id))
        self.assertEqual(service.state.get_bot_offset("codex"), 11)

    def test_owner_stop_reply_uses_only_outer_text_identity_and_topic(self) -> None:
        self.add_external_bot("opencode", 1)
        self.add_external_bot("antigravity", 2)
        for agent, thread, delayed in (
            ("codex", 1, False),
            ("claude", 8, False),
            ("opencode", 1, True),
            ("antigravity", 8, True),
        ):
            with self.subTest(agent=agent, thread=thread, delayed=delayed):
                service = self.open_bot(agent)
                active = self.message(10, "running")
                active["message"]["message_thread_id"] = thread
                self.poll_personal(service, [], [active])
                job = service.state.lease_provider_job(agent, "worker-" + agent)
                assert job and job.lease_token
                service.state.mark_provider_job_executing(job.job_id, job.lease_token)
                first = self.message(11, "not admitted")
                if delayed:
                    first["message"]["date"] = OPENED
                command = self.message(15, "/stop")
                command["message"]["message_thread_id"] = thread
                if thread == 1:
                    command["message"]["reply_to_message"] = active["message"]
                    command["message"]["quote"] = {"text": "running", "position": 0}
                else:
                    command["message"]["is_topic_message"] = True
                    command["message"]["reply_to_message"] = {
                        "message_id": thread,
                        "forum_topic_created": {"name": "example"},
                    }
                quoted = self.message(12, "continue")
                quoted["message"].update(
                    message_thread_id=thread,
                    reply_to_message=command["message"],
                    quote={"text": "/stop", "position": 0},
                )
                foreign = self.message(13, "/stop", 43)
                foreign["message"].update(
                    message_thread_id=thread, reply_to_message=active["message"]
                )
                other = self.message(14, "/stop")
                other["message"].update(message_thread_id=4, reply_to_message=active["message"])
                again = self.open_bot(agent)
                page = [first, quoted, foreign, other, command]
                with patch.object(again, "handle_update", side_effect=QueueAcceptanceError("full")):
                    self.poll_personal(again, page, page)
                self.assertEqual(service.state.get_bot_offset(agent), 11)
                assert service.personal
                for mid in (12, 13, 14):
                    self.assertFalse(
                        service.state.message_already_observed(service.personal.chat_id, mid)
                    )
                pending = service.state.pending_emergency_stop_for_job(job.job_id)
                service.state.commit_provider_result(
                    job.job_id,
                    job.lease_token,
                    visible_response="late",
                    sender_agent_id=agent,
                    telegram_html="late",
                )
                self.assertIsNotNone(pending)
                self.assertEqual(
                    service.state.provider_jobs_for_topic(job.topic_id)[0].status, "cancelled"
                )
                self.assertTrue(
                    service.state.message_already_observed(service.personal.chat_id, 15)
                )

    def test_real_admission_write_fault_leaves_stop_transaction_available(self) -> None:
        service = self.open_bot("claude")
        self.poll_personal(service, [], [self.message(10, "running")])
        job = service.state.lease_provider_job("claude", "worker")
        assert job and job.lease_token
        service.state.mark_provider_job_executing(job.job_id, job.lease_token)
        again = self.open_bot("claude")
        again.state._connection.execute(
            "CREATE TEMP TRIGGER fault BEFORE INSERT ON provider_jobs "
            "BEGIN SELECT RAISE(ABORT, 'queue unavailable'); END"
        )
        self.poll_personal(again, [self.message(11, "blocked"), self.message(12, "стоп")])
        self.assertIsNotNone(service.state.pending_emergency_stop_for_job(job.job_id))
        self.assertEqual(service.state.get_bot_offset("claude"), 11)
        self.assertEqual(len(service.state.provider_jobs_for_topic(job.topic_id)), 1)

    def test_first_personal_page_is_held_as_a_unit_across_restarts(self) -> None:
        self.add_external_bot("opencode", 1)
        self.add_external_bot("antigravity", 2)
        for bot in ("codex", "claude", "opencode", "antigravity"):
            with self.subTest(bot=bot):
                service = self.open_bot(bot)
                service.state.set_bot_offset(bot, 10)
                page = [self.message(n, "example") for n in range(10, 110)]
                page[-1]["message"]["date"] = 1
                with patch.object(service, "handle_update") as dispatch:
                    self.assertEqual(self.poll_personal(service, page), [10])
                    dispatch.assert_not_called()
                self.assertEqual(service.state.get_bot_offset(bot), 10)
                self.assertIsNone(service._health_transport_success_at)
                self.assertEqual(service._health_last_error_code, "personal_inbox_pending")
                restarted = self.open_bot(bot)
                self.assertEqual(self.poll_personal(restarted, [], [self.message(110, "late")]), [])
                self.assertEqual(restarted.state.get_bot_offset(bot), 10)
                self.assertIsNone(restarted.state.lease_provider_job(bot, "worker"))

    def test_empty_opening_survives_restart_but_not_a_new_held_switch(self) -> None:
        first = self.open_bot("codex")
        self.assertEqual(self.poll_personal(first, [], [self.message(10, "first")]), [None, None])
        self.assertEqual(first.state.get_bot_offset("codex"), 11)
        restarted = self.open_bot("codex")
        self.assertEqual(self.poll_personal(restarted, [self.message(11, "second")]), [11])
        self.assertEqual(restarted.state.get_bot_offset("codex"), 12)
        self.assertIsNotNone(restarted.state.lease_provider_job("codex", "worker"))
        other = self.open_bot("claude")
        self.poll_personal(other, [self.message(12, "other")])
        self.assertIsNone(other.state.get_bot_offset("claude"))
        hold = self.base / "state.db.hold-ingress"
        hold.touch(mode=0o600)
        switched = self.open_bot("codex")
        self.poll_personal(switched, [self.message(12, "old")], release=hold)
        self.assertEqual(switched.state.get_bot_offset("codex"), 12)
        self.assertEqual(switched._health_last_error_code, "personal_inbox_pending")
        hold.touch(mode=0o600)
        reconciled = self.open_bot("codex")
        reply = {"date": OPENED + 10, "message_id": 20}

        def newer(method: str, **params: Any) -> dict[str, Any]:
            return InboxTelegram("123456:test").call(method, **params) | reply

        with patch.object(cast(Any, reconciled.telegram).bots["codex"], "call", side_effect=newer):
            self.assertEqual(self.poll_personal(reconciled, [], release=hold), [12])
        self.assertIsNone(reconciled._health_last_error_code)

    def test_failed_opening_poll_grants_nothing_until_a_valid_response(self) -> None:
        from hermes_codex_router.telegram import TelegramError

        for bot, page in (("codex", []), ("claude", [self.message(12, "old")])):
            service = self.open_bot(bot)
            failure = TelegramError("timeout", operation="poll", failure_class="network_timeout")
            calls = 0

            def read(*, offset: int | None, timeout: int) -> list[Any]:
                nonlocal calls
                calls += 1
                self.assertIsNone(offset)
                if calls == 1:
                    raise failure
                if calls == 2:
                    self.assertEqual(timeout, 0)
                    self.assertIsNone(service._health_transport_success_at)
                    return page
                service.stop()
                return []

            def wait(seconds: int) -> bool:
                if service._health_last_error_code == "personal_inbox_pending":
                    service.stop()
                return service._stop.is_set()

            with (
                patch.object(service.telegram, "updates", side_effect=read, create=True),
                patch.object(service._stop, "wait", side_effect=wait),
                patch.object(service, "handle_update") as dispatch,
            ):
                service.run_forever()
                dispatch.assert_not_called()
                self.assertEqual(calls, 2 if page else 3)
                self.assertIsNone(service.state.get_bot_offset(bot))

    def test_interrupted_rearm_cannot_reuse_an_old_opening(self) -> None:
        first = self.open_bot("codex")
        self.poll_personal(first, [])
        hold = self.base / "state.db.hold-ingress"
        hold.touch(mode=0o600)
        switching = self.open_bot("codex")

        def release_then_exit(**kwargs: Any) -> None:
            hold.unlink()
            raise InterruptedError

        with (
            patch.object(switching, "_publish_runtime_health", side_effect=release_then_exit),
            self.assertRaises(InterruptedError),
        ):
            switching.run_forever()
        replacement = self.open_bot("codex")
        self.poll_personal(replacement, [self.message(10, "/new")])
        self.assertIsNone(replacement.state.get_bot_offset("codex"))
        self.assertEqual(replacement._health_last_error_code, "personal_inbox_pending")

    def test_interrupted_first_poll_stays_blocked_even_if_telegram_expires_the_page(self) -> None:
        hold = self.base / "state.db.hold-ingress"
        for agent, rearm in (("codex", False), ("claude", True)):
            with self.subTest(agent=agent):
                if rearm:
                    self.poll_personal(self.open_bot(agent), [])
                    hold.touch(mode=0o600)
                service = self.open_bot(agent)
                service.state.set_bot_offset(agent, 12)

                def interrupted(*, offset: int | None, timeout: int) -> list[Any]:
                    self.assertEqual((offset, timeout), (12, 0))
                    raise InterruptedError

                def release(**kwargs: Any) -> None:
                    hold.unlink(missing_ok=True)

                with (
                    patch.object(service, "_publish_runtime_health", side_effect=release),
                    patch.object(service.telegram, "updates", side_effect=interrupted, create=True),
                    self.assertRaises(InterruptedError),
                ):
                    service.run_forever()

                restarted = self.open_bot(agent)
                self.assertEqual(self.poll_personal(restarted, [], [self.message(13, "late")]), [])
                self.assertEqual(restarted._health_last_error_code, "personal_inbox_pending")
                self.assertEqual(restarted.state.get_bot_offset(agent), 12)
                self.assertIsNone(restarted.state.lease_provider_job(agent, "worker"))

    def test_unreadable_opening_response_or_stop_during_retry_keeps_block(self) -> None:
        from hermes_codex_router.telegram import TelegramError

        for agent, failure in (("codex", "invalid_response"), ("claude", "network_timeout")):
            with self.subTest(agent=agent):
                service = self.open_bot(agent)
                error = TelegramError("unavailable", operation="poll", failure_class=failure)

                def wait(seconds: int) -> bool:
                    if (
                        failure == "network_timeout"
                        or service._health_last_error_code == "personal_inbox_pending"
                    ):
                        service.stop()
                    return service._stop.is_set()

                def read(*, offset: int | None, timeout: int) -> list[Any]:
                    if poll.call_count == 1:
                        raise error
                    if poll.call_count == 2:
                        return []
                    if poll.call_count == 3:
                        return [self.message(13, "late")]
                    service.stop()
                    return []

                with (
                    patch.object(
                        service.telegram, "updates", side_effect=read, create=True
                    ) as poll,
                    patch.object(service._stop, "wait", side_effect=wait),
                ):
                    service.run_forever()
                    poll.assert_called_once_with(offset=None, timeout=0)
                restarted = self.open_bot(agent)
                self.assertEqual(self.poll_personal(restarted, [], [self.message(13, "late")]), [])
                self.assertEqual(restarted._health_last_error_code, "personal_inbox_pending")
                self.assertIsNone(restarted.state.get_bot_offset(agent))
                self.assertIsNone(restarted.state.lease_provider_job(agent, "worker"))

    def test_missing_opening_write_prevents_even_the_first_poll(self) -> None:
        import sqlite3

        service = self.open_bot("codex")
        with (
            patch.object(
                service.state, "replace_runtime_counter", side_effect=sqlite3.OperationalError
            ),
            patch.object(
                service.telegram, "updates", return_value=[self.message(1, "old")], create=True
            ) as poll,
            self.assertRaises(sqlite3.OperationalError),
        ):
            service.run_forever()
        poll.assert_not_called()
        self.assertIsNone(service.state.get_bot_offset("codex"))

    def test_failed_opening_write_and_stop_do_not_grant_admission(self) -> None:
        import sqlite3

        first = self.open_bot("claude")
        save = first.state.replace_runtime_counter

        def refuse_opening(key: str, value: int) -> None:
            if value == 4:  # Persist the block but fail to commit the empty observation.
                raise sqlite3.OperationalError
            save(key, value)

        with (
            patch.object(first.state, "replace_runtime_counter", side_effect=refuse_opening),
            self.assertRaises(sqlite3.OperationalError),
        ):
            self.poll_personal(first, [], [self.message(12, "example")])
        self.assertIsNone(first.state.get_bot_offset("claude"))
        self.assertEqual(self.poll_personal(self.open_bot("claude"), []), [])
        interrupted = self.open_bot("codex")
        self.poll_personal(interrupted)  # Stop during the first empty response.
        restarted = self.open_bot("codex")
        self.assertEqual(self.poll_personal(restarted, [], [self.message(12, "example")]), [])
        self.assertEqual(restarted._health_last_error_code, "personal_inbox_pending")
        self.assertIsNone(restarted.state.get_bot_offset("codex"))

    def test_opening_checks_retained_offset_without_copying_it(self) -> None:
        from hermes_codex_router.state import HubState

        self.add_external_bot("opencode", 1)
        old = HubState.open(self.base / "state-opencode-dm.db")
        old.set_bot_offset("opencode", 400)
        old.close()
        service = self.open_bot("opencode")
        self.assertEqual(self.poll_personal(service, [self.press("new:1")]), [400])
        self.assertIsNone(service.state.get_bot_offset("opencode"))
        self.assertEqual(service._health_last_error_code, "personal_inbox_pending")

    def test_old_offset_store_must_be_upgraded_before_switching_the_poller(self) -> None:
        from hermes_codex_router import migrations
        from hermes_codex_router.controller_input import initial_offset
        from hermes_codex_router.state import HubState, StateError
        from tests.schema_fixtures import project_historical_database

        self.add_external_bot("opencode", 1)
        source = self.base / "fixture.db"
        old = HubState.open(source)
        old.set_bot_offset("opencode", 400)
        old.close()
        path = self.base / "state-opencode-dm.db"
        project_historical_database(source, path, 65)
        original = path.read_bytes()
        service = self.open_bot("opencode")
        with self.assertRaisesRegex(StateError, "state_schema_unsupported"):
            initial_offset(service, "opencode")
        self.assertEqual(path.read_bytes(), original)
        self.assertIsNone(service.state.get_bot_offset("opencode"))
        upgrade = migrations.migrate_database(path)
        self.assertIsNotNone(upgrade.backup_path)
        self.assertEqual(initial_offset(service, "opencode"), 400)

    def test_external_bots_keep_legacy_offset_and_use_distinct_roots(self) -> None:
        from hermes_codex_router.controller_input import initial_offset
        from hermes_codex_router.state import HubState

        for number, name in enumerate(("opencode", "antigravity"), start=1):
            root = self.add_external_bot(name, number)
            path = self.base / f"state-{name}-dm.db"
            old = HubState.open(path)
            old.set_bot_offset(name, 400)
            old.close()
            service = self.open_bot(name)
            self.assertEqual(initial_offset(service, name), 400)
            service.state.set_bot_offset(name, 500)
            self.assertEqual(initial_offset(service, name), 500)
            old = HubState.open_read_only(path)
            self.assertEqual(old.get_bot_offset(name), 400)
            old.close()
            self.assertTrue(service.handle_update(self.message(10, "first")))
            job = service.state.lease_provider_job(name, "worker")
            assert job
            self.assertEqual(
                resolve_external_worker_target(service.config, service.state, job).project.root,
                root,
            )
            assert job.lease_token
            service.state.mark_provider_job_executing(job.job_id, job.lease_token)
            service.state.commit_provider_result(
                job.job_id,
                job.lease_token,
                visible_response="ok",
                sender_agent_id=name,
                telegram_html="ok",
            )

    def test_choice_and_handoff_are_delivered_and_spent_by_the_original_bot(self) -> None:
        from hermes_codex_router.metadata import format_agent_response

        self.doc["session_handoff"] = True
        self.doc["hub_bot"]["telegram_user_id"] = 987654
        self.save()

        class ReplyBot(FakeTelegram):
            def send_html(self, *args: Any, **kwargs: Any) -> int:
                super().send_html(*args, **kwargs)
                return 28 + len(self.sent)

        bots = {name: ReplyBot() for name in (*BOTS, "hub")}
        services = {agent: self.open_bot(agent) for agent in BOTS}
        sender = TelegramOutboxSender(services["codex"].config, telegram_bots=cast(Any, bots))
        self.addCleanup(sender.close)
        for agent, service in services.items():
            self.assertTrue(service.handle_update(self.message(10, "question")))
            state = sender.state
            job = state.lease_provider_job(agent, "worker")
            assert job and job.lease_token
            state.mark_provider_job_executing(job.job_id, job.lease_token)
            answer = (
                "question\n[[choices: Yes | No]]"
                if agent == "codex"
                else "saved\n[[handoff: Next]]"
            )
            html = format_agent_response(answer, {"Agent": agent})
            state.commit_provider_result(
                job.job_id,
                job.lease_token,
                visible_response=answer,
                sender_agent_id=agent,
                telegram_html=html,
            )
            self.assertTrue(sender._deliver_one(agent))
            self.assertTrue(sender._deliver_one(agent))
            markup = cast(Any, bots[agent].sent[-1][3])
            self.assertEqual(bots[agent].sent[-1][:2], (42, 1))
            self.assertNotIn("ho:topic-agents:", str(markup))
            data = markup["inline_keyboard"][0][0]["callback_data"]
            press = self.press(data, BOTS[agent])
            press["callback_query"]["message"]["reply_markup"] = markup
            with patch.object(service.telegram, "call", return_value=True):
                self.assertTrue(service.handle_update(press))
                service.handle_update(press)
            jobs = state.provider_jobs_for_topic(job.topic_id)
            self.assertEqual(len(jobs), 2)
            self.assertEqual(jobs[-1].agent_id, agent)
            self.assertEqual(jobs[-1].session_generation, 2 if agent == "claude" else 1)
            self.assertIn("saved" if agent == "claude" else "Yes", jobs[-1].payload_text)
        self.assertFalse(bots["hub"].sent)

    def test_fail_closed_when_sender_loses_or_mismatches_a_binding(self) -> None:
        from dataclasses import replace

        from hermes_codex_router.personal_transport import ChatTransport
        from hermes_codex_router.telegram import TelegramError

        config = load_provider_service_config(self.path, "claude")
        scoped = config.personal_chats[1].chat_id
        bots = {name: FakeTelegram() for name in (*BOTS, "hub")}
        for transport in (
            ChatTransport(config, "codex", bots),
            ChatTransport(replace(config, personal_chats=()), "hub", bots),
        ):
            with self.assertRaises(TelegramError):
                transport.send_html(scoped, 1, "private")
        self.assertFalse(any(bot.sent for bot in bots.values()))
        ChatTransport(config, "hub", bots).send_html(scoped, 1, "notice")
        self.assertEqual(bots["claude"].sent[-1][:3], (42, 1, "notice"))

    def test_legacy_private_choice_and_personal_retry_keep_their_meanings(self) -> None:
        from hermes_codex_router.telegram import parse_direct_callback

        data = "ch:0:0123456789ab"
        press = self.press(data)
        press["callback_query"]["message"]["reply_markup"] = {
            "inline_keyboard": [
                [{"text": "Yes", "callback_data": data}],
                [{"text": "No", "callback_data": "ch:1:0123456789ab"}],
            ]
        }
        legacy = parse_direct_callback(press)
        assert legacy
        self.assertEqual(legacy.choice_labels, ())
        service = self.open_bot("claude")
        service.handle_update(self.message(11, "/connect"))
        service.handle_update(self.message(12, "/widget example"))
        update = self.message(13, "retry")
        update["message"]["reply_to_message"] = {
            "message_id": 10,
            "from": {"id": 654321, "is_bot": True},
            "text": "not a notice",
        }
        self.assertTrue(service.handle_update(update))
        job = service.state.lease_provider_job("claude", "worker")
        assert job
        self.assertEqual(job.payload_text, "retry")
        self.assertEqual(len(service.state.provider_jobs_for_topic(job.topic_id)), 1)
