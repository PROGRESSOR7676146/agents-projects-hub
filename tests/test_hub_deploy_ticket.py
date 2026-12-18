import hashlib
import json
import shutil
import sqlite3
import unittest
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

from test_hub_deploy import StageFixture

from scripts import hub_deploy as deploy
from scripts import hub_deploy_ticket as ticket


class TicketFixture(StageFixture):
    def setUp(self):
        super().setUp()
        self.write_layout(pinned=True)
        self.manifest.write_text(json.dumps({"hub_git_sha": self.old_sha}))
        self.old_state = deploy.discover_installation(self.install, self.runner, lambda *_: True)
        new = deploy.prepare_stage(self.install, self.old_state, "v2.0.0", self.runner)
        self.seen = []
        self.extra_dropins = []
        self.plan_dir = deploy.create_plan(
            self.install, self.old_state, new, self.read_command, nightly=True
        )
        self.plan_digest = json.loads((self.plan_dir / "plan.json").read_bytes())["sha256"]
        self.manifest_dir = self.ops / "window-example"
        self.manifest_dir.mkdir()
        self.release_manifest = self.manifest_dir / deploy.MANIFEST
        self.snapshot = self.manifest_dir / "state.sqlite3"
        self.snapshot.write_bytes(b"snapshot")
        self.rollback = self.base / "older.whl"
        self.rollback.write_bytes(b"older")

    def read(self):
        return ticket.project(self.install, self.plan_dir, self.plan_digest, self.read_command)

    def read_command(self, argv):
        self.seen.append(argv)
        if argv[0] == "systemctl":
            return SimpleNamespace(stdout="no\n")
        if argv[0] == "busctl":
            if "call" in argv:
                path = "/org/freedesktop/systemd1/unit/" + argv[-1].replace(".", "_")
                return SimpleNamespace(stdout=json.dumps({"type": "o", "data": [path]}))
            metadata = {
                "FragmentPath": ("s", str(self.units / deploy.BASE_UNITS[0])),
                "DropInPaths": ("as", self.extra_dropins),
                "EnvironmentFiles": ("a(sb)", []),
                "NeedDaemonReload": ("b", False),
            }
            if argv[-1] in metadata:
                signature, data = metadata[argv[-1]]
                return SimpleNamespace(stdout=json.dumps({"type": signature, "data": data}))
            worker = argv[-3].endswith("worker_service")
            path = self.old_state["claude_config"] if worker else self.install["hub_config"]
            cli = str(self.old / "venv/bin/agents-projects-hub")
            return SimpleNamespace(
                stdout=json.dumps(
                    {
                        "type": "a(sasasttttuii)",
                        "data": [[cli, [cli, "worker" if worker else "controller", path], []]],
                    }
                )
            )
        if argv[5:7] == ["release-manifest", "backup-inputs"]:
            return SimpleNamespace(
                stdout=json.dumps(
                    {
                        "ok": True,
                        "projection_version": 1,
                        "registry": {"path": str(self.base / "projects.json"), "sha256": "a" * 64},
                        "databases": {"shared": {"path": str(self.db), "schema_version": 7}},
                    }
                )
            )
        if argv[5:7] == ["release-manifest", "verify"]:
            return SimpleNamespace(stdout=self.release_manifest.read_text())
        return self.runner(argv)

    def accepted_manifest(self):
        plan = deploy.verify_saved_plan(self.plan_dir)
        old = Path(plan["old_wheel"])
        data = {
            "ok": True,
            "configuration": ticket.file_ref(self.hub),
            "active_artifact": {"git_sha": self.old_sha, **ticket.file_ref(old)},
            "rollback_artifact": {"git_sha": "d" * 40, **ticket.file_ref(self.rollback)},
            "target_schema_version": 7,
            "state_backup": {**ticket.file_ref(self.snapshot), "schema_version": 7},
        }
        self.write_private(self.release_manifest, deploy.canonical_document(data))
        self.write_private(self.manifest_dir / "journal.jsonl", b'{"phase":"ACCEPTED"}\n')
        self.write_private(
            self.manifest_dir / "metadata.json",
            deploy.canonical_document(
                {
                    "plan_dir": str(self.plan_dir),
                    "plan_sha256": self.plan_digest,
                }
            ),
        )

    @staticmethod
    def write_private(path, data):
        path.write_bytes(data)
        path.chmod(0o600)


class TicketTests(TicketFixture):
    def test_projection_binds_existing_backup_separately_from_next_rollback(self):
        self.accepted_manifest()
        bound = self.read()
        result = bound["ticket"]
        self.assertEqual(bound, self.read())
        self.assertEqual(result["plan_sha256"], self.plan_digest)
        self.assertEqual(
            result["before"]["installation_manifest"], ticket.file_ref(self.release_manifest)
        )
        self.assertEqual(result["before"]["rollback_artifact"]["git_sha"], "d" * 40)
        self.assertEqual(result["rollback"]["git_sha"], self.old_sha)
        self.assertEqual(result["target"]["git_sha"], self.new_sha)
        self.assertEqual(result["before"]["databases"], result["after"]["databases"])
        self.assertNotEqual(result["before"]["consumers"], result["after"]["consumers"])
        self.assertNotIn("manifest", result["after"])
        self.assertNotIn("snapshot", result["after"])

    def test_ordinary_window_still_requires_the_current_snapshot_and_target_schema(self):
        self.accepted_manifest()
        manifest = json.loads(self.release_manifest.read_bytes())
        for change in (
            {"state_backup": manifest["state_backup"] | {"schema_version": 6}},
            {"target_schema_version": 8},
        ):
            with self.subTest(change=change):
                self.write_private(
                    self.release_manifest, deploy.canonical_document(manifest | change)
                )
                with self.assertRaises(deploy.Refused):
                    self.read()

    def migration_baseline(self):
        self.accepted_manifest()
        self.snapshot = self.snapshot.rename(self.manifest_dir / "state.db")
        manifest = json.loads(self.release_manifest.read_bytes())
        manifest["state_backup"] = {**ticket.file_ref(self.snapshot), "schema_version": 6}
        self.write_private(self.release_manifest, deploy.canonical_document(manifest))
        self.write_private(
            self.manifest_dir / "journal.jsonl",
            deploy.canonical_document(
                {
                    "phase": "manifest_bound",
                    "sha256": ticket.file_ref(self.release_manifest)["sha256"],
                }
            )
            + b"\n"
            + b'{"phase":"ACCEPTED"}\n',
        )
        prior = self.ops / "plan-migration"
        shutil.copytree(self.plan_dir, prior)
        plan = deploy.verify_saved_plan(prior)
        plan.update(
            state_schema_before=6,
            new_runtime=plan["old_runtime"],
            new_wheel=plan["old_wheel"],
            new_wheel_sha256=plan["old_wheel_sha256"],
            rollback_runtime={"git_sha": "d" * 40},
            rollback_wheel_sha256=manifest["rollback_artifact"]["sha256"],
        )
        self.write_prior_plan(prior, plan)
        return manifest

    def write_prior_plan(self, prior, plan):
        self.write_private(prior / "plan.json", deploy.canonical_document(deploy.bind_plan(plan)))
        self.write_private(
            self.manifest_dir / "metadata.json",
            deploy.canonical_document({"plan_dir": str(prior), "plan_sha256": ticket.digest(plan)}),
        )

    def test_same_schema_after_migration_keeps_the_verified_earlier_snapshot(self):
        manifest = self.migration_baseline()
        bound = self.read()
        self.assertEqual(bound, self.read())
        before = bound["ticket"]["before"]
        self.assertEqual(before["state_backup"], manifest["state_backup"])
        self.assertEqual(before["schema"], 7)
        self.assertEqual(before["databases"]["shared"]["schema_version"], 7)
        self.assertEqual(bound["ticket"]["rollback"]["git_sha"], self.old_sha)

    def test_snapshot_from_another_window_or_schema_is_not_a_migration(self):
        manifest = self.migration_baseline()
        for change in ({"schema_version": 5}, {"schema_version": 8}, {"sha256": "a" * 64}):
            with self.subTest(change=change):
                altered = manifest | {"state_backup": manifest["state_backup"] | change}
                self.write_private(self.release_manifest, deploy.canonical_document(altered))
                with self.assertRaises(deploy.Refused):
                    self.read()

    def test_inconsistent_migration_plan_and_missing_binding_refuse(self):
        self.migration_baseline()
        prior = self.ops / "plan-migration"
        original = deploy.verify_saved_plan(prior)
        for change in (
            {"state_schema_before": 5},
            {"state_schema": 8},
            {"rollback_runtime": {"git_sha": "a" * 40}},
            {"new_wheel_sha256": "a" * 64},
        ):
            with self.subTest(change=change):
                plan = original | change
                self.write_prior_plan(prior, plan)
                with self.assertRaises(deploy.Refused):
                    self.read()
        self.write_prior_plan(prior, original)
        self.write_private(self.manifest_dir / "journal.jsonl", b'{"phase":"ACCEPTED"}\n')
        with self.assertRaises(deploy.Refused):
            self.read()

    def test_first_project_routing_ticket_refuses_before_archive_on_a_pending_wait(self):
        for tag, sha in (("v1.0.0", self.old_sha), ("v2.0.0", self.new_sha)):
            shutil.rmtree(self.assets / tag)
            self.make_assets(tag, sha, schema=63, explicit_artifact_loss_declaration=True)
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("PRAGMA user_version=63")
            db.execute(
                "CREATE TABLE runtime_checkpoints (checkpoint_key TEXT, integer_value INTEGER)"
            )
            db.execute("CREATE TABLE provider_jobs (idempotency_key TEXT, status TEXT)")
            db.execute("CREATE TABLE observed_callbacks (callback_id TEXT)")
            db.execute("INSERT INTO observed_callbacks VALUES ('hwait:-1:0:33:0')")
        self.old_state = deploy.discover_installation(self.install, self.runner, lambda *_: True)
        new = deploy.prepare_stage(self.install, self.old_state, "v2.0.0", self.runner)
        plan = deploy.create_plan(
            self.install, self.old_state, new, self.read_command, nightly=True
        )
        digest = json.loads((plan / "plan.json").read_bytes())["sha256"]

        def read(argv):
            result = self.read_command(argv)
            if "release-info" in argv:
                value = json.loads(result.stdout)
                value["paired_handoff"] = (
                    "reader" if value["git_sha"] == self.old_sha else "project-reader"
                )
                result.stdout = json.dumps(value)
            return result

        with self.assertRaisesRegex(ValueError, "project routing"):
            ticket.project(self.install, plan, digest, read)

    def test_no_accepted_baseline_refuses(self):
        self.snapshot.unlink()
        self.manifest_dir.rmdir()
        with self.assertRaisesRegex(deploy.Refused, "accepted"):
            self.read()

    def test_effective_service_drift_changes_ticket(self):
        self.accepted_manifest()
        original = self.read()
        read_command = self.read_command

        def changed(argv):
            result = read_command(argv)
            if argv[-1] == "ExecStartEx":
                response = json.loads(result.stdout)
                response["data"][0][1].append("--changed")
                return SimpleNamespace(stdout=json.dumps(response))
            return result

        updated = ticket.project(self.install, self.plan_dir, self.plan_digest, changed)
        self.assertNotEqual(original["sha256"], updated["sha256"])
        self.assertNotEqual(original["ticket"]["before_sha256"], updated["ticket"]["before_sha256"])

    def test_new_loaded_dropin_or_missing_runtime_pin_refuses(self):
        self.accepted_manifest()
        extra = self.units / "local-extra.conf"
        extra.write_text("[Service]\nEnvironment=example=value\n")
        self.extra_dropins.append(str(extra))
        with self.assertRaisesRegex(deploy.Refused, "loaded service inputs"):
            self.read()
        self.extra_dropins.clear()
        plan = deploy.verify_saved_plan(self.plan_dir)
        plan["old_runtime"]["tree_sha256"] = None
        with self.assertRaisesRegex(deploy.Refused, "sealed runtime pin missing"):
            ticket.release(plan, "old", self.read_command)

    def test_wrong_plan_and_live_config_drift_refuse(self):
        self.accepted_manifest()
        with self.assertRaisesRegex(deploy.Refused, "plan digest"):
            ticket.project(self.install, self.plan_dir, "0" * 64, self.read_command)
        self.hub.write_text("{}")
        with self.assertRaisesRegex(deploy.Refused, "live file"):
            self.read()

    def test_plan_rejects_source_asset_drift_even_with_changed_catalog(self):
        self.accepted_manifest()
        plan = deploy.verify_saved_plan(self.plan_dir)
        directory = Path(plan["new_wheel"]).parent
        artifact = directory / "requirements-release.lock"
        artifact.write_text("changed")
        expected = hashlib.sha256(artifact.read_bytes()).hexdigest()
        checksums = directory / "SHA256SUMS"
        checksums.write_text(
            "\n".join(
                f"{expected}  {artifact.name}" if line.endswith(artifact.name) else line
                for line in checksums.read_text().splitlines()
            )
        )
        with self.assertRaisesRegex(deploy.Refused, "asset catalog"):
            self.read()


class BackupReceiptTests(unittest.TestCase):
    def setUp(self):
        from tempfile import TemporaryDirectory

        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.run_id = "20261128T021505Z-12345678"
        self.started = datetime(2026, 11, 28, 2, 15, 5, tzinfo=UTC).timestamp()
        self.run_directory = self.root / self.run_id
        self.run_directory.mkdir(mode=0o700)
        (self.run_directory / "bundle").mkdir(mode=0o700)
        self.baseline = "a" * 64
        self.success = self.run_directory / "SUCCESS.json"
        self.manifest = self.run_directory / "bundle" / "manifest.json"

    def publish(self, baseline=None, covered=True):
        coverage = {"satisfies_update_artifact_precondition": covered}
        manifest = {
            "format": 1,
            "hub_baseline_sha256": self.baseline if baseline is None else baseline,
            "attachment_coverage": coverage,
        }
        TicketTests.write_private(self.manifest, deploy.canonical_document(manifest))
        data = {
            "run_id": self.run_id,
            "hub_snapshot": "c" * 64,
            "home_snapshot": "d" * 64,
            "manifest_sha256": ticket.file_ref(self.manifest)["sha256"],
            "attachment_coverage": coverage,
            "completed_at": self.started + 60,
        }
        TicketTests.write_private(self.success, deploy.canonical_document(data))

    def verify(self, *, run_started_at=None):
        return ticket.verify_backup(
            self.root,
            self.run_id,
            self.baseline,
            run_started_at=self.started if run_started_at is None else run_started_at,
            now=lambda: self.started + 120,
        )

    def test_fresh_invocation_cannot_use_prior_success_for_same_baseline(self):
        self.publish()
        with self.assertRaisesRegex(deploy.Refused, "receipt differs"):
            self.verify(run_started_at=self.started + 10)

    def test_exact_success_binds_file_bytes(self):
        self.publish()
        verified = self.verify()
        self.assertEqual(verified, ticket.file_ref(self.success)["sha256"])
        self.publish(baseline="0" * 64)
        with self.assertRaisesRegex(deploy.Refused, "archived baseline"):
            self.verify()

    def test_legacy_receipt_and_misbound_run_refuse(self):
        self.publish()
        data = json.loads(self.success.read_bytes())
        manifest = {"format": 1, "attachment_coverage": data["attachment_coverage"]}
        TicketTests.write_private(self.manifest, deploy.canonical_document(manifest))
        data["manifest_sha256"] = ticket.file_ref(self.manifest)["sha256"]
        TicketTests.write_private(self.success, deploy.canonical_document(data))
        with self.assertRaisesRegex(deploy.Refused, "archived baseline"):
            self.verify()
        data["run_id"] = "20261128T021505Z-87654321"
        TicketTests.write_private(self.success, deploy.canonical_document(data))
        with self.assertRaisesRegex(deploy.Refused, "receipt differs"):
            self.verify()

    def test_passive_or_degraded_or_tampered_receipt_refuses(self):
        self.publish(covered=False)
        with self.assertRaisesRegex(deploy.Refused, "coverage"):
            self.verify()
        self.publish()
        self.manifest.write_text("{}")
        with self.assertRaisesRegex(deploy.Refused, "archive manifest"):
            self.verify()
        self.success.rename(self.run_directory / "BACKUP.json")
        with self.assertRaisesRegex(deploy.Refused, "success receipt"):
            self.verify()
