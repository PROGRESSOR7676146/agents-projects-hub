import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from hermes_codex_router import nightly_compatibility as compatibility
from hermes_codex_router import nightly_publisher as publisher


class PublisherTests(unittest.TestCase):
    sha = "1" * 40
    head = "2" * 40
    repo = "example/hub"

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.proof = publisher.Publisher(self.repo, self.run_command)
        self.workflow_run = {
            "id": 123,
            "run_attempt": 2,
            "head_sha": self.sha,
            "head_branch": "v0.11.42",
            "path": ".github/workflows/release.yml",
            "repository": {"full_name": self.repo},
            "head_repository": {"full_name": self.repo},
            "event": "push",
            "conclusion": "success",
            "status": "completed",
        }
        self.jobs = [
            {"name": name, "head_sha": self.sha, "status": "completed", "conclusion": "success"}
            for name in publisher.CHECKS
        ]
        self.visited = []

    def run_command(self, argv, **kwargs):
        self.visited.append(argv)
        if argv[1:3] == ["run", "download"]:
            self.assertEqual(
                argv[3:8],
                ["123", "--repo", "github.com/" + self.repo, "--name", "nightly-catalog-2"],
            )
            (Path(argv[-1]) / "SHA256SUMS").write_bytes(b"known catalog")
            return SimpleNamespace(stdout="")
        path = argv[-1].removeprefix("repos/" + self.repo + "/")
        if path == "commits/main":
            payload = {"sha": self.head}
        elif path.startswith("tags?"):
            payload = [
                {"name": tag, "commit": {"sha": sha}}
                for tag, sha in (
                    ("v0.11.8", self.head),
                    ("v0.11.42", self.sha),
                    ("v0.11.43", "3" * 40),
                    ("v0.12.1-rc1", self.head),
                )
            ]
        elif path.startswith("compare/"):
            base = path.split("/")[1][:40]
            payload = {"base_commit": {"sha": base}, "merge_base_commit": {"sha": self.sha}}
        elif path.startswith("releases/tags/"):
            payload = {"tag_name": "v0.11.42", "draft": False, "prerelease": False}
        elif path.startswith("commits/"):
            payload = {"sha": self.sha}
        elif "/workflows/" in path:
            payload = {"total_count": 1, "workflow_runs": [self.workflow_run]}
        elif path == "actions/runs/123/attempts/2/jobs?per_page=100":
            payload = {"total_count": len(self.jobs), "jobs": self.jobs}
        else:
            raise AssertionError(argv)
        return SimpleNamespace(stdout=json.dumps(payload))

    def catalog(self):
        return self.proof.catalog("v0.11.42", self.sha, self.directory.name)

    def test_numeric_highest_on_main_and_exact_run_artifact(self):
        self.assertEqual(self.proof.latest(), ("v0.11.42", self.sha))
        self.assertEqual(
            self.catalog()["catalog_sha256"], hashlib.sha256(b"known catalog").hexdigest()
        )

    def test_wrong_repository_run_or_checks_refuse_without_downloading(self):
        for changes in [
            {"path": ".github/workflows/ci.yml"},
            {"head_sha": self.head},
            {"conclusion": "failure"},
            {"head_repository": {"full_name": "elsewhere/hub"}},
            {"head_branch": "main"},
        ]:
            with self.subTest(changes=changes):
                saved = self.workflow_run.copy()
                self.workflow_run.update(changes)
                with self.assertRaises(ValueError):
                    self.catalog()
                self.workflow_run = saved
        self.jobs.pop()
        with self.assertRaisesRegex(ValueError, "checks"):
            self.catalog()
        self.assertFalse(any(a[1:3] == ["run", "download"] for a in self.visited))

    def test_empty_or_unknown_compatibility_never_means_simple(self):
        old = {
            "nightly_compatibility": dict.fromkeys(compatibility.CONTRACT, 1)
            | {"source_sha256": "a" * 64},
            "schema_min": 1,
            "schema_max": 62,
            "explicit_artifact_loss_declaration": True,
            "nightly_units_sha256": "d" * 64,
            "package_version": "1.0.0",
            "artifacts": [{"name": "requirements-release.lock", "sha256": "a" * 64}],
        }
        new = old | {"package_version": "1.0.1"}
        compatibility.transition(old, new, 62, kit=old)
        changed = old["nightly_compatibility"] | {"credentials": 2}
        with self.assertRaisesRegex(ValueError, "newly qualified"):
            compatibility.transition(
                old | {"nightly_compatibility": changed},
                new | {"nightly_compatibility": changed},
                62,
                kit=old,
            )
        for changes in [
            {"nightly_compatibility": {}},
            {"nightly_compatibility": old["nightly_compatibility"] | {"feature_defaults": 2}},
            {"nightly_units_sha256": "b" * 64},
            {"schema_max": 63},
            {"package_version": "0.9.0"},
            {"artifacts": [{"name": "requirements-release.lock", "sha256": "b" * 64}]},
        ]:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                compatibility.transition(old, new | changes, 62, kit=old)
