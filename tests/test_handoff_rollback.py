"""Release and recovery admission over real Hub state, never a production database."""

import json
import shutil
import sqlite3
import unittest
from contextlib import closing
from unittest.mock import patch

from hermes_codex_router.custom_choice_wait import close_wait
from scripts import hub_deploy as deploy
from tests import test_hub_deploy as windows
from tests import test_paired_handoff as pairs
from tests import test_session_handoff as fixture


class RetainedTests(unittest.TestCase):
    def setUp(self):
        self.o = pairs.PairTests("test_author_custom_wait_no_leak_to_other_agent")
        self.o.setUp()
        self.addCleanup(self.o.doCleanups)
        self.db = self.o.service.config.state_path
        self.o.card()
        self.compat = deploy.handoff

    def check(self):
        self.compat.require_readable(self.db, "legacy")

    def test_selection_wait_and_closeout_need_a_reader_until_complete(self):
        o = self.o
        self.check()
        o.click(1, first=True)
        with self.assertRaisesRegex(ValueError, "paired"):
            self.check()
        o.click(-1)
        o.restart()
        with self.assertRaisesRegex(ValueError, "paired"):
            self.check()
        self.compat.require_readable(self.db, "reader")
        self.compat.require_readable(self.db, "writer")
        msg = o.variant_message("Do this")
        self.assertTrue(o.variant(msg))
        o.complete("codex", "Saved files.\nЗавершение подтверждаю.")
        self.assertFalse(deploy._busy({"state_db": self.db}))
        with self.assertRaisesRegex(ValueError, "paired"):
            self.check()
        o.check_success("claude", msg.text)
        with self.assertRaisesRegex(ValueError, "paired"):
            self.check()
        o.complete("claude", "Done.")
        self.check()

    def test_a_side_choice_on_an_archived_source_is_history(self):
        o = self.o
        o.click(1, first=True)
        o.state.activate_agent(o.topic_id, "claude", o.s2.model, o.s2.effort)
        o.state.new_active_session(o.topic_id, expected_session_id=o.s2.session_id)
        self.assertEqual(o.state.get_session(o.s2.session_id).status, "archived")
        self.check()

    def test_closed_wait_is_history_and_incomplete_proof_is_not_clear(self):
        o = self.o
        o.click(1, first=True)
        o.click(-1)
        close_wait(o.state, fixture.CHAT, fixture.THREAD, o.card_id, observer="hub")
        self.check()
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute(
                "DELETE FROM runtime_checkpoints WHERE checkpoint_key GLOB 'pair-choice:*:owner'"
            )
        with self.assertRaisesRegex(ValueError, "paired"):
            self.check()

    def test_missing_choice_rows_cannot_turn_an_active_pair_into_an_ordinary_wait(self):
        self.o.click(1, first=True)
        self.o.click(-1)
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("DELETE FROM runtime_checkpoints WHERE checkpoint_key GLOB 'pair-choice:*'")
        with self.assertRaisesRegex(ValueError, "paired"):
            self.check()

    def test_older_writer_cannot_use_the_pre_pair_release_for_rollback(self):
        for version in ("0.11.54", "0.11.55"):
            with self.assertRaisesRegex(ValueError, "paired"):
                self.compat.require_transition(
                    self.db, "legacy", self.compat.mode({"package_version": version})
                )
        self.compat.require_transition(self.db, "legacy", "reader")
        self.compat.require_transition(self.db, "reader", "writer")
        with self.assertRaises(ValueError):
            self.compat.mode({"package_version": "1.2.3", "paired_handoff": True})

    def test_old_reader_refuses_an_unknown_or_incomplete_state_shape(self):
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("ALTER TABLE observed_callbacks RENAME TO unknown_callbacks")
        with self.assertRaisesRegex(ValueError, "paired"):
            self.check()


class SingleTests(unittest.TestCase):
    def test_ordinary_wait_does_not_block_rollback(self):
        o = fixture.PressTests(
            "test_next_text_opens_the_successor_with_options_and_the_variant_verbatim"
        )
        o.setUp()
        self.addCleanup(o.doCleanups)
        job, control = o.answer("Notes.\n[[handoff: One | Two]]")
        o.custom_press(job, control, index=3)
        deploy.handoff.require_readable(o.service.config.state_path, "legacy")
        self.assertTrue(o.variant(o.variant_message("Continue")))


class WindowTests(windows.WindowFixture):
    def setUp(self):
        super().setUp()
        for tag, sha in (("v1.0.0", self.old_sha), ("v2.0.0", self.new_sha)):
            shutil.rmtree(self.assets / tag)
            self.make_assets(tag, sha, schema=63, explicit_artifact_loss_declaration=True)
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("PRAGMA user_version=63")
            db.execute(
                "CREATE TABLE runtime_checkpoints (checkpoint_key TEXT, integer_value INTEGER)"
            )
            db.execute("CREATE TABLE observed_callbacks (callback_id TEXT)")
            db.execute("ALTER TABLE provider_jobs ADD COLUMN idempotency_key TEXT")
        old = deploy.discover_installation(self.install, self.runner, lambda *_: True, lambda _: 0)
        new = deploy.prepare_stage(self.install, old, "v2.0.0", self.runner)
        self.plan = deploy.create_plan(self.install, old, new, self.runner)
        self.candidate = "reader"
        real = self.window_runner

        def info(argv, **kwargs):
            result = real(argv, **kwargs)
            if "release-info" in argv:
                value = json.loads(result.stdout)
                if value["git_sha"] == self.old_sha:
                    value["package_version"] = "0.11.53"
                else:
                    value["paired_handoff"] = self.candidate
                result.stdout = json.dumps(value)
            return result

        self.window_runner = info

    def inject(self):
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("INSERT INTO runtime_checkpoints VALUES ('handoff-close:example',1)")

    def test_writer_with_old_fallback_is_refused_before_stops(self):
        self.candidate = "writer"
        with self.assertRaisesRegex(ValueError, "paired"):
            self.execute()
        self.assertEqual(self.manager.calls, [])

    def test_pending_at_admission_has_no_effects(self):
        self.inject()
        with self.assertRaisesRegex(ValueError, "paired"):
            self.execute()
        self.assertEqual(self.manager.calls, [])

    def test_manual_return_leaves_compatible_reader_running(self):
        record = self.execute()
        self.assertEqual(record["outcome"], "ACCEPTED")
        before = list(self.manager.calls)
        self.inject()
        result = deploy.rollback_window(
            self.install, record["id"], self.manager, self.window_runner, self.sleeps.append
        )
        self.assertEqual(result["outcome"], "RECOVERY_REQUIRED")
        self.assertEqual(self.manager.calls, before)

    def test_arrival_during_stop_is_checked_before_old_ingress(self):
        real = self.manager.stop

        def stop(unit):
            real(unit)
            if unit == "controller.service":
                self.inject()

        with patch.object(self.manager, "stop", side_effect=stop):
            result = self.execute()
        self.assertEqual(result["outcome"], "RECOVERY_REQUIRED")
        self.assertNotIn(("start", "controller.service"), self.manager.calls)
