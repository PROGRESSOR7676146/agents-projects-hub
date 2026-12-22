"""Offline qualification of a versioned Codex tree, without a real registry or service."""

import hashlib
import io
import json
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from hermes_codex_router import cli_store as core
from hermes_codex_router import codex_package as npm


def package(version="1.2.3", extra=None, payload=b"binary"):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as archive:
        files = {
            "package.json": json.dumps(
                {"name": "@openai/codex", "version": version + "-linux-x64"}
            ).encode(),
            npm.ROOT + "/codex-package.json": json.dumps(npm.layout(version)).encode(),
            npm.ROOT + "/bin/codex": payload,
            npm.ROOT + "/codex-path/rg": b"rg",
            npm.ROOT + "/codex-resources/bwrap": b"wrap",
        }
        for name, data in files.items():
            entry = tarfile.TarInfo("package/" + name)
            entry.mode = 0o644 if name.endswith(".json") else 0o755
            entry.size = len(data)
            archive.addfile(entry, io.BytesIO(data))
        if extra is not None:
            archive.addfile(extra)
    buf.seek(0)
    return buf


class StoreFixture(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = self.root / "store"
        core.initialize(self.store, "codex")


class StoreTests(StoreFixture):
    def test_component_confusion_and_unmarked_content(self):
        with self.assertRaises(ValueError):
            core.initialize(self.store, "claude")
        with self.assertRaises(ValueError):
            core.initialize(self.root, "codex")

    def test_rejected_before_unpack(self):
        with patch.object(npm, "publish") as publish:
            with self.assertRaises(ValueError):
                npm.admit(self.store, "1.2.3", {"dist": {}}, package(), now=100)
            publish.assert_not_called()

    def test_reject_unsupported_archive_members(self):
        for name, kind in [
            ("package/../oops", tarfile.REGTYPE),
            ("/package/bin", tarfile.REGTYPE),
            ("package/bin", tarfile.SYMTYPE),
            ("package/device", tarfile.CHRTYPE),
            ("package/bin", tarfile.LNKTYPE),
            ("package/package.json", tarfile.REGTYPE),
        ]:
            entry = tarfile.TarInfo(name)
            entry.type = kind
            with self.subTest(name=name, kind=kind), self.assertRaises(ValueError):
                npm.publish(self.store, "1.2.3", package(extra=entry), now=10)
        self.assertFalse(list((self.store / "objects").iterdir()))

    def test_immutable_identity_age_and_drift(self):
        obj = npm.publish(self.store, "1.2.3", package(), now=10)
        self.assertEqual(obj, npm.publish(self.store, "1.2.3", package(), now=20))
        binary = npm.verify(self.store, obj)
        self.assertEqual(binary.read_bytes(), b"binary")
        self.assertEqual(obj["entry_sha256"], hashlib.sha256(b"binary").hexdigest())
        self.assertFalse(binary.stat().st_mode & 0o222)
        with self.assertRaises(ValueError):
            npm.publish(self.store, "1.2.3", package(payload=b"replacement"), now=30)
        helper = binary.parent.parent / "codex-path/rg"
        helper.chmod(0o400)
        with self.assertRaises(ValueError):
            npm.verify(self.store, obj)

    def test_selection_ignores_unaged_newer_minor_but_skips_superseded_patch(self):
        items = [
            dict(version=v, admitted_at=t)
            for v, t in [("1.1.0", 1), ("1.2.0", 1), ("1.3.0", 99999)]
        ]
        self.assertEqual(core.choose(items, "1.0.0", 100000, ["1.2.1"]), items[0])
        self.assertIsNone(core.choose(items, "1.2.0", 100000, []))
        self.assertIsNone(core.choose(items, "1.1.0", 100000, ["1.2.1"]))

    def test_launch_uses_manifest_and_keeps_lock_for_process_lifetime(self):
        from hermes_codex_router.codex_launcher import launch

        obj = npm.publish(
            self.store, "1.2.3", package(payload=b'#!/bin/sh\necho "$1"\nread line\n'), now=10
        )
        binary = npm.verify(self.store, obj)
        manifest = self.root / "manifest.json"
        core.write(
            manifest,
            {
                "codex_binary": {"path": str(binary), "sha256": obj["entry_sha256"]},
                "codex_home": str(self.root),
            },
        )
        with self.assertRaises(OSError), launch(self.store, manifest):
            self.fail("no committed selection")
        core.write(self.store / "active.json", {"active": obj})
        with launch(self.store, manifest) as (entry, fd, env):
            process = subprocess.Popen(
                [entry, "a ; b"],
                env=env,
                pass_fds=(fd,),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
            )
        try:
            assert process.stdout is not None
            self.assertEqual(process.stdout.readline(), b"a ; b\n")
            with self.assertRaises(BlockingIOError), core.lock(self.store, exclusive=True):
                self.fail("client did not hold lock")
        finally:
            process.communicate(b"x\n", timeout=5)
        with core.lock(self.store, exclusive=True):
            core.write(self.store / "pending.json", {})
        with self.assertRaises(ValueError), launch(self.store, manifest):
            self.fail("pending switch")
        (self.store / "pending.json").unlink()
        core.write(
            manifest, {"codex_binary": {"path": "/bin/false", "sha256": obj["entry_sha256"]}}
        )
        with self.assertRaises(ValueError), launch(self.store, manifest):
            self.fail("foreign pin")

    def test_inactive_qualification_and_passive_status(self):
        from hermes_codex_router.codex_store_command import qualify, status

        release = "a" * 40
        native = self.root / "native"
        native.write_bytes(b"binary")
        native.chmod(0o500)
        manifest = self.root / "manifest"
        core.write(
            manifest,
            dict(
                hub_git_sha=release, codex_binary={"path": str(native), "sha256": core.sha(native)}
            ),
        )
        before = manifest.read_bytes()

        def fetch(store, version, **options):
            return npm.publish(store, version, package(version), now=10, **options)

        with patch("hermes_codex_router.codex_gate.run", return_value="passed") as probe:
            result = qualify(
                self.store, manifest, release, "1.2.3", "1.3.0", fetch=fetch, probe=probe
            )
            self.assertEqual(probe.call_count, 2)
            self.assertEqual(result["outcome"], "passed")
        self.assertEqual(manifest.read_bytes(), before)
        report = status(self.store, manifest, release)
        self.assertEqual(report["outcome"], "inactive")
        self.assertIsNone(report["active"])
        self.assertEqual(len(report["candidates"]), 2)
        self.assertFalse((self.store / "active.json").exists())

    def test_authentication_rejects_unsigned_mismatch_and_unknown_key(self):
        import base64

        archive = package()
        data = archive.getvalue()
        version = "1.2.3"
        signature = {"keyid": "unknown", "sig": "AQ=="}
        dist = {
            "tarball": npm._url(version),
            "integrity": "sha512-" + base64.b64encode(hashlib.sha512(data).digest()).decode(),
            "signatures": [signature],
        }
        metadata = dict(name=npm.NAME, version=version + "-linux-x64", dist=dist)
        with self.assertRaisesRegex(ValueError, "untrusted_signature"):
            npm.authenticate(version, metadata, archive)
        signature["keyid"] = npm.KEY_ID
        with self.assertRaisesRegex(ValueError, "untrusted_signature"):
            npm.authenticate(version, metadata, archive)
        with self.assertRaisesRegex(ValueError, "integrity_mismatch"):
            npm.authenticate(version, metadata, io.BytesIO(data + b"x"))
        dist["tarball"] = "https://example.com/untrusted"
        with self.assertRaisesRegex(ValueError, "wrong_package"):
            npm.authenticate(version, metadata, archive)

    def test_unavailable_gate_is_inconclusive(self):
        from hermes_codex_router import codex_gate

        with (
            patch.object(codex_gate, "command", side_effect=FileNotFoundError),
            patch.object(codex_gate.subprocess, "run") as launch,
        ):
            self.assertEqual(
                codex_gate.run(self.root / "first", self.root / "old", "1.2.3"), "inconclusive"
            )
            launch.assert_not_called()
        with (
            patch.object(codex_gate, "command", return_value=["example"]),
            patch.object(
                codex_gate.subprocess, "run", side_effect=subprocess.TimeoutExpired("gate", 1)
            ) as launch,
        ):
            answer = codex_gate.run(
                self.root / "first/bin/codex", self.root / "old/bin/codex", "1.2.3"
            )
        launch.assert_called_once()
        self.assertEqual(answer, "inconclusive")

    def test_host_dispatch_binds_exact_installed_runtime_and_rejects_unknown_result(self):
        import contextlib
        from types import SimpleNamespace

        from scripts import hub_deploy as deploy

        rev = "a" * 40
        install = dict(ops_dir=str(self.root), codex_manifest=str(self.root / "manifest"))
        active = dict(root=str(self.root), git_sha=rev)
        reply = dict(schema=1, cli="codex", release=rev, outcome="inactive", activated=False)

        def run(argv, *, input, timeout):
            self.assertEqual(
                argv,
                [
                    str(self.root / "venv/bin/python"),
                    "-I",
                    "-B",
                    "-m",
                    "hermes_codex_router.codex_store_command",
                ],
            )
            self.assertEqual(json.loads(input)["release"], rev)
            with self.assertRaises(BlockingIOError), deploy._lock(install):
                self.fail("not serialized")
            return SimpleNamespace(stdout=json.dumps(reply))

        argv = ["cli-status", "--cli", "codex", "--installation", "example"]
        with (
            patch.object(deploy, "load_installation", return_value=install),
            patch.object(deploy, "configured_release", return_value=active),
            patch.object(deploy, "_check_runtime"),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(deploy.main(argv, runner=run), 0)
            reply["release"] = "f" * 40
            self.assertEqual(deploy.main(argv, runner=run), 3)
            reply["release"] = rev
            reply["outcome"] = "unknown"
            self.assertEqual(deploy.main(argv, runner=run), 3)
            reply["outcome"] = "passed"
            self.assertEqual(deploy.main(argv, runner=run), 3)
            reply["outcome"] = "refused"
            del reply["release"]
            self.assertEqual(deploy.main(argv, runner=run), 3)

    def test_foreign_seed_writes_no_admission(self):
        with self.assertRaisesRegex(ValueError, "seed_mismatch"):
            npm.publish(self.store, "1.2.3", package(), now=10, expected_entry="b" * 64)
        self.assertFalse(list((self.store / "candidates").iterdir()))
        self.assertFalse(list((self.store / "objects").iterdir()))

    def test_initialization_failure_leaves_no_partial_store(self):
        store = self.root / "another"
        with patch.object(core, "write", side_effect=OSError), self.assertRaises(OSError):
            core.initialize(store, "codex")
        self.assertFalse(store.exists())
        core.initialize(store, "codex")

    def test_capacity_refusal_preserves_admitted_object(self):
        first = npm.publish(self.store, "1.2.3", package(), now=10)
        with (
            patch.object(npm, "MAX_OBJECTS", 1),
            self.assertRaisesRegex(ValueError, "store_capacity"),
        ):
            npm.publish(self.store, "1.2.4", package("1.2.4"), now=11)
        self.assertTrue(npm.verify(self.store, first).exists())
