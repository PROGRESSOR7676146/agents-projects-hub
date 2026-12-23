"""The last accepted update and the last offset sent to Telegram are different facts."""

from __future__ import annotations

import os
import shutil
import sqlite3
import tempfile
import threading
import unittest
import uuid
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch

from hermes_codex_router.external_service import ExternalAgentService
from hermes_codex_router.service import ProjectHubService
from hermes_codex_router.state import HubState
from hermes_codex_router.telegram import TelegramError


class LastPollTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "state.db"
        self.state = HubState.open(self.path)
        self.addCleanup(self.state.close)

    def run_loop(self, actor, agent, batches, *, stop_on_update=False):
        service = cast(Any, object.__new__(actor))
        service.state = self.state
        service.config = SimpleNamespace(state_path=self.path)
        service.agent = SimpleNamespace(agent_id=agent, runtime=agent)
        service.ingress_identity = agent
        service.direct_messages_only = agent != "hub"
        service._health_process_start_marker = uuid.uuid4().hex
        service.supervisor = None
        service._group_ingress_polls = None
        service._start_embedded_queue_consumer = lambda: None
        service._start_controller_outbox_delivery = lambda: None
        service._publish_runtime_health = lambda **_: None
        service._publish_health = lambda **_: None
        service._stop = threading.Event()
        service.handle_update = lambda _: service.stop() if stop_on_update else True
        sent = []

        def poll(*, offset, timeout):
            sent.append(offset)
            batch = batches.pop(0)
            if not batches and not stop_on_update:
                service._stop.set()
            if isinstance(batch, TelegramError):
                raise batch
            return batch

        service.telegram = SimpleNamespace(updates=poll)
        service.run_forever()
        return sent

    def test_empty_poll_after_last_commit_can_prove_stop(self):
        for actor, name in ((ProjectHubService, "hub"), (ExternalAgentService, "opencode")):
            sent = self.run_loop(actor, name, [[{"update_id": 123456789}], []])
            self.assertEqual(sent, [None, 123456790])
            event = self.state.latest_runtime_event(name, "telegram_poll_stopped")
            assert event is not None
            self.assertRegex(str(event["detail"]), r"^[a-f0-9]{64}$")
            self.assertNotIn("123456790", str(event["detail"]))

    def test_stop_during_update_or_failed_final_poll_is_not_proof(self):
        for actor, name in ((ProjectHubService, "hub"), (ExternalAgentService, "opencode")):
            self.run_loop(
                actor, name, [[{"update_id": 21}, {"update_id": 22}]], stop_on_update=True
            )
            self.assertEqual(self.state.get_bot_offset(name), 22)
            self.assertIsNone(self.state.latest_runtime_event(name, "telegram_poll_stopped"))
            self.run_loop(
                actor,
                name,
                [[], TelegramError("failed", operation="poll", failure_class="network")],
            )
            self.assertIsNone(self.state.latest_runtime_event(name, "telegram_poll_stopped"))

    def test_event_failure_cannot_hold_up_normal_exit(self):
        original = self.state.record_runtime_event

        def record(*args, **kwargs):
            if args[2] == "telegram_poll_stopped":
                raise sqlite3.OperationalError("busy")
            original(*args, **kwargs)

        with patch.object(self.state, "record_runtime_event", side_effect=record):
            self.assertEqual(self.run_loop(ProjectHubService, "hub", [[]]), [None])
        self.assertIsNone(self.state.latest_runtime_event("hub", "telegram_poll_stopped"))


class PollingEvidenceTests(unittest.TestCase):
    def setUp(self):
        from scripts import hub_personal_polling as proof

        self.proof = proof
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.shared = Path(tmp.name) / "state.db"
        self.release = "b" * 40
        self.since = datetime.now(timezone.utc)
        self.legacy = {
            a: self.shared.with_name(f"state-{a}-dm.db") for a in ("opencode", "antigravity")
        }
        for path in (self.shared, *self.legacy.values()):
            if path != self.shared:
                shutil.copyfile(self.shared, path)
            with closing(HubState.open(path)) as state:
                for a in self.legacy:
                    state.set_bot_offset(a, 41 if path == self.shared else 52)

    def populate(self, personal, *, held=False):
        from hermes_codex_router.maintenance_ingress import poll_digest
        from hermes_codex_router.release_identity import ReleaseIdentity
        from hermes_codex_router.runtime_health import CONTROLLER_INSTANCE_ID

        self.pids = dict(hub=30, codex=31, opencode=32, antigravity=33)
        if personal:
            self.pids["claude"] = 34
        for agent, pid in self.pids.items():
            path = self.shared if personal else self.legacy.get(agent, self.shared)
            name = None if agent == "hub" else agent
            instance = CONTROLLER_INSTANCE_ID if not name else f"external-ingress-{agent}-dm"
            separate = path != self.shared
            marker = uuid.uuid4().hex
            now = datetime.now(timezone.utc)
            at = None if held else now
            with closing(HubState.open(path)) as state:
                state.upsert_runtime_health(
                    component="controller",
                    instance_id=instance,
                    runtime=name,
                    agent_id=name,
                    pid=pid,
                    process_start_marker=marker,
                    started_at=self.since,
                    heartbeat_at=now,
                    success_at=at,
                    transport_success_at=None if separate else at,
                    release_identity=ReleaseIdentity(
                        "0.1.0", self.release, self.since.isoformat(), True
                    ),
                )
                if not held:
                    offset = 52 if agent in self.legacy else None
                    state.record_runtime_event(
                        agent,
                        "info",
                        "telegram_poll_stopped",
                        poll_digest(agent, pid, marker, offset, now.isoformat()),
                    )
        return self.proof.pin(self.shared, personal=personal, pids=self.pids, sha=self.release)

    def edit(self, path, sql, *params):
        with closing(sqlite3.connect(path)) as db, db:
            self.assertGreater(db.execute(sql, params).rowcount, 0)

    def test_both_inventories_require_every_poll_and_effective_cursor(self):
        for personal in (False, True):
            cohort = self.populate(personal)
            self.proof.require_stopped(cohort, since=self.since)
            self.proof.require_polling(cohort, pids=self.pids, since=self.since)
            path = self.shared if personal else self.legacy["opencode"]
            self.edit(path, "DELETE FROM runtime_events WHERE component='opencode'")
            with self.assertRaisesRegex(ValueError, "receipt"):
                self.proof.require_stopped(cohort, since=self.since)
        cohort = self.populate(True)
        self.edit(
            self.legacy["opencode"],
            "UPDATE bot_offsets SET next_update_id=53 WHERE agent_id='opencode'",
        )
        with self.assertRaisesRegex(ValueError, "receipt"):
            self.proof.require_stopped(cohort, since=self.since)

    def test_held_heartbeat_replacement_and_late_success(self):
        cohort = self.populate(True, held=True)
        with self.assertRaises(ValueError):
            self.proof.require_polling(cohort, pids=self.pids, since=self.since)
        cohort = self.populate(True)
        for changed in (
            dict(self.pids, codex=30),
            dict(self.pids, claude=999),
            dict(self.pids, foreign=88),
        ):
            with self.assertRaises(ValueError):
                self.proof.require_polling(cohort, pids=changed, since=self.since)
        with self.assertRaises(ValueError):
            self.proof.require_polling(cohort, pids=self.pids, since=datetime.now(timezone.utc))
        self.edit(
            self.shared,
            "UPDATE runtime_health SET process_start_marker=? WHERE agent_id='claude'",
            uuid.uuid4().hex,
        )
        with self.assertRaises(ValueError):
            self.proof.require_stopped(cohort, since=self.since)
        with self.assertRaises(ValueError):
            self.proof.require_polling(cohort, pids=self.pids, since=self.since)

    def test_legacy_codex_cannot_borrow_controller_or_success_at(self):
        cohort = self.populate(False)
        self.edit(
            self.shared,
            "UPDATE runtime_health SET transport_success_at=NULL WHERE agent_id='codex'",
        )
        with self.assertRaises(ValueError):
            self.proof.require_polling(cohort, pids=self.pids, since=self.since)
        with self.assertRaises(ValueError):
            self.proof.require_stopped(cohort, since=self.since)

    def test_no_dirty_stale_future_failed_or_replaced_evidence(self):
        now = datetime.now(timezone.utc)
        for assignment in (
            "release_clean=0",
            "transport_consecutive_failures=1",
            "error_code='telegram_poll_failed'",
            "release_git_sha='" + "a" * 40 + "'",
            "transport_success_at='" + (now - timedelta(minutes=2)).isoformat() + "'",
            "transport_success_at='" + (now + timedelta(minutes=2)).isoformat() + "'",
        ):
            with self.subTest(assignment=assignment):
                cohort = self.populate(True)
                self.edit(
                    self.shared,
                    "UPDATE runtime_health SET " + assignment + " WHERE agent_id='opencode'",
                )
                with self.assertRaises(ValueError):
                    self.proof.require_polling(cohort, pids=self.pids, since=self.since)
        cohort = self.populate(True)
        original = self.legacy["antigravity"]
        copy = original.with_suffix(".copy")
        copy.write_bytes(original.read_bytes())
        copy.chmod(0o600)
        os.replace(copy, original)
        with self.assertRaises(ValueError):
            self.proof.require_stopped(cohort, since=self.since)

    def test_incomplete_or_older_receipts_cannot_reopen(self):
        cohort = self.populate(True)
        with self.assertRaises(ValueError):
            self.proof.require_stopped(
                replace(cohort, readers=cohort.readers[:-1]), since=self.since
            )
        with self.assertRaises(ValueError):
            self.proof.require_stopped(cohort, since=datetime.now(timezone.utc))
        self.edit(self.shared, "UPDATE runtime_events SET detail='other' WHERE component='claude'")
        with self.assertRaises(ValueError):
            self.proof.require_stopped(cohort, since=self.since)
