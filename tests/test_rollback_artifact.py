from __future__ import annotations

import ast
import hashlib
import json
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from scripts import rollback_artifact as tool
from scripts import rollback_source as source

ROOT = Path(__file__).resolve().parents[1]
SQL = "CREATE TABLE IF NOT EXISTS example_settings (id INTEGER PRIMARY KEY);"
MODULE = '"""Independent setting."""\n\nEXAMPLE_SCHEMA = """\n' + SQL + '\n"""\n'


class RollbackSourceTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.git("init", "-q")
        for file in source.INPUTS:
            self.write(file, (ROOT / file).read_text())
        # The generator ships on both sides of the next pair. The fixture is always an install base.
        # Model a future sealed install base in this temporary Git fixture only.
        # The published 0.11.71 recovery guide must stay on schema 64 (ADR 0140).
        capsule = self.root / source.MANIFEST
        if json.loads(capsule.read_text())["maintained_release"] == "0.11.71":
            capsule.write_text(
                source.once(capsule.read_text(), '"state_schema": 64,', '"state_schema": 65,')
            )
            guide = self.root / source.RECOVERY / "RUNBOOK.md"
            text = guide.read_text()
            for anchor in (
                "state schema `{}`",
                "schema `{0}/{0}`",
                "schema-{} migration",
                "schema {} with an older executable",
            ):
                text = source.once(text, anchor.format(64), anchor.format(65))
            guide.write_text(text)
        for name in source.FLAGS:
            path = self.root / source.CAPABILITIES
            path.write_text(path.read_text().replace(f"{name} = False", f"{name} = True"))
            path = self.root / "tests/test_release_identity.py"
            check = f'self.assertIs(rendered["{name.lower()}"], False)'
            path.write_text(path.read_text().replace(check, check.replace("False", "True")))
        self.base = self.commit()
        self.version = source.version(self.root, self.base)
        self.git("tag", "v" + self.version)
        self.old = source.schema(self.root, self.base)
        self.new = self.old + 1
        self.module = source.PKG + "schema_example.py"
        self.write(self.module, MODULE)
        self.change(
            source.REGISTRY,
            "from .schema_ingress_assessments",
            f"from .schema_example import EXAMPLE_SCHEMA as MIGRATION_{self.new}\nfrom .schema_ingress_assessments",
        )
        self.change(
            source.REGISTRY,
            f"        MIGRATION_{self.old},\n",
            f"        MIGRATION_{self.old},\n        MIGRATION_{self.new},\n",
        )
        for file, key in (
            (source.COMPAT, "MAX_SUPPORTED_SCHEMA_VERSION"),
            (source.INVENTORY, "_MAX_SCHEMA"),
        ):
            self.change(file, f"{key} = {self.old}", f"{key} = {self.new}")
        self.write("feature.py", 'raise AssertionError("never import the feature")\n')
        self.candidate = self.commit()
        self.review = dict(
            base=self.base,
            rollback_version="1.2.3",
            date="2026-12-12",
            migration_sha256=hashlib.sha256(MODULE.encode()).hexdigest(),
            no_document_references={"example_settings": "Only a numeric setting."},
            capabilities=dict.fromkeys(source.FLAGS, False),
        )

    def git(self, *args, data=None):
        return subprocess.run(
            ["git", *args], cwd=self.root, input=data, text=True, check=True, capture_output=True
        ).stdout.strip()

    def commit(self):
        self.git("add", ".")
        self.git(
            "-c",
            "user.name=Example",
            "-c",
            "user.email=test@example.com",
            "commit",
            "-qm",
            "fixture",
        )
        return self.git("rev-parse", "HEAD")

    def write(self, file, text):
        path = self.root / file
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def change(self, file, old, new):
        before = (self.root / file).read_text()
        self.assertIn(old, before)
        self.write(file, before.replace(old, new, 1))

    def make(self):
        return source.generate(self.root, self.candidate, self.review)

    def apply(self):
        plan = self.make()
        self.git("checkout", "--detach", self.base)
        self.git("apply", "--index", "-", data=plan.patch())
        revision = self.commit()
        plan.check(revision)
        return plan, revision

    def test_exact_reproducible_tree_without_candidate_features(self):
        plan, rollback = self.apply()
        self.assertEqual(self.make().patch(), plan.patch())
        self.assertFalse((self.root / "feature.py").exists())
        self.assertEqual((self.root / self.module).read_text(), MODULE)
        self.assertEqual(source.schema(self.root, rollback), self.new)
        self.assertEqual(source.version(self.root, rollback), "1.2.3")
        flags = (self.root / source.CAPABILITIES).read_text()
        for flag in source.FLAGS:
            self.assertIn(flag + " = False", flags)
        self.assertIn("AGENT_MAIL = True", flags)
        self.assertIn("Only a numeric setting.", plan.patch())
        self.assertEqual(
            json.loads((self.root / source.MANIFEST).read_text())["state_schema"], self.new
        )

    def test_rejects_extra_file_tampered_allowed_file_and_mode_change(self):
        plan, rollback = self.apply()
        for action in (
            lambda: self.write("feature.py", "extra"),
            lambda: self.change(source.CAPABILITIES, " = False", " = True"),
            lambda: (self.root / self.module).chmod(0o755),
            lambda: (self.root / "README.md").unlink(),
        ):
            with self.subTest(action=action):
                action()
                with self.assertRaisesRegex(ValueError, "tree"):
                    plan.check(self.commit())
                self.git("checkout", "--detach", rollback)

    def test_no_implicit_classification_or_capability(self):
        for key, value in [
            ("no_document_references", {}),
            ("no_document_references", {"other": "x"}),
            ("no_document_references", {"example_settings": " "}),
            ("capabilities", dict.fromkeys(source.FLAGS, 0)),
            ("capabilities", {}),
            ("capabilities", dict.fromkeys(source.FLAGS, True)),
            ("migration_sha256", "0" * 64),
            ("rollback_version", self.version),
            ("base", "HEAD"),
            ("unexpected", 0),
        ]:
            with (
                self.subTest(key=key, value=value),
                patch.dict(self.review, {key: value}),
                self.assertRaises(ValueError),
            ):
                self.make()

    def test_rejects_new_unclassified_table_even_with_fresh_digest(self):
        module = MODULE.replace(SQL, SQL + "\nCREATE TABLE second(id);")
        self.write(self.module, module)
        self.review["migration_sha256"] = hashlib.sha256(module.encode()).hexdigest()
        self.candidate = self.commit()
        with self.assertRaisesRegex(ValueError, "inventory"):
            self.make()

    def test_registration_and_inventory_bound_must_match(self):
        for file in (source.REGISTRY, source.COMPAT, source.INVENTORY):
            with self.subTest(file=file):
                self.git("checkout", self.base, "--", file)
                self.candidate = self.commit()
                with self.assertRaises(ValueError):
                    self.make()

    def test_registry_may_not_carry_extra_code(self):
        self.change(source.REGISTRY, "import fcntl", "import fcntl\nprint(1)")
        self.candidate = self.commit()
        with self.assertRaises(ValueError):
            self.make()

    def test_exact_base_tag_required(self):
        self.git("tag", "-d", "v" + self.version)
        with self.assertRaises(ValueError):
            self.make()

    def test_no_python_payload_or_non_additive_sql(self):
        for module in (
            MODULE + "print(1)\n",
            MODULE.replace("EXAMPLE_SCHEMA", "OTHER"),
            *(
                MODULE.replace(SQL, SQL + "\n" + extra)
                for extra in (
                    'ATTACH DATABASE ":memory:" AS extra;',
                    "DROP TABLE example_settings;",
                    "INSERT INTO example_settings VALUES(1);",
                    "CREATE TEMP TABLE t(n);",
                    "CREATE TRIGGER tr AFTER INSERT ON example_settings BEGIN DELETE FROM topics; END;",
                    "CREATE TABLE other AS SELECT * FROM example_settings;",
                    "PRAGMA user_version=5;",
                )
            ),
        ):
            with self.subTest(module=module), self.assertRaises(ValueError):
                source.classify(module.encode(), "EXAMPLE_SCHEMA")

    def test_packaging_refuses_source_drift_before_network(self):
        plan, _ = self.apply()
        self.write("extra", "unreviewed")
        with patch.object(tool, "Publisher") as publisher, self.assertRaises(ValueError):
            tool.package(plan, self.commit(), "example/repo", self.root / "pair")
        publisher.assert_not_called()
        self.assertFalse((self.root / "pair").exists())

    def test_immutable_trigger_over_new_table_and_duplicate_review_fields(self):
        trigger = "CREATE TRIGGER IF NOT EXISTS immutable BEFORE DELETE ON example_settings\nBEGIN SELECT RAISE(ABORT, 'immutable'); END;"
        self.assertEqual(
            source.classify(MODULE.replace(SQL, SQL + "\n" + trigger).encode(), "EXAMPLE_SCHEMA"),
            {"example_settings"},
        )
        with self.assertRaises(ValueError):
            json.loads('{"key": false, "key": true}', object_pairs_hook=tool.unique)

    def published_pair(self):
        self.change("pyproject.toml", f'version = "{self.version}"', 'version = "1.2.4"')
        self.candidate = self.commit()
        self.git("tag", "v1.2.4")
        plan, rollback = self.apply()
        self.git("tag", "v1.2.3")
        return plan, rollback

    def assets(self, installation, provenance, run):
        revision = provenance["git_sha"]
        release = provenance["tag"][1:]
        folder = Path(installation["ops_dir"]) / release
        folder.mkdir()
        wheel = folder / "example.whl"
        with zipfile.ZipFile(wheel, "w") as archive:
            archive.writestr("example.dist-info/METADATA", f"Version: {release}\n")
            archive.writestr(
                "hermes_codex_router/_build_info.py",
                f'PACKAGE_VERSION = "{release}"\nGIT_SHA = "{revision}"\nBUILT_AT = "2026-12-12T01:00:00+00:00"\nCLEAN_TREE = True\n',
            )
            for name in (
                self.module,
                *source.INVENTORY_DEPS,
                source.COMPAT,
                source.REGISTRY,
                source.INVENTORY,
            ):
                archive.writestr(name.removeprefix("src/"), source.read(self.root, revision, name))
        return {
            "schema_max": self.new,
            "explicit_artifact_loss_declaration": revision == self.candidate,
        }, wheel

    def test_package_binds_two_verified_wheels_and_publishes_receipt_last(self):
        plan, rollback = self.published_pair()
        output = self.root / "pair"
        with (
            patch.object(tool, "Publisher") as publisher,
            patch.object(tool, "verified_assets", side_effect=self.assets),
            patch.object(tool, "run_release_dry_run") as dry,
        ):
            publisher.return_value.catalog.side_effect = lambda tag, rev, scratch: {
                "tag": tag,
                "git_sha": rev,
            }
            dry.return_value = SimpleNamespace(
                durable_work_preserved=True,
                rollback_pointer_restored=True,
                manifest_verified=True,
                schema_after_rollout=self.new,
                schema_after_rollback=self.old,
            )
            with self.assertRaisesRegex(ValueError, "rehearsal"):
                tool.package(plan, rollback, "example/repo", output)
            self.assertFalse(output.exists())
            dry.return_value.schema_after_rollback = self.new
            receipt = tool.package(plan, rollback, "example/repo", output)
            self.assertEqual(json.loads((output / "pair.json").read_text()), receipt)
            self.assertIs(receipt["attended_only"], True)
            self.assertEqual(receipt["migration_sha256"], self.review["migration_sha256"])
            record = self.root / f"tests/rollback_reviews/schema{self.new}.json"
            self.assertEqual(
                receipt["review_sha256"], hashlib.sha256(record.read_bytes()).hexdigest()
            )
            self.assertEqual((output / "pair.json").stat().st_mode & 0o777, 0o600)
            for role, sha in [("candidate", self.candidate), ("rollback", rollback)]:
                evidence = receipt["releases"][role]
                self.assertEqual(evidence["git_sha"], sha)
                wheel = output / evidence["directory"] / "example.whl"
                self.assertEqual(
                    hashlib.sha256(wheel.read_bytes()).hexdigest(), evidence["wheel_sha256"]
                )
            with self.assertRaisesRegex(ValueError, "exists"):
                tool.package(plan, rollback, "example/repo", output)

    def test_wrong_capability_or_source_refuses_before_rehearsal(self):
        plan, rollback = self.published_pair()
        _, wheel = self.assets({"ops_dir": self.root}, {"tag": "v1.2.3", "git_sha": rollback}, None)
        with self.assertRaisesRegex(ValueError, "role mismatch"):
            tool.verify_wheel(plan, rollback, plan.release, wheel, True)
        with (
            patch.object(source, "read", return_value="unexpected"),
            self.assertRaisesRegex(ValueError, "pinned source"),
        ):
            tool.verify_wheel(plan, rollback, plan.release, wheel, False)

    def test_rejects_changed_inventory_logic_despite_matching_bound_and_classification(self):
        self.change(
            source.INVENTORY,
            "def _valid_sha(",
            'def _new_document_reader():\n    return "example_settings"\n\n\ndef _valid_sha(',
        )
        self.candidate = self.commit()
        with self.assertRaisesRegex(ValueError, "inventory"):
            self.make()

    def test_allows_only_bound_annotation_not_other_inventory_edits(self):
        self.change(
            source.INVENTORY,
            f"_MAX_SCHEMA = {self.new}",
            f"# Numeric settings only.\n_MAX_SCHEMA = {self.new}",
        )
        self.candidate = self.commit()
        self.assertNotIn("Numeric settings only.", self.make().after[source.INVENTORY])
        self.change(
            source.INVENTORY, "# Numeric settings only.", "extra = 1\n# Numeric settings only."
        )
        self.candidate = self.commit()
        with self.assertRaisesRegex(ValueError, "inventory"):
            self.make()

    def test_generated_gate_detects_collision_even_with_if_not_exists(self):
        import runpy

        from hermes_codex_router import migrations

        path = self.root / "generated.py"
        path.write_text(source.migration_test(62, 63, {"topics"}))
        case = runpy.run_path(str(path))["Schema63RollbackTests"]("test_backup_and_reopen")
        with patch.object(
            migrations, "MIGRATION_63", "CREATE TABLE IF NOT EXISTS topics (id INTEGER);\n"
        ):
            result = case.run()
        self.assertEqual(result.errors, [])
        self.assertEqual(len(result.failures), 1)
        self.assertIn("before.isdisjoint(TABLES)", result.failures[0][1])

    def test_rejects_inventory_helper_changes_even_with_valid_table_review(self):
        original = self.candidate
        for module in (
            "schema_artifact_losses",
            "artifact_loss_state",
            "delivery_receipts",
            "artifact_capabilities",
        ):
            with self.subTest(module=module):
                self.git("checkout", "--detach", original)
                file = source.PKG + module + ".py"
                self.write(
                    file, 'ARTIFACT_LOSS_TABLES = ("artifact_loss_items", "example_settings")\n'
                )
                self.candidate = self.commit()
                with self.assertRaisesRegex(ValueError, "inventory dependency"):
                    self.make()

    def test_inventory_imports_stay_in_the_reviewed_set(self):
        local = set()
        for name in (source.INVENTORY, *source.INVENTORY_DEPS):
            for node in ast.walk(ast.parse((ROOT / name).read_bytes())):
                if isinstance(node, ast.ImportFrom) and node.level:
                    self.assertEqual(node.level, 1)
                    local.update([node.module] if node.module else [a.name for a in node.names])
                elif isinstance(node, (ast.ImportFrom, ast.Import)):
                    modules = (
                        [node.module or ""]
                        if isinstance(node, ast.ImportFrom)
                        else [a.name for a in node.names]
                    )
                    self.assertFalse(any(m.split(".")[0] == "hermes_codex_router" for m in modules))
        self.assertEqual(
            {source.PKG + module + ".py" for module in local}, set(source.INVENTORY_DEPS)
        )

    def test_wheel_must_match_inventory_helper_blobs(self):
        plan, rollback = self.published_pair()
        _, wheel = self.assets({"ops_dir": self.root}, {"tag": "v1.2.3", "git_sha": rollback}, None)
        original = source.read
        for helper in source.INVENTORY_DEPS:

            def read(root, revision, name):
                return "changed" if name == helper else original(root, revision, name)

            with (
                self.subTest(helper=helper),
                patch.object(source, "read", side_effect=read),
                self.assertRaisesRegex(ValueError, "pinned source"),
            ):
                tool.verify_wheel(plan, rollback, plan.release, wheel, False)
