"""A first message that races /connect gets exactly one durable outcome.

The Controller polls through its real loop and the ordinary sender delivers from
its own thread and schedule. Only Telegram and the instant of the race are fixed.
"""

from __future__ import annotations

import sqlite3
import subprocess
import tempfile
import threading
import time
import unittest
from dataclasses import replace
from pathlib import Path
from typing import Any, Callable, cast
from unittest.mock import patch

from hermes_codex_router.outbox_sender import TelegramOutboxSender
from hermes_codex_router.service import ProjectHubService
from hermes_codex_router.session_adoption_state import CodexSessionOrigins
from hermes_codex_router.session_connect import ConnectCandidate, SessionConnectStore
from hermes_codex_router.state import HubState
from hermes_codex_router.state_errors import StateError
from hermes_codex_router.telegram import TelegramError
from hermes_codex_router.topic_workspaces import isolate_topic
from tests.fault_matrix_support import CHAT_ID, OWNER_ID, FaultMatrixHarness, RecordingBot
from tests.test_ingress_acceptance import ControlledStop

TOPIC, MARKER, EARLIER, LATER, NEXT = 877, 200, 150, 250, 300
CHANGED = "Сессия изменилась. Сообщение не отправлено."
PREDATES = "This message predates activation of the attached session."
CONNECTED = "Сессия подключена."
REPLACED = "Исполнитель изменился. Сообщение не отправлено."


class PollingTelegram(RecordingBot):
    """getUpdates that forgets an update only once a higher offset was sent."""

    def __init__(
        self, service: ProjectHubService, updates: list[dict[str, object]], limit: int
    ) -> None:
        super().__init__()
        self.service, self.pending, self.polls_left = service, updates, limit

    def updates(self, *, offset: int | None, timeout: int) -> list[dict[str, object]]:
        del timeout
        self.pending = [u for u in self.pending if cast(int, u["update_id"]) >= (offset or 0)]
        self.polls_left -= 1
        if not self.pending or self.polls_left < 0:
            self.service.stop()
            return []
        return list(self.pending)


class HubBot(RecordingBot):
    def send_html(self, chat_id: int, thread_id: int, html: str, **kwargs: object) -> int:
        number = super().send_html(chat_id, thread_id, html, **kwargs)
        return MARKER if html.startswith("Служебная граница") else 1000 + number


class ConnectFirstMessageTests(unittest.TestCase):
    sender: TelegramOutboxSender

    def setUp(self) -> None:
        self.thread: threading.Thread | None = None
        self.reset()

    def reset(self) -> None:
        """A fresh fictional installation, also between subtests."""
        self.stop_sender()
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.harness = FaultMatrixHarness(Path(directory.name))
        self.hub = HubBot()

    def start_sender(self) -> None:
        """The ordinary sender with its own thread, connection and schedule."""
        ready = threading.Event()

        def run() -> None:
            self.sender = self.harness.sender(hub=self.hub)
            ready.set()
            try:
                self.sender.run_forever(poll_seconds=0.01)
            finally:
                self.sender.close()

        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()
        self.assertTrue(ready.wait(10))
        self.addCleanup(self.stop_sender)

    def stop_sender(self) -> None:
        if self.thread is not None:
            self.sender.stop()
            self.thread.join(10)
            self.assertFalse(self.thread.is_alive())
            self.thread = None

    def rows(self, sql: str, *values: object) -> list[tuple[Any, ...]]:
        db = sqlite3.connect(self.harness.config.state_path, timeout=5)
        try:
            return db.execute(sql, values).fetchall()
        finally:
            db.close()

    def until(self, check: Callable[[], bool], what: str) -> None:
        end = time.monotonic() + 10
        while not check():
            self.assertLess(time.monotonic(), end, what)
            time.sleep(0.005)

    def prepare(self, *, prior: bool = False) -> None:
        """The owner confirmed /connect; only its marker is still undelivered."""
        if prior:
            self.harness.select_topic_agent(TOPIC, "codex")
        project = self.harness.registry.projects[0]
        state = HubState.open(self.harness.config.state_path, codex_permission_profile=None)
        try:
            state.observe_topic(
                project_id=project.project_id,
                chat_id=CHAT_ID,
                thread_id=TOPIC,
                title="Example",
                execution_root=project.root,
            )
            store = SessionConnectStore(state)
            workflow = store.start_topic(
                owner_user_id=OWNER_ID,
                project_id=project.project_id,
                canonical_root=project.root,
                chat_id=CHAT_ID,
                thread_id=TOPIC,
                model="fictional-codex-model",
                effort="high",
                source=ConnectCandidate("candidate-1", "example-cli-thread", "Example", 1),
            )
            store.request_activation(OWNER_ID, workflow.workflow_id)
            leased = store.lease_worker("fictional-worker")
            assert leased is not None
            store.prepare_marker(leased.workflow_id, leased.lease_token)
        finally:
            state.close()

    def connect(self) -> None:
        """The running sender finishes the confirmed /connect."""
        self.start_sender()
        query = "SELECT stage FROM session_connect_workflows"
        self.until(lambda: self.rows(query) != [("marker_ready",)], "connect")
        self.assertEqual(self.rows(query), [("completed",)])

    def race(self, owner: object, name: str) -> Any:
        """Finish /connect immediately before the first ``owner.name`` call."""
        original = getattr(owner, name)

        def wrapped(*args: object, **kwargs: object) -> object:
            if self.thread is None:
                self.connect()
            return original(*args, **kwargs)

        return patch.object(owner, name, wrapped)

    def controller(self, ingress_identity: str = "hub") -> ProjectHubService:
        service = self.harness.controller(ingress_identity=ingress_identity)
        self.addCleanup(service.close)
        return service

    def message(self, message_id: int, *, forwarded: bool = False) -> dict[str, object]:
        update = self.harness.update(message_id, TOPIC, "do task")
        if forwarded:
            cast(Any, update["message"])["forward_origin"] = {"type": "hidden_user"}
        return update

    def poll(
        self, service: ProjectHubService, *updates: dict[str, object], limit: int = 3
    ) -> PollingTelegram:
        service._stop = cast(Any, ControlledStop())
        telegram = PollingTelegram(service, list(updates), limit)
        service.telegram = cast(Any, telegram)
        service.run_forever()
        return telegram

    def settle(self) -> None:
        self.until(
            lambda: (
                not self.rows(
                    "SELECT 1 FROM hub_blocker_outbox WHERE status!='delivered' UNION ALL "
                    "SELECT 1 FROM session_connect_outbox WHERE status!='delivered'"
                )
            ),
            "delivery",
        )

    def jobs(self) -> list[tuple[Any, ...]]:
        return self.rows("SELECT message_id, session_id FROM provider_jobs ORDER BY message_id")

    def offset(self) -> int | None:
        rows = self.rows("SELECT next_update_id FROM bot_offsets WHERE agent_id='hub'")
        return rows[0][0] if rows else None

    def errors(self) -> list[tuple[Any, ...]]:
        return self.rows("SELECT code, detail FROM runtime_events WHERE level='error'")

    def notices(self, text: str) -> int:
        return sum(html.startswith(text) for _, _, html in self.hub.sent)

    def connected_session(self) -> str:
        ((session,),) = self.rows("SELECT result_session_id FROM session_connect_workflows")
        active = self.rows("SELECT session_id FROM agent_sessions WHERE status='active'")
        self.assertEqual(active, [(session,)])
        return session

    def assert_refused(self, service: ProjectHubService, update: dict[str, object]) -> str:
        """One receipt and one visible refusal; no work, no silent error, no replay."""
        message_id = cast(int, update["update_id"])
        for _ in range(2):  # The second round follows a Telegram redelivery.
            self.assertEqual((self.jobs(), self.errors()), ([], []))
            self.assertEqual(self.offset(), message_id + 1)
            self.settle()
            self.assertEqual(self.rows("SELECT message_id FROM observed_messages"), [(message_id,)])
            self.assertEqual((self.notices(CHANGED), self.notices(CONNECTED)), (1, 1))
            service.state.set_bot_offset("hub", message_id)
            self.poll(service, update)
        return self.connected_session()

    def test_empty_topic_race_is_refused_once_and_the_next_message_is_ordinary(self) -> None:
        for window in ("before open", "before bind"):
            for message_id in (EARLIER, LATER):
                with self.subTest(window=window, message_id=message_id):
                    self.reset()
                    self.prepare()
                    service = self.controller()
                    owner: tuple[object, str] = (
                        (service.state._sessions_state, "open_empty_topic")
                        if window == "before open"
                        else (service, "_reject_permission_changed_input")
                    )
                    with self.race(*owner):
                        self.poll(service, self.message(message_id))
                    session = self.assert_refused(service, self.message(message_id))
                    self.poll(service, self.message(NEXT))
                    self.assertEqual(self.jobs(), [(NEXT, session)])

    def test_message_for_a_replaced_generation_never_reaches_the_new_one(self) -> None:
        for window in (
            "reject_changed_codex_input",
            "reject_blocked_provider_input",
            "enqueue_provider_job",
        ):
            for message_id in (EARLIER, LATER):
                with self.subTest(window=window, message_id=message_id):
                    self.reset()
                    self.prepare(prior=True)
                    service = self.controller()
                    enqueue = service._enqueue_provider_turn

                    def replaced(**kwargs: Any) -> bool:
                        # The input is already bound to the old generation.
                        with self.race(service.state, window):
                            return enqueue(**kwargs)

                    with patch.object(service, "_enqueue_provider_turn", replaced):
                        self.poll(service, self.message(message_id))
                    self.assert_refused(service, self.message(message_id))

    def test_forwarded_first_message_is_refused_once(self) -> None:
        for prior in (False, True):
            with self.subTest(prior=prior):
                self.reset()
                self.prepare(prior=prior)
                service = self.controller()
                owner: tuple[object, str] = (
                    (service.state, "record_forwarded_quote")
                    if prior
                    else (service.state._sessions_state, "open_empty_topic")
                )
                with self.race(*owner):
                    self.poll(service, self.message(LATER, forwarded=True))
                self.assert_refused(service, self.message(LATER, forwarded=True))
                self.assertEqual(self.rows("SELECT 1 FROM external_turn_excerpts"), [])

    def test_failed_refusal_write_keeps_the_offset_and_never_reroutes(self) -> None:
        for table in ("hub_blocker_outbox", "observed_messages"):
            for forwarded in (False, True):
                with self.subTest(table=table, forwarded=forwarded):
                    self.reset()
                    self.prepare()
                    service = self.controller()
                    batch = (self.message(LATER, forwarded=forwarded), self.message(NEXT))
                    db = service.state._connection
                    db.execute(
                        "CREATE TEMP TRIGGER fault BEFORE INSERT ON main."
                        + table
                        + " BEGIN SELECT RAISE(ABORT, 'fictional write fault'); END"
                    )
                    with self.race(service.state._sessions_state, "open_empty_topic"):
                        self.poll(service, *batch)
                    self.assertEqual((self.offset(), self.jobs()), (None, []))
                    for written in ("hub_blocker_outbox", "observed_messages"):
                        self.assertEqual(self.rows("SELECT 1 FROM " + written), [], written)

                    db.execute("DROP TRIGGER fault")
                    self.poll(service, *batch)
                    self.settle()
                    self.assertEqual(self.offset(), NEXT + 1)
                    self.assertEqual(self.notices(CHANGED), 1)
                    self.assertEqual(self.jobs(), [(NEXT, self.connected_session())])

    def test_lock_while_opening_does_not_reroute_the_retained_message(self) -> None:
        self.prepare()
        service = self.controller()

        def locked(*_args: object) -> None:
            self.connect()
            raise sqlite3.OperationalError("database is locked")

        with patch.object(service.state._sessions_state, "open_empty_topic", locked):
            self.poll(service, self.message(LATER), limit=1)
        self.assertIsNone(self.offset())
        self.poll(service, self.message(LATER))
        self.settle()
        self.assertEqual((self.jobs(), self.notices(CHANGED)), ([], 1))
        self.assertEqual(self.offset(), LATER + 1)

    def test_failed_offset_write_does_not_repeat_the_refusal(self) -> None:
        self.prepare()
        service = self.controller()
        store, failures = service.state.set_bot_offset, [1]

        def fail_once(agent_id: str, value: int) -> None:
            if failures:
                failures.pop()
                raise sqlite3.OperationalError("database is locked")
            store(agent_id, value)

        with (
            patch.object(service.state, "set_bot_offset", fail_once),
            self.race(service.state._sessions_state, "open_empty_topic"),
        ):
            self.poll(service, self.message(LATER))
        self.assertEqual(failures, [])
        self.assert_refused(service, self.message(LATER))

    def test_known_disposition_wins_over_a_new_refusal(self) -> None:
        self.prepare()
        service = self.controller()
        opened = service.state._sessions_state.open_empty_topic

        def already_answered(*args: Any) -> object:
            self.connect()
            service.state.claim_message(CHAT_ID, LATER, observer_agent_id="codex")
            return opened(*args)

        with patch.object(service.state._sessions_state, "open_empty_topic", already_answered):
            self.poll(service, self.message(LATER))
        self.settle()
        self.assertEqual((self.offset(), self.jobs(), self.errors()), (LATER + 1, [], []))
        self.assertEqual(self.notices(CHANGED), 0)

    def test_uncommitted_admission_after_opening_the_topic_is_still_retried(self) -> None:
        """The Controller's own new session is not a changed recipient."""
        service = self.controller()
        fault = sqlite3.OperationalError("database is locked")
        with patch.object(service.state, "enqueue_provider_job", side_effect=fault):
            self.poll(service, self.message(LATER))
        self.assertIsNone(self.offset())
        self.poll(service, self.message(LATER))
        self.assertEqual([job[0] for job in self.jobs()], [LATER])
        self.assertEqual(self.offset(), LATER + 1)

    def test_messages_polled_after_connect_follow_the_activation_boundary(self) -> None:
        """REQ-WRITER-012; the early refusal survives a failed direct send."""
        self.prepare()
        service = self.controller()
        self.connect()
        with patch.object(service, "_send_text", side_effect=TelegramError("fictional outage")):
            self.poll(service, self.message(EARLIER), self.message(LATER))
        self.settle()
        self.assertEqual(self.jobs(), [(LATER, self.connected_session())])
        self.assertEqual((self.notices(PREDATES), self.notices(CHANGED)), (1, 0))
        self.assertEqual((self.offset(), self.errors()), (LATER + 1, []))

    def rotate(self, service: ProjectHubService) -> str:
        """A change other than /connect: the topic gets a plain new generation."""
        topic = service.state.find_topic(CHAT_ID, TOPIC)
        assert topic is not None
        active = service.state.active_session(topic.topic_id)
        assert active is not None
        with service.state._immediate_transaction():
            successor = service.state._sessions_state.rotate_active_session_in_transaction(
                topic.topic_id, expected_session_id=active.session_id
            )
        return successor.session_id

    def isolate(self) -> str:
        """The confirmed local isolation: a real Git worktree, on its own connection."""
        state = HubState.open(self.harness.config.state_path, codex_permission_profile=None)
        try:
            topic = state.find_topic(CHAT_ID, TOPIC)
            assert topic is not None
            isolate_topic(
                self.harness.config, state, topic, expected_session_id=self.connected_session()
            )
            active = state.active_session(topic.topic_id)
            assert active is not None
            return active.session_id
        finally:
            state.close()

    def prepare_isolation(self) -> None:
        self.reset()
        self.prepare()
        project = self.harness.registry.projects[0]
        self.harness.config = replace(
            self.harness.config, topic_worktree_projects=(project.project_id,)
        )
        author = ("-c", "user.name=Example", "-c", "user.email=example@example.com")
        subprocess.run(
            ("git", "-C", str(project.root), *author, "commit", "-qm", "Example", "--allow-empty"),
            check=True,
            capture_output=True,
            timeout=5,
        )

    def test_empty_topic_lost_to_connect_and_live_isolation_is_refused_once(self) -> None:
        """The Controller holds the input while the connected session is already archived."""
        for table in (None, "hub_blocker_outbox", "observed_messages"):
            for forwarded in (False, True):
                with self.subTest(failed_write=table, forwarded=forwarded):
                    self.prepare_isolation()
                    service = self.controller()
                    db = service.state._connection
                    opened = service.state._sessions_state.open_empty_topic
                    isolated: list[str] = []

                    def lost(*args: Any) -> object:
                        self.connect()
                        isolated.append(self.isolate())
                        return opened(*args)

                    batch = (self.message(LATER, forwarded=forwarded), self.message(NEXT))
                    if table is not None:
                        db.execute(
                            "CREATE TEMP TRIGGER fault BEFORE INSERT ON main."
                            + table
                            + " BEGIN SELECT RAISE(ABORT, 'fictional write fault'); END"
                        )
                    with patch.object(service.state._sessions_state, "open_empty_topic", lost):
                        self.poll(service, *batch)
                    if table is not None:
                        # Nothing is half-written, and the decision outlives the failure.
                        self.assertEqual((self.offset(), self.jobs()), (None, []))
                        for written in ("hub_blocker_outbox", "observed_messages"):
                            self.assertEqual(self.rows("SELECT 1 FROM " + written), [], written)
                        db.execute("DROP TRIGGER fault")
                        self.poll(service, *batch)
                    for _ in range(2):  # The second round follows a Telegram redelivery.
                        self.settle()
                        self.assertEqual((self.offset(), self.notices(CHANGED)), (NEXT + 1, 1))
                        self.assertEqual(self.jobs(), [(NEXT, isolated[0])])
                        self.assertEqual(self.rows("SELECT 1 FROM external_turn_excerpts"), [])
                        self.assertNotIn("update_error", [code for code, _ in self.errors()])
                        service.state.set_bot_offset("hub", LATER)
                        self.poll(service, *batch)
                    self.assertEqual(len(isolated), 1)

    def test_inline_topic_lost_to_another_writer_is_refused_visibly(self) -> None:
        """Inline input is claimed before the selection, so the Controller answers itself."""
        self.harness.config = replace(
            self.harness.config,
            hub_bot=None,
            dispatch_mode="inline",
            queue_runtime="embedded",
            outbox_runtime="controller",
            external_worker_agent_ids=(),
        )
        service = self.controller("codex")
        opened = service.state._sessions_state.open_empty_topic

        def lost(*args: Any) -> object:
            self.harness.select_topic_agent(TOPIC, "codex")
            return opened(*args)

        with patch.object(service.state._sessions_state, "open_empty_topic", lost):
            telegram = self.poll(service, self.message(LATER))
        self.assertEqual([html.startswith(CHANGED) for _, _, html in telegram.sent], [True])
        self.assertEqual(self.errors(), [])
        self.assertEqual(self.rows("SELECT 1 FROM turn_dispatches"), [])

    def test_another_session_change_after_connect_keeps_its_existing_handling(self) -> None:
        """An earlier completed /connect does not claim a later unrelated change."""
        for window in ("before bind", "at enqueue"):
            with self.subTest(window=window):
                self.reset()
                self.prepare()
                service = self.controller()
                self.connect()
                owner: Any = service if window == "before bind" else service.state
                name = (
                    "_reject_permission_changed_input"
                    if window == "before bind"
                    else "enqueue_provider_job"
                )
                original = getattr(owner, name)
                successors: list[str] = []

                def changed(*args: Any, **kwargs: Any) -> object:
                    successors.append(self.rotate(service))
                    return original(*args, **kwargs)

                with patch.object(owner, name, changed):
                    telegram = self.poll(service, self.message(LATER))
                self.settle()
                self.assertEqual(len(successors), 1)
                routed = [(LATER, successors[0])] if window == "before bind" else []
                self.assertEqual(self.jobs(), routed)
                answers = [html.startswith(REPLACED) for _, _, html in telegram.sent]
                self.assertEqual(answers, [] if routed else [True])
                self.assertEqual((self.offset(), self.errors()), (LATER + 1, []))
                self.assertEqual(self.notices(CHANGED), 0)

    def test_early_refusal_without_a_hub_bot_is_sent_by_the_controller(self) -> None:
        self.harness.config = replace(self.harness.config, hub_bot=None)
        self.harness.select_topic_agent(TOPIC, "codex")
        service = self.controller("codex")
        early = StateError("input_before_session_activation")
        with patch.object(CodexSessionOrigins, "require_admission", side_effect=early):
            telegram = self.poll(service, self.message(LATER))
        self.assertEqual([html.startswith(PREDATES) for _, _, html in telegram.sent], [True])
        self.assertEqual(self.jobs(), [])
        self.assertEqual(
            self.rows("SELECT message_id, observer_agent_id FROM observed_messages"),
            [(LATER, "codex")],
        )


if __name__ == "__main__":
    unittest.main()
