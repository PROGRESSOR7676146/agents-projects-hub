"""Release and recovery admission over real Hub state, never a production database."""

import json
import shutil
import sqlite3
import unittest
from contextlib import closing
from unittest.mock import patch

from hermes_codex_router.custom_choice_wait import close_wait, open_wait, pending_card
from hermes_codex_router.session_handoff import handoff_binding, handoff_part_html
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

    def test_project_entry_waits_for_the_text_and_the_delivered_closeout(self):
        o = self.o
        o.click(1, first=True)
        o.click(-1)
        o.restart()

        def held():
            before = list(o.state._connection.iterdump())
            for source in ("writer", "reader"):
                with self.assertRaisesRegex(ValueError, "project routing"):
                    self.compat.require_transition(self.db, source, "project-reader")
            self.assertEqual(list(o.state._connection.iterdump()), before)

        held()
        msg = o.variant_message("Do this")
        self.assertTrue(o.variant(msg))
        o.complete("codex", "Saved files.\nЗавершение подтверждаю.")
        self.assertFalse(deploy._busy({"state_db": self.db}))
        held()  # Next poll can change one topic even after the report was delivered.
        o.check_success("claude", msg.text)
        o.complete("claude", "Done.")
        self.compat.require_transition(self.db, "reader", "project-reader")

    def test_current_opening_per_topic_not_historical_marks(self):
        state = self.o.state
        one = (fixture.CHAT, fixture.THREAD)
        two = (fixture.CHAT - 1, fixture.THREAD)
        state.observe_topic(project_id="other", chat_id=two[0], thread_id=two[1], title="Other")
        for topic in (one, two):
            open_wait(state, *topic, 11, observer="hub")
            open_wait(state, *topic, 12, observer="hub")
        close_wait(state, *one, 12, observer="hub")
        with self.assertRaisesRegex(ValueError, "project routing"):
            self.compat.require_transition(self.db, "reader", "project-reader")
        close_wait(state, *two, 12, observer="hub")
        self.compat.require_transition(self.db, "reader", "project-reader")
        open_wait(state, *one, 12, observer="hub")
        with self.assertRaisesRegex(ValueError, "project routing"):
            self.compat.require_transition(self.db, "reader", "project-reader")
        self.assertEqual(pending_card(state, *one), 12)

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

    def test_project_mode_cannot_be_inferred_from_a_migration_rollback(self):
        for fallback in ("reader", "project-reader"):
            with self.assertRaisesRegex(ValueError, "same-schema"):
                self.compat.require_transition(self.db, fallback, "project-reader", migrating=True)
        with self.assertRaisesRegex(ValueError, "rollback window"):
            self.compat.require_transition(self.db, "project-reader", "reader")

    def test_topic_reader_requires_its_own_same_schema_entry_and_return_window(self):
        for previous in ("reader", "project-reader", "topic-reader"):
            with self.assertRaisesRegex(ValueError, "same-schema"):
                self.compat.require_transition(self.db, previous, "topic-reader", migrating=True)
        with self.assertRaisesRegex(ValueError, "rollback window"):
            self.compat.require_transition(self.db, "topic-reader", "project-reader")

    def test_migration_keeps_topic_routing_only_when_all_three_runtimes_prove_it(self):
        topic = "topic-reader"
        self.compat.require_transition(self.db, topic, topic, migrating=True, installed=topic)
        modes = ("legacy", "reader", "writer", "project-reader", topic, None)
        for installed in modes:
            for rollback in modes[:-1]:
                for candidate in modes[:-1]:
                    triple = (installed, rollback, candidate)
                    if triple == (topic, topic, topic):
                        continue
                    if not {topic, "project-reader"} & set(triple):
                        continue
                    with (
                        self.subTest(installed=installed, rollback=rollback, candidate=candidate),
                        self.assertRaisesRegex(ValueError, "same-schema"),
                    ):
                        self.compat.require_transition(
                            self.db, rollback, candidate, migrating=True, installed=installed
                        )
        # Never assumed for a same-schema window, whose previous is the live runtime.
        with self.assertRaisesRegex(ValueError, "installed"):
            self.compat.require_transition(self.db, topic, topic, installed=topic)

    def test_project_return_refuses_a_closeout_that_can_change_one_selection(self):
        self.o.click(1, first=True)
        self.o.click(1)
        with self.assertRaisesRegex(ValueError, "project routing"):
            self.compat.require_readable(self.db, "project-reader")

    def test_active_side_without_a_text_wait_only_excludes_a_legacy_fallback(self):
        self.o.click(1, first=True)
        self.compat.require_transition(self.db, "reader", "project-reader")
        with self.assertRaisesRegex(ValueError, "project routing"):
            self.compat.require_transition(self.db, "legacy", "project-reader")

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
        db = o.service.config.state_path
        for source in ("legacy", "reader", "writer"):
            with self.assertRaisesRegex(ValueError, "project routing"):
                deploy.handoff.require_transition(db, source, "project-reader")
        deploy.handoff.require_transition(db, "legacy", "reader")
        deploy.handoff.require_transition(db, "project-reader", "project-reader")
        deploy.handoff.require_readable(db, "project-reader")
        self.assertTrue(o.variant(o.variant_message("Continue")))
        deploy.handoff.require_transition(db, "legacy", "project-reader")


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
        self.previous = None
        real = self.window_runner

        def info(argv, **kwargs):
            result = real(argv, **kwargs)
            if "release-info" in argv:
                value = json.loads(result.stdout)
                if value["git_sha"] == self.old_sha:
                    if self.previous:
                        value["paired_handoff"] = self.previous
                    else:
                        value["package_version"] = "0.11.53"
                else:
                    value["paired_handoff"] = self.candidate
                result.stdout = json.dumps(value)
            return result

        self.window_runner = info

    def inject(self):
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("INSERT INTO runtime_checkpoints VALUES ('handoff-close:example',1)")

    def inject_wait(self):
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("INSERT INTO observed_callbacks VALUES ('hwait:-1:2:3:0')")

    def test_topic_reader_preserves_wait_and_refuses_unsafe_project_return(self):
        self.previous = "project-reader"
        self.candidate = "topic-reader"
        self.inject_wait()
        record = self.execute()
        self.assertEqual(record["outcome"], "ACCEPTED")
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("CREATE TABLE topics(project_id,chat_id,thread_id,active_agent_id)")
            db.executemany(
                "INSERT INTO topics VALUES ('example',-1,?,?)", [(2, "codex"), (3, "claude")]
            )
        before = list(self.manager.calls)

        def rollback():
            return deploy.rollback_window(
                self.install, record["id"], self.manager, self.window_runner, self.sleeps.append
            )

        self.assertEqual(rollback()["outcome"], "RECOVERY_REQUIRED")
        self.assertEqual(self.manager.calls, before)
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("INSERT INTO observed_callbacks VALUES ('hwend:-1:2:3:0')")
        self.assertEqual(rollback()["outcome"], "ROLLED_BACK")
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(
                db.execute("SELECT COUNT(DISTINCT active_agent_id) FROM topics").fetchone()[0], 2
            )

    def test_project_reader_refuses_wait_before_stops_and_accepts_after_close(self):
        self.previous = "reader"
        self.candidate = "project-reader"
        self.inject_wait()
        with self.assertRaisesRegex(ValueError, "project routing"):
            self.execute()
        self.assertEqual(self.manager.calls, [])
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("INSERT INTO observed_callbacks VALUES ('hwend:-1:2:3:0')")
        self.assertEqual(self.execute()["outcome"], "ACCEPTED")

    def check_late_wait_return(self):
        self.candidate = "project-reader"
        real = self.manager.stop
        injected = False

        def stop(unit):
            nonlocal injected
            real(unit)
            if unit == "controller.service" and not injected:
                self.inject_wait()
                injected = True

        with patch.object(self.manager, "stop", side_effect=stop):
            result = self.execute()
        self.assertEqual(result["outcome"], "ROLLED_BACK")
        self.assertFalse(any("backup" in call for call in self.calls))
        self.assertIn(("start", "controller.service"), self.manager.calls)
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(
                db.execute("SELECT * FROM observed_callbacks").fetchall(), [("hwait:-1:2:3:0",)]
            )

    def test_late_wait_restores_previous_reader_before_candidate_files_or_start(self):
        self.previous = "reader"
        self.check_late_wait_return()

    def test_late_ordinary_wait_can_reopen_the_legacy_controller_with_proof(self):
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute(
                "CREATE TABLE telegram_outbox (outbox_id, chat_id TEXT, thread_id TEXT, job_id)"
            )
            db.execute("INSERT INTO telegram_outbox VALUES (1,'-1','2','example')")
            db.execute(
                "CREATE TABLE telegram_outbox_parts (outbox_id, telegram_message_id TEXT, delivered_at, telegram_html)"
            )
            db.execute(
                "INSERT INTO telegram_outbox_parts VALUES (1,'3',1,?)",
                (handoff_part_html(("One",), handoff_binding("example")),),
            )
        self.check_late_wait_return()
        deploy.handoff.require_readable(self.db, "legacy")

    def test_manual_rollback_does_not_require_an_unanswered_project_wait_to_close(self):
        self.previous = "reader"
        self.candidate = "project-reader"
        record = self.execute()
        self.assertEqual(record["outcome"], "ACCEPTED")
        self.inject_wait()
        result = deploy.rollback_window(
            self.install, record["id"], self.manager, self.window_runner, self.sleeps.append
        )
        self.assertEqual(result["outcome"], "ROLLED_BACK")
        with self.assertRaisesRegex(ValueError, "project routing"):
            deploy.handoff.require_transition(self.db, "reader", "project-reader")

    def test_unknown_wait_evidence_is_not_empty(self):
        self.previous = "reader"
        self.candidate = "project-reader"
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("DROP TABLE observed_callbacks")
        with self.assertRaisesRegex(ValueError, "project routing"):
            self.execute()
        self.assertEqual(self.manager.calls, [])

    def migration(self, installed, rollback, candidate):
        for tag in ("v2.0.0", "v3.0.0"):
            shutil.rmtree(self.assets / tag, ignore_errors=True)
        self.make_assets("v2.0.0", self.new_sha, schema=64, explicit_artifact_loss_declaration=True)
        self.make_assets("v3.0.0", "d" * 40, schema=64, explicit_artifact_loss_declaration=False)
        modes = {self.old_sha: installed, self.new_sha: candidate, "d" * 40: rollback}
        real = self.window_runner

        def info(argv, **kwargs):
            result = real(argv, **kwargs)
            if "release-info" in argv:
                value = json.loads(result.stdout)
                value["paired_handoff"] = modes[value["git_sha"]]
                result.stdout = json.dumps(value)
            return result

        old = deploy.discover_installation(self.install, self.runner, lambda *_: True, lambda _: 0)
        new = deploy.prepare_stage(
            self.install, old, "v2.0.0", self.runner, rollback_release="v3.0.0"
        )
        self.plan = deploy.create_plan(self.install, old, new, self.runner)

        def commit_on_wait(seconds):
            self.sleeps.append(seconds)
            with closing(sqlite3.connect(self.db)) as db:
                db.execute("PRAGMA user_version=64")

        return deploy.apply_window(
            self.install,
            self.plan,
            self.manager,
            info,
            commit_on_wait,
            load=lambda: 0,
        )

    def test_topic_routing_migration_with_three_topic_readers_is_admitted(self):
        self.inject_wait()  # An open topic wait stays readable by every topic reader.
        record = self.migration("topic-reader", "topic-reader", "topic-reader")
        self.assertEqual(record["outcome"], "ACCEPTED", record)
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 64)

    def test_migration_refuses_unproven_installed_routing_before_stops(self):
        for installed in ("project-reader", "reader"):
            with self.subTest(installed=installed):
                with self.assertRaisesRegex(ValueError, "same-schema"):
                    self.migration(installed, "topic-reader", "topic-reader")
                self.assertEqual(self.manager.calls, [])
        with self.assertRaisesRegex(ValueError, "same-schema"):
            self.migration("topic-reader", "project-reader", "topic-reader")
        self.assertEqual(self.manager.calls, [])

    def test_migration_cannot_leave_installed_project_routing(self):
        with self.assertRaisesRegex(ValueError, "same-schema"):
            self.migration("project-reader", "reader", "reader")
        self.assertEqual(self.manager.calls, [])

    def test_migration_refuses_installed_release_without_a_known_capability(self):
        with self.assertRaisesRegex(ValueError, "capability"):
            self.migration(True, "topic-reader", "topic-reader")
        self.assertEqual(self.manager.calls, [])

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
