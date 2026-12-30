"""Attended, same-schema CLI replacement on the real release-window fixture."""

import hashlib
import json
import shutil
from pathlib import Path
from unittest.mock import Mock, patch

from scripts import hub_archive_gate as gate
from scripts import hub_attended_prepare as prep
from scripts import hub_deploy as d
from tests.test_hub_deploy import WindowFixture


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class EmbeddedTests(WindowFixture):
    def setUp(self):
        super().setUp()
        self.hub.chmod(0o600)  # install_source requires a private config under any umask.
        self.previous = self.input.read_bytes()
        self.exe = self.old / "bin/claude"
        self.exe.parent.mkdir()
        shutil.copyfile(self.native, self.exe)
        for path in [self.hub, *self.configs.glob("claude-*.json")]:
            obj = json.loads(path.read_bytes())
            obj["claude_file_permissions"] = {"profile": "host", "provider_home": "/home/example"}
            path.write_text(json.dumps(obj))
        self.binary = self.base / "candidate"
        self.binary.write_bytes(b"publisher candidate")
        self.target = dict(
            self.install, native_claude=str(self.binary), native_sha256=digest(self.binary)
        )
        self.proposal = self.base / "candidate.json"
        self.proposal.write_text(json.dumps(self.target))
        self.proposal.chmod(0o600)
        self.fresh = self.releases / self.new_sha
        shutil.rmtree(self.fresh)

    def change(self):
        return prep.EmbeddedClaude(
            self.old_sha, self.new_sha, digest(self.input), self.proposal, digest(self.proposal)
        )

    def qualify(self, change=None):
        old = d.discover_installation(self.install, self.runner, lambda *_: True, lambda _: 0)
        previous = d.verify_assets(self.assets / "v1.0.0", "v1.0.0")[1]
        info, wheel = d.verify_assets(self.assets / "v2.0.0", "v2.0.0")
        publisher = Mock()
        publisher.latest.return_value = ("v2.0.0", self.new_sha)
        host = Mock(refused_plans=(), embedded_claude=change or self.change())
        host.review.return_value = True
        report = Mock(
            durable_work_preserved=True,
            manifest_verified=True,
            rollback_pointer_restored=True,
            schema_after_rollout=7,
            schema_after_rollback=7,
        )
        report.active_release.git_sha = self.new_sha
        report.active_release.sha256 = digest(wheel)
        report.rollback_release.git_sha = self.old_sha
        report.rollback_release.sha256 = digest(previous)
        with (
            patch.object(prep, "_baseline", return_value=(old, previous, 7, "window")),
            patch.object(prep, "Publisher", return_value=publisher),
            patch.object(prep, "verified_assets", return_value=(info, wheel)),
            patch.object(prep, "run_release_dry_run", return_value=report),
        ):
            self.plan, self.offer, _ = prep.qualify(self.install, self.input, host, run=self.runner)
        self.assertEqual(self.input.read_bytes(), self.previous)

    def submit(self, fault=None):
        return d.apply_window(
            self.install,
            self.plan,
            self.manager,
            self.window_runner,
            self.sleeps.append,
            load=lambda: 0,
            fault=fault,
            expected_digest=self.offer.plan_sha256,
            input_path=str(self.input),
            embedded_claude_sha256=digest(self.proposal),
        )

    def recover(self, window):
        return d.rollback_window(
            d.load_installation(self.input),
            window,
            self.manager,
            self.window_runner,
            self.sleeps.append,
        )

    def assert_original(self):
        self.assertEqual(self.input.read_bytes(), self.previous)
        self.assertEqual(self.input.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.require_status()["state"], "ROLLED_BACK")
        self.assertEqual(digest(self.exe), self.install["native_sha256"])

    def test_forward_archive_next_build_and_explicit_return(self):
        self.qualify()
        self.assertEqual(gate.preflight(self.install, {}, self.plan)["outcome"], "NOT_NEEDED")
        with self.assertRaises(d.Refused):
            gate.preflight(self.target, {}, self.plan)
        self.assertEqual(digest(self.fresh / "bin/claude"), digest(self.binary))
        result = self.submit()
        self.assertEqual(result["outcome"], "ACCEPTED")
        self.assertEqual(self.input.read_bytes(), self.proposal.read_bytes())
        current = d.load_installation(self.input)
        with self.assertRaises(d.Refused):
            d.window_status(self.install)
        _, _, plan, _, _ = prep.install_source(current, self.input)
        d._check_accepted_inventory(plan)
        status = d.window_status(current)
        assert status is not None
        self.assertEqual(status["state"], "ACCEPTED")
        self.make_assets("v3.0.0", "d" * 40)
        old = d.discover_installation(current, self.runner, lambda *_: True, lambda _: 0)
        following = d.prepare_stage(
            current,
            old,
            "v3.0.0",
            self.runner,
            verified_assets=(self.assets / "v3.0.0", self.assets / "v2.0.0"),
        )
        self.assertEqual(digest(Path(following["root"]) / "bin/claude"), digest(self.binary))
        self.assertEqual(self.recover(result["id"])["outcome"], "ROLLED_BACK")
        self.assert_original()

    def test_interrupt_each_side(self):
        self.qualify()
        for side in ("before", "effect"):

            def crash(name):
                if name == f"{side}:after:{self.input}":
                    raise SystemExit

            with self.assertRaises(SystemExit):
                self.submit(crash)
            self.assertEqual(self.recover(self.require_window()["id"])["outcome"], "ROLLED_BACK")
            self.assert_original()

    def test_automatic_return(self):
        self.qualify()

        def fail(name):
            if name == f"effect:after:{self.input}":
                raise RuntimeError("injected")

        self.assertEqual(self.submit(fail)["outcome"], "ROLLED_BACK")
        self.assert_original()

    def test_reject_stale_pin_additional_edits_and_wrong_target(self):
        from dataclasses import replace

        change = self.change()
        for key in ("source", "target", "before_sha256", "after_sha256"):
            with self.assertRaises(d.Refused):
                self.qualify(replace(change, **{key: "0" * len(getattr(change, key))}))
        self.proposal.write_text(json.dumps(dict(self.target, github_repo="example/other")))
        with self.assertRaises(d.Refused):
            self.qualify()
        self.assertFalse(self.fresh.exists())

    def test_refuse_unattended_changed_or_foreign_source(self):
        self.qualify()
        with self.assertRaises(d.Refused):
            self.execute()
        with self.assertRaises(d.Refused):
            self.input.write_bytes(self.previous + b" ")
            self.submit()
        self.input.write_bytes(self.previous)
        self.binary.write_bytes(b"third")
        with self.assertRaises(d.Refused):
            self.submit()
        self.assertIsNone(d.last_window(self.install))
        self.assertEqual(self.input.read_bytes(), self.previous)

    def test_no_recovery_over_third_descriptor(self):
        self.qualify()
        window = self.submit()["id"]
        self.input.write_text(json.dumps(dict(self.target, github_repo="example/other")))
        with self.assertRaises(d.Refused):
            self.recover(window)
        self.assertEqual(self.require_window()["state"], "ACCEPTED")

    def test_reject_changed_sealed_candidate_and_foreign_profile(self):
        source = self.configs / f"claude-{self.old_sha[:7]}.json"
        before = source.read_bytes()
        cfg = json.loads(before)
        cfg["agents"][0]["executable"] = str(self.old / "custom")
        source.write_text(json.dumps(cfg))
        with self.assertRaisesRegex(d.Refused, "expected embedded host"):
            self.qualify()
        source.write_bytes(before)
        self.qualify()
        (self.fresh / "bin/claude").write_bytes(b"replaced")
        with self.assertRaisesRegex(d.Refused, "embedded Claude changed"):
            self.submit()
        self.assertIsNone(d.last_window(self.install))

    def test_changed_binary_during_maintenance_rolls_back(self):
        self.qualify()

        def replace_native(name):
            if name == f"effect:after:{self.input}":
                self.binary.write_bytes(b"changed during switch")

        self.assertEqual(self.submit(replace_native)["outcome"], "ROLLED_BACK")
        self.assert_original()
