"""A refused input is still answered when only the Controller can send the notice.

The Controller polls through its real loop with fictional transports.
"""

from __future__ import annotations

import sqlite3
import unittest
from contextlib import closing
from dataclasses import replace
from typing import Any, Callable, cast
from unittest.mock import patch

from hermes_codex_router.hub_config import HubConfig
from hermes_codex_router.personal_chats import PERSONAL_BASE
from hermes_codex_router.service import ProjectHubService

# The modules, not their test classes: importing a class would run its tests here again.
from tests import test_connect_first_message as connect
from tests import test_connect_inline_refusal as inline
from tests.fault_matrix_support import CHAT_ID, OWNER_ID
from tests.test_ingress_acceptance import ControlledStop

LOST, TOPIC = connect.LATER, connect.TOPIC
REFUSAL = f"input_refused:{CHAT_ID}:{LOST}"


class ControllerRefusalTests(unittest.TestCase):
    def setUp(self) -> None:
        self.world = connect.ConnectFirstMessageTests()
        self.addCleanup(self.world.doCleanups)
        self.reset()

    def reset(self) -> None:
        self.world.setUp()
        self.sent: list[str] = []

    def compatible(self) -> HubConfig:
        return replace(self.world.harness.config, hub_bot=None, outbox_runtime="controller")

    def controller(self, config: HubConfig | None = None) -> ProjectHubService:
        """A Controller process: its own connection and no memory of another one.

        The harness skips the constructor, which refuses this configuration once the
        database holds a connected session. Only the /connect cases depend on that.
        """
        service = self.world.controller("codex")
        service.config = config or self.compatible()
        return service

    def poll(
        self,
        service: ProjectHubService,
        *updates: dict[str, object],
        faults: tuple[BaseException, ...] = (),
    ) -> inline.FaultyTelegram:
        """Run the real loop until Telegram has no more updates."""
        service._stop = cast(Any, ControlledStop())
        telegram = inline.FaultyTelegram(service, list(updates), 3)
        telegram.faults = list(faults)
        service.telegram = cast(Any, telegram)
        try:
            service.run_forever()
        finally:
            self.sent += [html for _, _, html in telegram.sent]
        return telegram

    def before(self, owner: object, name: str, action: Callable[[], None]) -> Any:
        """Run ``action`` once, immediately before the first ``owner.name`` call."""
        original, pending = getattr(owner, name), [action]

        def wrapped(*args: object, **kwargs: object) -> object:
            if pending:
                pending.pop()()
            return original(*args, **kwargs)

        return patch.object(owner, name, wrapped)

    def connect(self) -> None:
        """/connect finishes, then its sender is gone: it must not answer for the Controller."""
        self.world.connect()
        self.world.stop_sender()

    def refuse(self, cause: str) -> None:
        """One Controller loses the recipient, and its first send is rejected."""
        if cause != "empty topic lost":
            self.world.prepare(prior=cause == "session replaced by connect")
        service = self.controller()
        message = self.world.message(LOST)
        if cause == "session replaced by connect":
            enqueue = service._enqueue_provider_turn

            def replaced(**kwargs: Any) -> bool:
                # The input is already bound to the old generation.
                with self.before(service.state, "reject_changed_codex_input", self.connect):
                    return enqueue(**kwargs)

            race = patch.object(service, "_enqueue_provider_turn", replaced)
        else:
            race = self.before(
                service.state._sessions_state,
                "open_empty_topic",
                self.connect
                if cause == "empty topic connected"
                else lambda: self.world.harness.select_topic_agent(TOPIC, "codex"),
            )
        with race:
            telegram = self.poll(service, message, faults=(inline.REJECTED,))
        self.assertEqual((telegram.attempts, self.sent), (1, []))
        self.assertEqual(self.notice(REFUSAL), ("pending", 1))
        service.close()

    def write(self, sql: str, *values: object) -> None:
        db = sqlite3.connect(self.world.harness.config.state_path, timeout=5)
        try:
            with db:
                db.execute(sql, values)
        finally:
            db.close()

    def make_due(self) -> None:
        self.write(
            "UPDATE hub_blocker_outbox SET available_at=? WHERE status='pending'", inline.PAST
        )

    def leave_notice(self, key: str, chat: int = CHAT_ID) -> None:
        """An older due notice of another kind or from another process."""
        self.write(
            "INSERT INTO hub_blocker_outbox (outbox_id,event_key,kind,chat_id,thread_id,"
            "telegram_html,status,available_at,created_at,updated_at) "
            "VALUES (?,?,'rejected',?,1,'foreign','pending',?,?,?)",
            *(key, key, chat, inline.PAST, inline.PAST, inline.PAST),
        )

    def notice(self, key: str) -> tuple[Any, ...]:
        ((status, attempts),) = self.world.rows(
            "SELECT status, attempt_count FROM hub_blocker_outbox WHERE event_key=?", key
        )
        return status, attempts

    def assert_never_queued(self) -> None:
        self.assertEqual(self.world.jobs(), [])
        self.assertEqual(self.world.rows("SELECT 1 FROM turn_dispatches"), [])
        self.assertEqual(self.world.rows("SELECT message_id FROM observed_messages"), [(LOST,)])

    def test_failed_first_send_is_recovered_once_after_restart(self) -> None:
        for cause in (
            "empty topic lost",
            "empty topic connected",
            "session replaced by connect",
        ):
            with self.subTest(cause=cause):
                self.reset()
                self.refuse(cause)
                self.make_due()
                service = self.controller()
                self.poll(service)
                self.assertEqual(self.notice(REFUSAL), ("delivered", 2))

                # Neither time nor a Telegram redelivery repeats or executes it.
                self.make_due()
                service.state.set_bot_offset("codex", LOST)
                self.poll(service, self.world.message(LOST))
                self.assertEqual(len(self.sent), 1)
                self.assertTrue(self.sent[0].startswith(connect.CHANGED))
                self.assert_never_queued()

    def test_older_notices_of_other_kinds_are_not_sent(self) -> None:
        self.world.controller("codex").close()  # Creates the database.
        keys = ("held:example-job", "blocked:example-input")
        for key in keys:
            self.leave_notice(key)
        self.refuse("empty topic lost")
        self.make_due()
        self.poll(self.controller())
        self.assertEqual(self.notice(REFUSAL), ("delivered", 2))
        self.assertNotIn("foreign", self.sent)
        for key in keys:
            self.assertEqual(self.notice(key), ("pending", 0), key)

    def test_external_sender_without_hub_retries_only_refusals_in_polling(self) -> None:
        """Even a mixed queue leaves this notice to the compatibility ingress."""
        for mixed in (False, True):
            with self.subTest(mixed=mixed):
                self.reset()
                harness = self.world.harness
                config = harness.config
                harness.config = replace(
                    config,
                    hub_bot=None,
                    agents=tuple(
                        replace(agent, token_file=harness.base / f"unused-{agent.agent_id}")
                        for agent in config.agents
                    ),
                    external_worker_agent_ids=(
                        ("codex",) if mixed else config.external_worker_agent_ids
                    ),
                )

                def start() -> ProjectHubService:
                    with (
                        patch(
                            "hermes_codex_router.service.read_telegram_token", return_value="fake"
                        ),
                        patch("hermes_codex_router.service.TelegramBotApi"),
                    ):
                        return ProjectHubService(harness.config)

                with closing(start()) as first:
                    if mixed:
                        self.leave_notice("held:example-job")
                    with self.before(
                        first.state._sessions_state,
                        "open_empty_topic",
                        lambda: harness.select_topic_agent(TOPIC, "codex"),
                    ):
                        failed = self.poll(
                            first, self.world.message(LOST), faults=(inline.REJECTED,)
                        )
                    self.assertEqual((failed.attempts, self.sent), (1, []))
                    self.assertEqual(self.notice(REFUSAL), ("pending", 1))

                self.make_due()
                with closing(harness.sender()) as sender:
                    sender.run_cycle()
                self.assertEqual(self.notice(REFUSAL), ("pending", 1))
                with closing(start()) as restarted:
                    delivered = self.poll(restarted)
                    self.assertEqual(self.notice(REFUSAL), ("delivered", 2))
                    self.assertEqual(len(self.sent), 1)
                    self.assertEqual(delivered.sent, [(CHAT_ID, TOPIC, self.sent[0])])
                    self.assertTrue(self.sent[0].startswith(connect.CHANGED))
                    restarted.state.set_bot_offset("codex", LOST)
                    self.poll(restarted, self.world.message(LOST))
                    self.assertEqual(len(self.sent), 1)
                    self.assert_never_queued()
                    if mixed:
                        self.assertEqual(self.notice("held:example-job"), ("pending", 0))

    def test_no_hub_polling_covers_native_dm_but_not_another_bots_workspace(self) -> None:
        config = replace(
            self.world.harness.config, hub_bot=None, direct_message_project_id="example-project"
        )
        with closing(self.controller(config)) as service:
            personal = f"input_refused:{PERSONAL_BASE}:1"
            direct = f"input_refused:{OWNER_ID}:2"
            self.leave_notice(personal, PERSONAL_BASE)
            self.leave_notice(direct, OWNER_ID)
            self.assertEqual(self.poll(service).sent, [(OWNER_ID, 1, "foreign")])
            self.assertEqual(self.poll(service).attempts, 0)
            self.assertEqual(self.notice(personal), ("pending", 0))
            self.assertEqual(self.notice(direct), ("delivered", 1))

    def test_polling_loop_leaves_refusals_to_another_consumer(self) -> None:
        """The external sender and the embedded consumer keep their own delivery."""
        self.world.controller("codex").close()
        self.leave_notice(REFUSAL)
        compatible = self.compatible()
        for name, config in (
            ("external sender", self.world.harness.config),
            ("embedded consumer", replace(compatible, external_worker_agent_ids=("codex",))),
        ):
            with self.subTest(consumer=name):
                service = self.controller(config)
                with patch.object(service, "_start_embedded_queue_consumer"):
                    self.assertEqual(self.poll(service).attempts, 0)
                self.assertEqual(self.notice(REFUSAL), ("pending", 0))


if __name__ == "__main__":
    unittest.main()
