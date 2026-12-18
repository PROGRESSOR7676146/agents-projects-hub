import json
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import test_hub_deploy_ticket as fixtures

from hermes_codex_router import nightly_compatibility as compatibility
from scripts import hub_deploy as deploy
from scripts import hub_deploy_nightly as nightly
from scripts import hub_deploy_ticket as ticket
from scripts import hub_nightly_select as selector
from tests.test_release_dry_run import _runnable_wheel


class TransitionTests(fixtures.TicketFixture):
    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.source), *args], text=True).strip()

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.source = Path(temp.name) / "source"
        self.source.mkdir()
        self.git("init", "--quiet")
        self.git("config", "user.name", "Example")
        self.git("config", "user.email", "operator@example.com")
        self.neutral = Path(temp.name) / "capsules"
        guide = self.source / "recovery/agents-projects-hub"
        guide.mkdir(parents=True)
        (guide / "RUNBOOK.md").write_text("Fixture guide")
        for version, label in (("1.0.0", "old_sha"), ("2.0.0", "new_sha")):
            (guide / "manifest.json").write_text(
                json.dumps(
                    dict(
                        capsule_id="agents-projects-hub",
                        maintained_release=version,
                        state_schema=62,
                        max_age_days=30,
                    )
                )
            )
            self.git("add", ".")
            self.git("commit", "--quiet", "-m", "Fixture " + version)
            setattr(self, label, self.git("rev-parse", "HEAD"))
            if label == "old_sha":
                deploy.run_command(
                    [
                        sys.executable,
                        "-I",
                        "-B",
                        str(Path(ticket.__file__).with_name("publish-recovery-capsule.py")),
                        "--source-root",
                        str(self.source),
                        "--destination",
                        str(self.neutral),
                    ]
                )
        super().setUp()
        self.accepted_manifest()
        baseline = deploy.verify_saved_plan(self.plan_dir)
        baseline["new_runtime"] = baseline["old_runtime"]
        baseline["asset_catalogs"]["new"] = baseline["asset_catalogs"]["old"]
        self.write_private(
            self.plan_dir / "plan.json", deploy.canonical_document(deploy.bind_plan(baseline))
        )
        self.write_private(
            self.manifest_dir / "metadata.json",
            deploy.canonical_document(
                {"plan_dir": str(self.plan_dir), "plan_sha256": ticket.digest(baseline)}
            ),
        )
        manifest = json.loads(self.release_manifest.read_bytes())
        manifest["target_schema_version"] = 62
        manifest["state_backup"]["schema_version"] = 62
        self.write_private(self.release_manifest, deploy.canonical_document(manifest))
        self.enterContext(
            patch.object(
                compatibility, "qualified_release", return_value=self.release_infos[self.old_sha]
            )
        )
        self.enterContext(patch.object(selector.deploy, "inspect_unit", return_value=True))
        self.publisher = self.enterContext(patch.object(selector, "Publisher")).return_value
        self.publisher.latest.return_value = ("v2.0.0", self.new_sha)
        self.publisher.on_branch.return_value = True
        self.publisher.catalog.return_value = {
            "repository": self.install["github_repo"],
            "workflow": ".github/workflows/release.yml",
            "tag": "v2.0.0",
            "git_sha": self.new_sha,
            "catalog_sha256": deploy._asset_catalog_digest(self.assets / "v2.0.0"),
            "run_id": 1,
            "attempt": 1,
        }

    def make_assets(
        self, tag, sha, schema=62, explicit_artifact_loss_declaration: bool | None = True
    ):
        super().make_assets(tag, sha, schema, explicit_artifact_loss_declaration)
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("PRAGMA user_version=62")
        root = self.assets / tag
        wheel = next(root.glob("*.whl"))
        _runnable_wheel(wheel, version=tag[1:], git_sha=sha, schema_max=62)
        info = self.release_infos[sha]
        info.update(
            schema_min=1,
            nightly_units_sha256="d" * 64,
            nightly_compatibility=dict.fromkeys(compatibility.CONTRACT, 1)
            | {"source_sha256": "e" * 64},
        )
        for asset in info["artifacts"]:
            path = root / asset["name"]
            asset.update(size=path.stat().st_size, sha256=ticket.file_ref(path)["sha256"])
        (root / "release-info.json").write_text(json.dumps(info))
        (root / "SHA256SUMS").write_text(
            "".join(
                ticket.file_ref(p)["sha256"] + "  " + p.name + "\n"
                for p in sorted(root.iterdir())
                if p.name != "SHA256SUMS"
            )
        )

    def command(self, argv, **kwargs):
        argv = list(map(str, argv))
        if argv[0] == "git":
            if "fetch" in argv:
                argv[argv.index("origin")] = str(self.source)
            return deploy.run_command(argv)
        if any(a.endswith("recovery-capsule.py") for a in argv):
            return deploy.run_command(argv)
        if argv[1:3] == ["release-manifest", "verify"]:
            return SimpleNamespace(stdout=self.release_manifest.read_text())
        result = super().read_command(argv)
        if "backup-inputs" in argv:
            view = json.loads(result.stdout)
            view["databases"]["shared"]["schema_version"] = 62
            return SimpleNamespace(stdout=json.dumps(view))
        return result

    def prepare(self):
        return selector.prepare(
            {"installation": str(self.input), "capsules": str(self.neutral)}, "f" * 64, self.command
        )

    def test_prepare_ticket_admission_and_recovery_guide_use_the_same_evidence(self):
        ready = self.prepare()
        plan_dir = Path(ready["plan_dir"])
        saved = deploy.verify_saved_plan(plan_dir)
        proof = ticket.project(self.install, plan_dir, ready["plan_sha256"], self.command)
        self.assertEqual(
            (proof["sha256"], proof["ticket"]["target"]["git_sha"]),
            (ready["ticket_sha256"], self.new_sha),
        )
        rehearsal = saved["unattended"]["rehearsal"]
        self.assertEqual(rehearsal["active_release"]["git_sha"], self.new_sha)
        self.assertEqual(rehearsal["rollback_release"]["git_sha"], self.old_sha)
        self.assertTrue(rehearsal["temporary_state_only"] and rehearsal["durable_work_preserved"])
        self.assertEqual(rehearsal["schema_before"], 62)
        request = nightly.Request(
            plan_dir,
            ready["plan_sha256"],
            ready["ticket_sha256"],
            self.base / "runs",
            "20261128T021505Z-12345678",
            1795832105,
        )
        admission = nightly.Admission(
            self.install,
            request,
            nightly.Budget(1895832405, 60, monitor_service=self.install["monitor_service"]),
            SimpleNamespace(runner=self.command),
        )
        with (
            patch("hermes_codex_router.nightly_selection.verify_kit") as verify,
            patch.object(ticket, "verify_backup", return_value="a" * 64),
        ):
            self.assertIsNone(admission.admit())
            verify.assert_called_once_with(nightly.__file__, "hub_deploy_nightly.py", "f" * 64)
        self.assertEqual(admission.binding["ticket"], proof["ticket"])
        # A repeat after interruption between publication and the observation receipt validates
        # the original immutable generation and leaves the current pointer untouched.
        ticket.publish_capsule(saved, self.neutral, self.command)
        link = self.neutral / "agents-projects-hub/current"
        inode = link.lstat().st_ino
        ticket.publish_capsule(saved, self.neutral, self.command)
        self.assertEqual((link.resolve().name, link.lstat().st_ino), (self.new_sha, inode))
        rehearsal["active_release"]["sha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "different wheels"):
            ticket.automated_transition(
                saved, proof["ticket"]["rollback"], proof["ticket"]["target"], self.command
            )

    def test_qualified_runner_refuses_an_undated_legacy_plan(self):
        with patch.object(nightly, "__file__", str(self.base / "hub_deploy_nightly.py")):
            (self.base / compatibility.KIT_INFO).write_text("{}")
            with self.assertRaisesRegex(ValueError, "unattended plan"):
                nightly._verify_plan_toolchain({})

    def test_missing_active_guide_refuses_before_candidate_runtime_is_prepared(self):
        shutil.rmtree(self.neutral)
        with patch.object(selector.deploy, "prepare_stage", side_effect=AssertionError):
            with self.assertRaises(subprocess.CalledProcessError):
                self.prepare()
