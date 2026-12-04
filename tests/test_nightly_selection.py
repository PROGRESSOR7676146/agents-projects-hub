import json
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from hermes_codex_router import nightly_selection as selection


class SelectionTests(unittest.TestCase):
    tz = ZoneInfo("Europe/Istanbul")
    kit = "c" * 64

    def record(self):
        return selection.for_evening(datetime(2026, 12, 4, 21, tzinfo=self.tz), self.tz, self.kit)

    def test_full_record_only_for_matching_night_and_kit(self):
        record = self.record()
        record.update(
            state="ready",
            reason="qualified",
            tag="v1.2.3",
            git_sha="a" * 40,
            plan_dir="/home/example/ops/plan-abc",
            plan_sha256="a" * 64,
            ticket_sha256="b" * 64,
        )
        self.assertEqual(record["night_date"], "2026-12-05")
        for now, kit, valid in [
            (record["valid_from"], self.kit, True),
            (record["valid_from"] - 1, self.kit, False),
            (record["expires_at"], self.kit, False),
            (record["valid_from"] + 86400, self.kit, False),
            (record["valid_from"], "d" * 64, False),
        ]:
            with self.subTest(now=now, kit=kit):
                if valid:
                    selection.validate(record, now, self.tz, kit)
                else:
                    with self.assertRaises(ValueError):
                        selection.validate(record, now, self.tz, kit)
        for change in [
            dict(expires_at=record["expires_at"] + 86400),
            dict(format=1),
            dict(issued_at=record["valid_from"]),
            dict(plan_dir="/tmp/../plan-x"),
        ]:
            with self.assertRaises(ValueError):
                selection.validate(record | change, record["valid_from"], self.tz, self.kit)

    def test_explicit_skip_cannot_carry_plan(self):
        rec = self.record()
        selection.validate(rec, rec["valid_from"], self.tz, self.kit)
        with self.assertRaises(ValueError):
            selection.validate(
                rec | {"plan_dir": "/home/example/plan-old"}, rec["valid_from"], self.tz, self.kit
            )

    def test_cutoff_and_ambiguous_clock(self):
        for when, tz in [
            (datetime(2026, 12, 4, 10, tzinfo=UTC), self.tz),
            (
                datetime(2026, 10, 24, 20, tzinfo=ZoneInfo("Europe/Helsinki")),
                ZoneInfo("Europe/Helsinki"),
            ),
        ]:
            with self.assertRaises(ValueError):
                selection.for_evening(when, tz, self.kit)

    def test_file_replace_and_lock(self):
        with tempfile.TemporaryDirectory() as name:
            p = Path(name) / "choice.json"
            selection.publish(p, self.record())
            self.assertEqual(json.loads(p.read_bytes()), self.record())
            self.assertEqual(p.stat().st_mode & 0o777, 0o600)
            self.assertTrue(p.with_name("choice.json.lock").is_file())
            with selection.lock(p.with_name("choice.json.lock")):
                with self.assertRaises(BlockingIOError):
                    selection.publish(p, self.record())
