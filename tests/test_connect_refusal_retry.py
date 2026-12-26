"""A refusal decided because of /connect outlives its own failed write.

The connected session is archived by topic isolation before the retained update is
retried, so the database no longer shows the conflict. Fixtures are fictional.
"""

from __future__ import annotations

import unittest
from functools import partial
from typing import Any
from unittest.mock import patch

from hermes_codex_router.service import ProjectHubService

# The module, not the class: importing the class would run its tests here again.
from tests import test_connect_first_message as connect

LATER, NEXT = connect.LATER, connect.NEXT


class ConnectRefusalRetryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.world = connect.ConnectFirstMessageTests()
        self.addCleanup(self.world.doCleanups)
        self.world.setUp()

    def prepare(self) -> ProjectHubService:
        """An occupied topic, opted in to isolation, with /connect about to finish."""
        with patch.object(self.world, "prepare", partial(self.world.prepare, prior=True)):
            self.world.prepare_isolation()
        return self.world.controller()

    def batch(self, *, forwarded: bool) -> tuple[dict[str, object], dict[str, object]]:
        return self.world.message(LATER, forwarded=forwarded), self.world.message(NEXT)

    def fail_writes(self, service: ProjectHubService, table: str) -> None:
        # A TEMP trigger exists only on the Controller's own connection.
        service.state._connection.execute(
            "CREATE TEMP TRIGGER fault BEFORE INSERT ON main."
            + table
            + " BEGIN SELECT RAISE(ABORT, 'fictional write fault'); END"
        )

    def assert_nothing_written(self) -> None:
        self.assertEqual((self.world.offset(), self.world.jobs()), (None, []))
        for table in ("hub_blocker_outbox", "observed_messages", "external_turn_excerpts"):
            self.assertEqual(self.world.rows("SELECT 1 FROM " + table), [], table)

    def assert_refused_once(
        self, service: ProjectHubService, successor: str, *, forwarded: bool
    ) -> None:
        """One durable refusal, no work or context from it, and an ordinary next input."""
        world = self.world
        for _ in range(2):  # The second round follows a Telegram redelivery.
            world.settle()
            self.assertEqual(world.jobs(), [(NEXT, successor)])
            self.assertEqual(world.rows("SELECT 1 FROM external_turn_excerpts"), [])
            self.assertEqual(
                world.rows(
                    "SELECT reply_to_message_id FROM hub_blocker_outbox "
                    "WHERE event_key LIKE 'input_refused:%'"
                ),
                [(LATER,)],
            )
            self.assertEqual((world.offset(), world.notices(connect.CHANGED)), (NEXT + 1, 1))
            self.assertNotIn("update_error", [code for code, _ in world.errors()])
            service.state.set_bot_offset("hub", LATER)
            world.poll(service, *self.batch(forwarded=forwarded))

    def retry_after_isolation(self, service: ProjectHubService, *, forwarded: bool) -> None:
        self.assert_nothing_written()
        successor = self.world.isolate()
        service.state._connection.execute("DROP TRIGGER fault")
        self.world.poll(service, *self.batch(forwarded=forwarded))
        self.assert_refused_once(service, successor, forwarded=forwarded)

    def test_replaced_occupied_session_stays_refused_after_isolation(self) -> None:
        # Admission meets the conflict as a failed result or as a raised error.
        for window in ("reject_changed_codex_input", "reject_blocked_provider_input"):
            for table in ("hub_blocker_outbox", "observed_messages"):
                with self.subTest(window=window, failed_write=table):
                    service = self.prepare()
                    self.fail_writes(service, table)
                    enqueue = service._enqueue_provider_turn

                    def replaced(**kwargs: Any) -> bool:
                        # The input is already bound to the old generation.
                        with self.world.race(service.state, window):
                            return enqueue(**kwargs)

                    with patch.object(service, "_enqueue_provider_turn", replaced):
                        self.world.poll(service, *self.batch(forwarded=False), limit=1)
                    self.retry_after_isolation(service, forwarded=False)

    def test_forwarded_text_stays_refused_after_isolation(self) -> None:
        for table in ("hub_blocker_outbox", "observed_messages"):
            with self.subTest(failed_write=table):
                service = self.prepare()
                self.fail_writes(service, table)
                with self.world.race(service.state, "record_forwarded_quote"):
                    self.world.poll(service, *self.batch(forwarded=True), limit=1)
                self.retry_after_isolation(service, forwarded=True)

    def test_forwarded_text_stays_refused_when_isolation_precedes_the_write(self) -> None:
        """The forward's own transaction already proved the conflict."""
        service = self.prepare()
        refuse = service._refuse_if_connected
        successors: list[str] = []

        def isolated_first(*args: Any) -> bool | None:
            if not successors:
                successors.append(self.world.isolate())
            return refuse(*args)

        with (
            patch.object(service, "_refuse_if_connected", isolated_first),
            self.world.race(service.state, "record_forwarded_quote"),
        ):
            self.world.poll(service, *self.batch(forwarded=True))
        self.assertEqual(len(successors), 1)
        self.assert_refused_once(service, successors[0], forwarded=True)


if __name__ == "__main__":
    unittest.main()
