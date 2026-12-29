"""A personal switch keeps the reader qualified for the running schema."""

import json
import sqlite3
import unittest
from contextlib import closing

from scripts import hub_deploy as d
from tests import test_personal_window as window


class PersonalSchemas(unittest.TestCase):
    def baseline(self, before, target, *, migration, live=69):
        class Example(window.PersonalWindows):
            def prepare(case):
                _, _, plan = d._accepted_window(case.install)
                plan.update(state_schema_before=before, state_schema=target)
                if migration:
                    # The pre-migration release is distinct from the rescue reader.
                    plan["old_runtime"]["git_sha"] = "c" * 40
                else:
                    for key in list(plan):
                        if key.startswith("rollback_"):
                            del plan[key]
                    plan["files"] = [row for row in plan["files"] if row["after"] is not None]
                bound = d.bind_plan(plan)
                (case.plan / "plan.json").write_bytes(d.canonical_document(bound))
                meta = case.window / "metadata.json"
                meta.write_bytes(
                    d.canonical_document(
                        json.loads(meta.read_bytes()) | {"plan_sha256": bound["sha256"]}
                    )
                )
                for db in case.base.glob("state*.db"):
                    with closing(sqlite3.connect(db)) as conn:
                        conn.execute(f"pragma user_version={live}")
                return super().prepare()

        case = Example("test_enable_and_disable_keep_state_and_distinct_windows")
        self.addCleanup(case.doCleanups)
        case.setUp()
        return case

    def test_migrated_reader_and_return(self):
        case = self.baseline(66, 69, migration=True)
        with self.assertRaisesRegex(d.Refused, "qualified release pair"):
            window.switch.prepare(case.input, case.chats, case.commands, (case.new_sha, "c" * 40))
        for side in case.pair:
            self.assertEqual(side.read()["rollback_runtime"]["git_sha"], case.old_sha)
        case.test_enable_and_disable_keep_state_and_distinct_windows()

    def test_previous_same_schema_reader(self):
        case = self.baseline(66, 66, migration=False, live=66)
        self.assertEqual(case.pair[0].read()["old_runtime"]["git_sha"], case.old_sha)

    def test_same_schema_reader_and_return(self):
        case = self.baseline(69, 69, migration=False)
        case.test_enable_and_disable_keep_state_and_distinct_windows()

    def test_unqualified_or_ambiguous_baselines(self):
        for before, target, migration, live in (
            (65, 69, True, 69),
            (68, 69, True, 69),
            (66, 69, False, 69),
            (69, 69, True, 69),
            (66, 69, True, 66),
            (69, 70, True, 70),
            (66, 66, True, 66),
        ):
            with self.subTest(before=before, target=target, migration=migration, live=live):
                with self.assertRaises(d.Refused):
                    self.baseline(before, target, migration=migration, live=live)
