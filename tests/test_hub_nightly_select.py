import json
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

from scripts import hub_nightly_select as selector


class EveningEntryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.choice = self.root / "choice.json"
        self.config = self.root / "selector.json"
        self.pause = self.root / "pause"
        data = dict(
            installation=str(self.root / "install"),
            selection=str(self.choice),
            pause_file=str(self.pause),
            capsules=str(self.root / "capsules"),
            timezone="UTC",
            toolchain_sha256="a" * 64,
        )
        self.config.write_text(json.dumps(data))
        self.config.chmod(0o600)
        self.evening = datetime(2026, 12, 4, 21, tzinfo=UTC)
        self.clock = self.enterContext(patch.object(selector, "datetime"))
        self.clock.now.return_value = self.evening
        self.pin = self.enterContext(patch.object(selector.selection, "verify_kit"))

    def invoke(self):
        return selector.main(["--config", str(self.config)])

    def test_failed_replacement_invalidates_existing_ready_before_any_external_work(self):
        self.choice.write_text('{"state":"ready","format":1}')

        def fail(*args):
            self.assertEqual(
                json.loads(self.choice.read_bytes())["reason"], "preparation_incomplete"
            )
            raise ValueError("publisher unavailable")

        with patch.object(selector, "prepare", side_effect=fail):
            self.assertEqual(self.invoke(), 1)
        self.assertEqual(json.loads(self.choice.read_bytes())["reason"], "needs_attended_install")
        self.assertNotIn("plan_dir", json.loads(self.choice.read_bytes()))

    def test_pause_survives_evening_and_backup_choice_is_dated(self):
        self.pause.write_bytes(b"operator inspection")
        with patch.object(selector, "prepare", side_effect=AssertionError):
            self.assertEqual(self.invoke(), 0)
        record = json.loads(self.choice.read_bytes())
        self.assertEqual(
            (record["state"], record["reason"], record["night_date"]),
            ("skip", "paused", "2026-12-05"),
        )
        self.assertEqual(self.pause.read_bytes(), b"operator inspection")

    def test_completed_plan_cannot_publish_after_the_evening(self):
        self.clock.now.side_effect = [self.evening, datetime(2026, 12, 5, 0, 1, tzinfo=UTC)]
        with patch.object(selector, "prepare", return_value={"state": "ready"}):
            self.assertEqual(self.invoke(), 1)
        self.assertEqual(json.loads(self.choice.read_bytes())["state"], "skip")

    def test_unbound_download_never_reaches_asset_parser(self):
        def different(argv):
            (Path(argv[-1]) / "SHA256SUMS").write_bytes(b"substituted catalog")

        proof = {"git_sha": "b" * 40, "tag": "v1.2.3", "catalog_sha256": "c" * 64}
        with patch.object(selector.deploy, "verify_assets", side_effect=AssertionError):
            with self.assertRaisesRegex(ValueError, "catalog"):
                selector.verified_assets(
                    {"github_repo": "example/hub", "ops_dir": str(self.root)}, proof, different
                )
        self.assertFalse(list(self.root.glob("night-assets-*")))
