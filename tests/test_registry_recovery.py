from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from hermes_codex_router.cli import main
from hermes_codex_router.project_admin import registry_lock
from hermes_codex_router.registry import RegistryError, load_registry
from hermes_codex_router.registry_recovery import recover_registry


class RegistryRecoveryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.good = self.base / "good"
        (self.good / "project" / ".git").mkdir(parents=True)
        self.missing = self.base / "missing"
        self.registry = self.base / "registry.json"
        self.doc = {
            "schema_version": 1,
            "allowed_roots": [str(self.good), str(self.missing)],
            "projects": [
                {
                    "project_id": "keep",
                    "display_name": "Keep",
                    "topic_name": "Keep",
                    "root": str(self.good / "project"),
                },
                {
                    "project_id": "absent",
                    "display_name": "Absent",
                    "topic_name": "Absent",
                    "root": str(self.missing / "project"),
                },
            ],
            "extra": {"keep": True},
        }
        self.write()

    def write(self) -> None:
        self.registry.write_text(json.dumps(self.doc), encoding="utf-8")

    def run_recovery(self, token: str | None = None) -> dict:
        return recover_registry(
            self.registry, project_id="absent", allowed_root=str(self.missing), snapshot=token
        )

    def test_registry_and_parent_symlinks_refuse(self) -> None:
        alias = self.base / "alias"
        alias.symlink_to(self.base, target_is_directory=True)
        with self.assertRaises((RegistryError, OSError)):
            recover_registry(
                alias / self.registry.name, project_id="absent", allowed_root=str(self.missing)
            )
        link = self.base / "registry-link"
        link.symlink_to(self.registry)
        with self.assertRaises((RegistryError, OSError)):
            recover_registry(link, project_id="absent", allowed_root=str(self.missing))

    def test_lock_symlink_never_changes_target_permissions(self) -> None:
        victim = self.base / "victim"
        victim.write_text("unrelated")
        victim.chmod(0o644)
        (self.base / ".registry.json.lock").symlink_to(victim)
        with self.assertRaises((RegistryError, OSError)):
            self.run_recovery()
        self.assertEqual(victim.stat().st_mode & 0o777, 0o644)
        self.assertEqual(victim.read_text(), "unrelated")

    def test_source_symlink_and_hardlink_refuse(self) -> None:
        other = self.base / "other"
        os.link(self.registry, other)
        with self.assertRaises((RegistryError, OSError)):
            self.run_recovery()
        other.unlink()
        self.registry.rename(other)
        self.registry.symlink_to(other)
        with self.assertRaises((RegistryError, OSError)):
            self.run_recovery()
        self.assertEqual(other.read_text(), json.dumps(self.doc))

    def test_source_substitution_after_open_refuses(self) -> None:
        before = self.registry.read_bytes()
        moved = self.base / "original"
        victim = self.base / "victim"
        victim.write_text("foreign")
        real_open = os.open
        swapped = False

        def swap_after_open(path: Any, flags: int, *args: Any, **kwargs: Any) -> int:
            nonlocal swapped
            fd = real_open(path, flags, *args, **kwargs)
            if path == self.registry.name and not swapped:
                swapped = True
                self.registry.rename(moved)
                self.registry.symlink_to(victim)
            return fd

        with patch("hermes_codex_router.registry_recovery.os.open", side_effect=swap_after_open):
            with self.assertRaises((RegistryError, OSError)):
                self.run_recovery()
        self.assertTrue(swapped)
        self.assertEqual(moved.read_bytes(), before)
        self.assertEqual(victim.read_text(), "foreign")

    def test_lock_replacement_and_candidate_mutation_refuse(self) -> None:
        for attack in ("lock", "candidate"):
            with self.subTest(attack=attack):
                token = self.run_recovery()["snapshot"]
                before = self.registry.read_bytes()
                lock = self.base / ".registry.json.lock"
                old_lock = self.base / "old-lock"

                def attack_after_validation(candidate: Path, **kwargs: Any) -> object:
                    result = load_registry(candidate, **kwargs)
                    if attack == "lock":
                        lock.rename(old_lock)
                        lock.write_text("")
                    else:
                        candidate.write_bytes(b"{}")
                    return result

                with patch(
                    "hermes_codex_router.registry_recovery.load_registry",
                    side_effect=attack_after_validation,
                ):
                    with self.assertRaises((RegistryError, OSError)):
                        self.run_recovery(token)
                self.assertEqual(self.registry.read_bytes(), before)
                if attack == "lock":
                    lock.unlink()
                    old_lock.rename(lock)

    def test_replaced_lock_while_waiting_refuses(self) -> None:
        lock = self.base / ".registry.json.lock"
        old_lock = self.base / "old-lock"
        before = self.registry.read_bytes()
        attempted = threading.Event()
        errors: list[Exception] = []
        original_flock = __import__("fcntl").flock

        def observe_flock(fd: int, operation: int) -> None:
            import fcntl

            if (
                threading.current_thread() is not threading.main_thread()
                and operation == fcntl.LOCK_EX
            ):
                attempted.set()
            original_flock(fd, operation)

        def recover() -> None:
            try:
                self.run_recovery()
            except Exception as exc:
                errors.append(exc)

        with registry_lock(self.registry):
            with patch("hermes_codex_router.project_admin.fcntl.flock", side_effect=observe_flock):
                thread = threading.Thread(target=recover)
                thread.start()
                self.assertTrue(attempted.wait(2))
                lock.rename(old_lock)
                lock.write_text("")
        thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], RegistryError)
        self.assertEqual(self.registry.read_bytes(), before)

    def test_source_hardlink_and_replacement_during_validation_refuse(self) -> None:
        for attack in ("hardlink", "replace"):
            with self.subTest(attack=attack):
                token = self.run_recovery()["snapshot"]
                before = self.registry.read_bytes()
                other = self.base / "other"

                def attack_after_validation(candidate: Path, **kwargs: Any) -> object:
                    result = load_registry(candidate, **kwargs)
                    if attack == "hardlink":
                        os.link(self.registry, other)
                    else:
                        other.write_bytes(before)
                        os.replace(other, self.registry)
                    return result

                with patch(
                    "hermes_codex_router.registry_recovery.load_registry",
                    side_effect=attack_after_validation,
                ):
                    with self.assertRaises((RegistryError, OSError)):
                        self.run_recovery(token)
                self.assertEqual(self.registry.read_bytes(), before)
                other.unlink(missing_ok=True)

    def test_candidate_swap_is_not_installed_or_unlinked(self) -> None:
        token = self.run_recovery()["snapshot"]
        before = self.registry.read_bytes()
        victim = self.base / "victim"
        victim.write_text("foreign")
        swapped = []

        def swap_after_validation(candidate: Path, **kwargs: Any) -> object:
            result = load_registry(candidate, **kwargs)
            candidate.unlink()
            os.link(victim, candidate)
            swapped.append(candidate)
            return result

        with patch(
            "hermes_codex_router.registry_recovery.load_registry", side_effect=swap_after_validation
        ):
            with self.assertRaises((RegistryError, OSError)):
                self.run_recovery(token)
        self.assertEqual(self.registry.read_bytes(), before)
        self.assertEqual(victim.read_text(), "foreign")
        self.assertTrue(swapped[0].exists())

    def test_parent_replaced_during_validation_refuses(self) -> None:
        token = self.run_recovery()["snapshot"]
        before = self.registry.read_bytes()
        original = self.base / "nested"
        original.mkdir()
        registry = original / "registry.json"
        registry.write_bytes(before)
        token = recover_registry(registry, project_id="absent", allowed_root=str(self.missing))[
            "snapshot"
        ]
        moved = self.base / "moved"

        def swap_parent(candidate: Path, **kwargs: Any) -> object:
            result = load_registry(candidate, **kwargs)
            original.rename(moved)
            original.mkdir()
            (original / "registry.json").write_bytes(before)
            return result

        with patch("hermes_codex_router.registry_recovery.load_registry", side_effect=swap_parent):
            with self.assertRaises((RegistryError, OSError)):
                recover_registry(
                    registry, project_id="absent", allowed_root=str(self.missing), snapshot=token
                )
        self.assertEqual((moved / "registry.json").read_bytes(), before)
        self.assertEqual(registry.read_bytes(), before)

    def test_independent_missing_project_and_allowed_root(self) -> None:
        self.doc["projects"][1]["root"] = str(self.good / "absent-project")
        self.write()
        before = self.registry.read_bytes()
        preview = self.run_recovery()
        self.assertEqual(self.registry.read_bytes(), before)
        result = self.run_recovery(preview["snapshot"])
        self.assertTrue(result["applied"])
        document = json.loads(self.registry.read_text())
        self.assertEqual(document["projects"], self.doc["projects"][:1])
        self.assertEqual(document["allowed_roots"], [str(self.good)])
        self.assertEqual(document["extra"], self.doc["extra"])
        self.assertEqual(load_registry(self.registry).projects[0].project_id, "keep")

    def test_independent_paths_must_remain_missing(self) -> None:
        project_path = self.good / "absent-project"
        self.doc["projects"][1]["root"] = str(project_path)
        self.write()
        for path in (project_path, self.missing):
            with self.subTest(path=path.name):
                token = self.run_recovery()["snapshot"]
                before = self.registry.read_bytes()
                path.mkdir()
                try:
                    with self.assertRaisesRegex(RegistryError, "selected path exists"):
                        self.run_recovery()
                    with self.assertRaisesRegex(RegistryError, "selected path exists"):
                        self.run_recovery(token)
                    self.assertEqual(self.registry.read_bytes(), before)
                finally:
                    path.rmdir()

    def test_independent_paths_rechecked_after_candidate_validation(self) -> None:
        project_path = self.good / "absent-project"
        self.doc["projects"][1]["root"] = str(project_path)
        self.write()
        for path in (project_path, self.missing):
            with self.subTest(path=path.name):
                token = self.run_recovery()["snapshot"]
                before = self.registry.read_bytes()

                def validate_and_recreate(candidate: Path, **kwargs: Any) -> object:
                    result = load_registry(candidate, **kwargs)
                    path.mkdir()
                    return result

                try:
                    with patch(
                        "hermes_codex_router.registry_recovery.load_registry",
                        side_effect=validate_and_recreate,
                    ):
                        with self.assertRaisesRegex(RegistryError, "selected path exists"):
                            self.run_recovery(token)
                    self.assertEqual(self.registry.read_bytes(), before)
                finally:
                    if path.exists():
                        path.rmdir()

    def test_preview_apply_and_retains_unselected_data(self) -> None:
        before = self.registry.read_bytes()
        preview = self.run_recovery()
        self.assertEqual(self.registry.read_bytes(), before)
        self.assertFalse(self.missing.exists())
        result = self.run_recovery(preview["snapshot"])
        self.assertTrue(result["applied"])
        document = json.loads(self.registry.read_text())
        self.assertEqual(document["projects"], self.doc["projects"][:1])
        self.assertEqual(document["allowed_roots"], [str(self.good)])
        self.assertEqual(document["extra"], self.doc["extra"])
        self.assertEqual(load_registry(self.registry).projects[0].project_id, "keep")
        self.assertFalse(self.missing.exists())

    def test_snapshot_refuses_identical_file_replacement(self) -> None:
        token = self.run_recovery()["snapshot"]
        original = self.registry.read_bytes()
        before = self.registry.stat()
        replacement = self.base / "replacement.json"
        replacement.write_bytes(original)
        os.replace(replacement, self.registry)
        self.assertNotEqual(self.registry.stat().st_ino, before.st_ino)
        with self.assertRaisesRegex(RegistryError, "snapshot"):
            self.run_recovery(token)
        self.assertEqual(self.registry.read_bytes(), original)

    def test_cooperative_replace_immediately_after_source_open(self) -> None:
        replacement = self.base / "cooperative-new.json"
        replacement.write_bytes(self.registry.read_bytes())
        real_open = os.open
        replaced = False

        def swap_after_open(path: Any, flags: int, *args: Any, **kwargs: Any) -> int:
            nonlocal replaced
            fd = real_open(path, flags, *args, **kwargs)
            if path == self.registry.name and not replaced:
                replaced = True
                os.replace(replacement, self.registry)
            return fd

        with patch("hermes_codex_router.registry_recovery.os.open", side_effect=swap_after_open):
            result = self.run_recovery()
        self.assertTrue(replaced)
        self.assertFalse(result["applied"])

    def test_missing_path_ancestor_replaced_midwalk_refuses(self) -> None:
        from hermes_codex_router.registry_recovery import _require_missing

        parent = self.base / "walk-parent"
        parent.mkdir()
        moved = self.base / "moved-parent"
        other = self.base / "other-parent"
        other.mkdir()
        (other / "absent-target").write_text("present")
        real_stat = os.stat
        swapped = False

        def swap_before_stat(path: Any, *args: Any, **kwargs: Any) -> os.stat_result:
            nonlocal swapped
            if path == "absent-target" and not swapped:
                swapped = True
                parent.rename(moved)
                parent.symlink_to(other, target_is_directory=True)
            return real_stat(path, *args, **kwargs)

        with patch("hermes_codex_router.registry_recovery.os.stat", side_effect=swap_before_stat):
            with self.assertRaises(RegistryError):
                _require_missing(parent / "absent-target")
        self.assertTrue(swapped)

    def test_stale_snapshot_and_selection_binding(self) -> None:
        token = self.run_recovery()["snapshot"]
        self.registry.write_text(self.registry.read_text() + " ", encoding="utf-8")
        before = self.registry.read_bytes()
        with self.assertRaisesRegex(RegistryError, "snapshot"):
            self.run_recovery(token)
        self.assertEqual(self.registry.read_bytes(), before)
        with self.assertRaises(RegistryError):
            recover_registry(
                self.registry, project_id="keep", allowed_root=str(self.missing), snapshot=token
            )

    def test_absent_and_duplicate_selections_refuse(self) -> None:
        for mutation in ("no_project", "duplicate_project", "no_root", "duplicate_root"):
            with self.subTest(mutation=mutation):
                original = json.loads(json.dumps(self.doc))
                if mutation == "no_project":
                    self.doc["projects"].pop()
                elif mutation == "duplicate_project":
                    self.doc["projects"].append(self.doc["projects"][-1])
                elif mutation == "no_root":
                    self.doc["allowed_roots"].pop()
                else:
                    self.doc["allowed_roots"].append(str(self.missing))
                self.write()
                before = self.registry.read_bytes()
                with self.assertRaises(RegistryError):
                    self.run_recovery()
                self.assertEqual(self.registry.read_bytes(), before)
                self.doc = original

    def test_alias_duplicates_refuse(self) -> None:
        for kind in ("id", "root"):
            with self.subTest(kind=kind):
                original = json.loads(json.dumps(self.doc))
                if kind == "id":
                    duplicate = dict(self.doc["projects"][-1])
                    duplicate["project_id"] = " absent "
                    duplicate["topic_name"] = "Different"
                    (self.good / "second" / ".git").mkdir(parents=True, exist_ok=True)
                    duplicate["root"] = str(self.good / "second")
                    self.doc["projects"].append(duplicate)
                else:
                    self.doc["allowed_roots"].append(str(self.base / "other" / ".." / "missing"))
                self.write()
                before = self.registry.read_bytes()
                with self.assertRaises(RegistryError):
                    self.run_recovery()
                self.assertEqual(self.registry.read_bytes(), before)
                self.doc = original

    def test_existing_project_or_allowed_root_refuses(self) -> None:
        (self.missing / "project").mkdir(parents=True)
        with self.assertRaises(RegistryError):
            self.run_recovery()
        (self.missing / "project").rmdir()
        with self.assertRaises(RegistryError):
            self.run_recovery()

    def test_remaining_project_under_removed_root_refuses_even_with_overlap(self) -> None:
        self.doc["allowed_roots"].append(str(self.base))
        self.doc["projects"][0]["root"] = str(self.missing / "other")
        self.write()
        before = self.registry.read_bytes()
        with self.assertRaises(RegistryError):
            self.run_recovery()
        self.assertEqual(self.registry.read_bytes(), before)

    def test_invalid_candidate_and_replace_failure_preserve_original(self) -> None:
        self.doc["projects"][0]["sandbox"] = "unsafe"
        self.write()
        before = self.registry.read_bytes()
        with self.assertRaises(RegistryError):
            self.run_recovery()
        self.assertEqual(self.registry.read_bytes(), before)
        del self.doc["projects"][0]["sandbox"]
        self.write()
        token = self.run_recovery()["snapshot"]
        before = self.registry.read_bytes()
        with patch(
            "hermes_codex_router.registry_recovery.os.replace", side_effect=OSError("fault")
        ):
            with self.assertRaises(RegistryError):
                self.run_recovery(token)
        self.assertEqual(self.registry.read_bytes(), before)
        self.assertEqual(
            list(self.base.glob(".registry.json.*")), [self.base / ".registry.json.lock"]
        )

    def test_reappearing_root_or_project_between_preview_and_apply_refuses(self) -> None:
        token = self.run_recovery()["snapshot"]
        self.missing.mkdir()
        before = self.registry.read_bytes()
        with self.assertRaises(RegistryError):
            self.run_recovery(token)
        self.assertEqual(self.registry.read_bytes(), before)

    def test_symlink_and_duplicate_json_keys_refuse(self) -> None:
        self.missing.symlink_to(self.base / "another-missing")
        before = self.registry.read_bytes()
        with self.assertRaises(RegistryError):
            self.run_recovery()
        self.assertEqual(self.registry.read_bytes(), before)
        self.missing.unlink()
        self.registry.write_text('{"schema_version": 1, "schema_version": 1}', encoding="utf-8")
        before = self.registry.read_bytes()
        with self.assertRaisesRegex(RegistryError, "duplicate"):
            self.run_recovery()
        self.assertEqual(self.registry.read_bytes(), before)

    def test_shared_lock_covers_snapshot_check(self) -> None:
        token = self.run_recovery()["snapshot"]
        entered = threading.Event()
        finished = threading.Event()
        errors: list[Exception] = []

        def apply() -> None:
            entered.set()
            try:
                self.run_recovery(token)
            except Exception as exc:
                errors.append(exc)
            finally:
                finished.set()

        with registry_lock(self.registry):
            thread = threading.Thread(target=apply)
            thread.start()
            self.assertTrue(entered.wait(2))
            self.assertFalse(finished.wait(0.1))
            self.registry.write_text(self.registry.read_text() + " ", encoding="utf-8")
            before = self.registry.read_bytes()
        thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], RegistryError)
        self.assertEqual(self.registry.read_bytes(), before)

    def test_rechecks_source_and_path_after_candidate_validation(self) -> None:
        for changed in ("registry", "root"):
            with self.subTest(changed=changed):
                token = self.run_recovery()["snapshot"]
                source = self.registry.read_bytes()

                def validate_and_race(candidate: Path, **kwargs: Any) -> object:
                    result = load_registry(candidate, **kwargs)
                    if changed == "registry":
                        self.registry.write_bytes(source + b" ")
                    else:
                        self.missing.mkdir()
                    return result

                with patch(
                    "hermes_codex_router.registry_recovery.load_registry",
                    side_effect=validate_and_race,
                ):
                    with self.assertRaises(RegistryError):
                        self.run_recovery(token)
                self.assertEqual(
                    self.registry.read_bytes(), source + b" " if changed == "registry" else source
                )
                if changed == "registry":
                    self.registry.write_bytes(source)
                else:
                    self.missing.rmdir()

    def test_cli_requires_apply_and_snapshot_together(self) -> None:
        args = [
            "registry-recover",
            str(self.registry),
            "--project-id",
            "absent",
            "--allowed-root",
            str(self.missing),
        ]
        before = self.registry.read_bytes()
        for suffix in (["--apply"], ["--snapshot", "example"]):
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main([*args, *suffix]), 2)
        self.assertEqual(self.registry.read_bytes(), before)

    def test_validated_candidate_is_atomically_replaced(self) -> None:
        token = self.run_recovery()["snapshot"]
        before = self.registry.read_bytes()
        import os

        replace = os.replace

        def verify_replace(source: str, target: str, **kwargs: int) -> None:
            self.assertEqual(self.registry.read_bytes(), before)
            self.assertEqual(load_registry(self.base / source).projects[0].project_id, "keep")
            self.assertEqual(target, self.registry.name)
            self.assertEqual(kwargs["src_dir_fd"], kwargs["dst_dir_fd"])
            replace(source, target, **kwargs)

        with patch("hermes_codex_router.registry_recovery.os.replace", side_effect=verify_replace):
            self.run_recovery(token)
        self.assertNotEqual(self.registry.read_bytes(), before)

    def test_directory_sync_failure_reports_replaced_uncertain_outcome(self) -> None:
        token = self.run_recovery()["snapshot"]
        before = self.registry.read_bytes()
        import os

        sync = os.fsync
        calls = 0

        def fail_directory_sync(fd: int) -> None:
            nonlocal calls
            calls += 1
            if calls == 2:
                raise OSError("fault")
            sync(fd)

        with patch(
            "hermes_codex_router.registry_recovery.os.fsync", side_effect=fail_directory_sync
        ):
            with self.assertRaisesRegex(RegistryError, "replaced.*uncertain"):
                self.run_recovery(token)
        self.assertNotEqual(self.registry.read_bytes(), before)
        self.assertEqual(load_registry(self.registry).projects[0].project_id, "keep")

    def test_cli_preview_and_apply(self) -> None:
        args = [
            "registry-recover",
            str(self.registry),
            "--project-id",
            "absent",
            "--allowed-root",
            str(self.missing),
        ]
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(args), 0)
        token = json.loads(output.getvalue())["snapshot"]
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main([*args, "--apply", "--snapshot", token]), 0)
        self.assertTrue(json.loads(output.getvalue())["applied"])

    def test_remaining_allowed_root_symlink_refuses(self) -> None:
        alias = self.base / "alias-good"
        alias.symlink_to(self.good, target_is_directory=True)
        self.doc["allowed_roots"][0] = str(alias)
        self.write()
        with self.assertRaises(RegistryError):
            self.run_recovery()

    def test_preview_has_no_candidate_and_bad_source_has_no_lock(self) -> None:
        self.run_recovery()
        self.assertEqual(
            list(self.base.glob(".registry.json.*")), [self.base / ".registry.json.lock"]
        )
        (self.base / ".registry.json.lock").unlink()
        self.registry.unlink()
        self.registry.symlink_to(self.good)
        with self.assertRaises(RegistryError):
            self.run_recovery()
        self.assertFalse((self.base / ".registry.json.lock").exists())

    def test_preview_never_creates_candidate_even_transiently(self) -> None:
        real_open = os.open

        def observe(path: Any, flags: int, *args: Any, **kwargs: Any) -> int:
            if (
                isinstance(path, str)
                and path.startswith(".registry.json.")
                and path != ".registry.json.lock"
            ):
                self.fail("preview created candidate")
            return real_open(path, flags, *args, **kwargs)

        with patch("hermes_codex_router.registry_recovery.os.open", side_effect=observe):
            self.run_recovery()

    def test_missing_ancestor_symlink_after_validation_refuses(self) -> None:
        for selection in ("root", "project"):
            with self.subTest(selection=selection):
                ancestor = self.base / ("ancestor-" + selection)
                ancestor.mkdir()
                target = self.base / ("target-" + selection)
                target.mkdir()
                if selection == "root":
                    self.missing = ancestor / "missing"
                    self.doc["allowed_roots"][1] = str(self.missing)
                else:
                    self.doc["projects"][1]["root"] = str(ancestor / "missing")
                self.write()
                token = self.run_recovery()["snapshot"]
                before = self.registry.read_bytes()

                def swap(path: Path, **kwargs: Any) -> object:
                    result = load_registry(path, **kwargs)
                    ancestor.rmdir()
                    ancestor.symlink_to(target, target_is_directory=True)
                    return result

                with patch("hermes_codex_router.registry_recovery.load_registry", side_effect=swap):
                    with self.assertRaises(RegistryError):
                        self.run_recovery(token)
                self.assertEqual(self.registry.read_bytes(), before)
                ancestor.unlink()
                if selection == "root":
                    self.missing = self.base / "missing"
                    self.doc["allowed_roots"][1] = str(self.missing)
                else:
                    self.doc["projects"][1]["root"] = str(self.missing / "project")

    def test_candidate_permissions_ignore_restrictive_umask(self) -> None:
        token = self.run_recovery()["snapshot"]
        previous = os.umask(0o777)
        try:
            self.run_recovery(token)
        finally:
            os.umask(previous)
        self.assertEqual(self.registry.stat().st_mode & 0o777, 0o600)

    def test_cli_symlink_error_is_safe(self) -> None:
        self.registry.unlink()
        self.registry.symlink_to(self.good)
        args = [
            "registry-recover",
            str(self.registry),
            "--project-id",
            "absent",
            "--allowed-root",
            str(self.missing),
        ]
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(args), 2)
        message = json.loads(output.getvalue())["error"]
        self.assertNotIn(str(self.base), message)

    def test_lock_failure_closes_without_unlock(self) -> None:
        import fcntl

        calls: list[int] = []

        def fail(fd: int, operation: int) -> None:
            calls.append(operation)
            raise OSError("lock failed")

        with patch("hermes_codex_router.project_admin.fcntl.flock", side_effect=fail):
            with self.assertRaisesRegex(OSError, "lock failed"):
                with registry_lock(self.registry):
                    pass
        self.assertEqual(calls, [fcntl.LOCK_EX])

    def test_cleanup_failure_preserves_original_error_and_closes_candidate(self) -> None:
        token = self.run_recovery()["snapshot"]
        opened: list[int] = []
        real_open = os.open

        def observe(path: Any, flags: int, *args: Any, **kwargs: Any) -> int:
            fd = real_open(path, flags, *args, **kwargs)
            if (
                isinstance(path, str)
                and path.startswith(".registry.json.")
                and path != ".registry.json.lock"
            ):
                opened.append(fd)
            return fd

        with (
            patch("hermes_codex_router.registry_recovery.os.open", side_effect=observe),
            patch(
                "hermes_codex_router.registry_recovery.os.replace", side_effect=OSError("original")
            ),
            patch(
                "hermes_codex_router.registry_recovery.os.unlink", side_effect=OSError("cleanup")
            ),
        ):
            with self.assertRaisesRegex(RegistryError, "filesystem"):
                self.run_recovery(token)
        self.assertEqual(len(opened), 1)
        with self.assertRaises(OSError):
            os.fstat(opened[0])

    def test_parent_moved_while_waiting_refuses_before_read(self) -> None:
        parent = self.base / "parent"
        parent.mkdir()
        registry = parent / "registry.json"
        registry.write_bytes(self.registry.read_bytes())
        moved = self.base / "moved-parent"
        attempted = threading.Event()
        errors: list[Exception] = []
        import fcntl

        real_flock = fcntl.flock

        def observe(fd: int, operation: int) -> None:
            if (
                threading.current_thread() is not threading.main_thread()
                and operation == fcntl.LOCK_EX
            ):
                attempted.set()
            real_flock(fd, operation)

        def recover() -> None:
            try:
                recover_registry(registry, project_id="absent", allowed_root=str(self.missing))
            except Exception as exc:
                errors.append(exc)

        with registry_lock(registry):
            with (
                patch("hermes_codex_router.project_admin.fcntl.flock", side_effect=observe),
                patch(
                    "hermes_codex_router.registry_recovery._read_fd",
                    side_effect=AssertionError("read before parent check"),
                ),
            ):
                thread = threading.Thread(target=recover)
                thread.start()
                self.assertTrue(attempted.wait(2))
                parent.rename(moved)
                parent.mkdir()
                (parent / "registry.json").write_bytes(self.registry.read_bytes())
        thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], RegistryError)

    def test_missing_ancestors_refuse_loop_not_directory_and_permission_error(self) -> None:
        import errno

        from hermes_codex_router.registry_recovery import _require_missing

        ancestor = self.base / "obstacle"
        ancestor.symlink_to(ancestor)
        with self.assertRaises(RegistryError):
            _require_missing(ancestor / "absent")
        ancestor.unlink()
        ancestor.write_text("file")
        with self.assertRaises(RegistryError):
            _require_missing(ancestor / "absent")
        real_stat = os.stat

        def deny(path: Any, *args: Any, **kwargs: Any) -> os.stat_result:
            if path == "obstacle":
                raise PermissionError(errno.EACCES, "denied")
            return real_stat(path, *args, **kwargs)

        self.doc["projects"][1]["root"] = str(ancestor / "absent")
        self.write()
        with patch("hermes_codex_router.registry_recovery.os.stat", side_effect=deny):
            with self.assertRaisesRegex(RegistryError, "filesystem"):
                self.run_recovery()

    def test_sqlite_neighbor_is_unchanged(self) -> None:
        import sqlite3

        neighbor = self.base / "state.sqlite"
        with sqlite3.connect(neighbor) as db:
            db.execute("CREATE TABLE records (value TEXT)")
            db.execute("INSERT INTO records VALUES (?)", ("fictional",))
        before = neighbor.read_bytes()
        token = self.run_recovery()["snapshot"]
        self.run_recovery(token)
        self.assertEqual(neighbor.read_bytes(), before)
        with sqlite3.connect(neighbor) as db:
            self.assertEqual(db.execute("SELECT value FROM records").fetchall(), [("fictional",)])

    def test_uncertain_directory_sync_survives_candidate_close_failure(self) -> None:
        token = self.run_recovery()["snapshot"]
        sync = os.fsync
        close = os.close
        candidate_fds: set[int] = set()
        open_file = os.open

        def observe(path: Any, flags: int, *args: Any, **kwargs: Any) -> int:
            fd = open_file(path, flags, *args, **kwargs)
            if (
                isinstance(path, str)
                and path.startswith(".registry.json.")
                and path != ".registry.json.lock"
            ):
                candidate_fds.add(fd)
            return fd

        def close_fault(fd: int) -> None:
            close(fd)
            if fd in candidate_fds:
                candidate_fds.remove(fd)
                raise OSError("close fault")

        def sync_fault(fd: int) -> None:
            if fd not in candidate_fds:
                raise OSError("directory fault")
            sync(fd)

        with (
            patch("hermes_codex_router.registry_recovery.os.open", side_effect=observe),
            patch("hermes_codex_router.registry_recovery.os.close", side_effect=close_fault),
            patch("hermes_codex_router.registry_recovery.os.fsync", side_effect=sync_fault),
        ):
            with self.assertRaisesRegex(RegistryError, "replaced.*uncertain"):
                self.run_recovery(token)
        self.assertEqual(load_registry(self.registry).projects[0].project_id, "keep")

    def test_lock_failure_closes_descriptor(self) -> None:
        captured: list[int] = []

        def fail(fd: int, operation: int) -> None:
            captured.append(fd)
            raise OSError("lock failed")

        with patch("hermes_codex_router.project_admin.fcntl.flock", side_effect=fail):
            with self.assertRaisesRegex(OSError, "lock failed"):
                with registry_lock(self.registry):
                    pass
        with self.assertRaises(OSError):
            os.fstat(captured[0])

    def test_cli_preserves_uncertain_outcome_when_directory_sync_fails(self) -> None:
        token = self.run_recovery()["snapshot"]
        args = [
            "registry-recover",
            str(self.registry),
            "--project-id",
            "absent",
            "--allowed-root",
            str(self.missing),
            "--apply",
            "--snapshot",
            token,
        ]
        sync = os.fsync
        calls = 0

        def fail_directory(fd: int) -> None:
            nonlocal calls
            calls += 1
            if calls == 2:
                raise OSError("private details")
            sync(fd)

        with patch("hermes_codex_router.registry_recovery.os.fsync", side_effect=fail_directory):
            with contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(main(args), 2)
        error = json.loads(output.getvalue())["error"]
        self.assertIn("replaced", error)
        self.assertIn("uncertain", error)
        self.assertNotIn("private details", error)

    def test_post_replace_close_and_unlock_failures_report_replacement(self) -> None:
        import fcntl

        for target in ("candidate", "source", "lock", "ancestor", "unlock"):
            with self.subTest(target=target):
                self.write()
                token = self.run_recovery()["snapshot"]
                descriptors: dict[int, str] = {}
                replaced = False
                real_open, real_close, real_replace, real_flock = (
                    os.open,
                    os.close,
                    os.replace,
                    fcntl.flock,
                )

                def observe(path: Any, flags: int, *args: Any, **kwargs: Any) -> int:
                    fd = real_open(path, flags, *args, **kwargs)
                    if path == self.registry.name:
                        descriptors[fd] = "source"
                    elif path == ".registry.json.lock":
                        descriptors[fd] = "lock"
                    elif isinstance(path, str) and path.startswith(".registry.json."):
                        descriptors[fd] = "candidate"
                    elif flags & os.O_DIRECTORY:
                        descriptors[fd] = "ancestor"
                    return fd

                def replace(*args: Any, **kwargs: Any) -> None:
                    nonlocal replaced
                    real_replace(*args, **kwargs)
                    replaced = True

                def close(fd: int) -> None:
                    kind = descriptors.pop(fd, None)
                    real_close(fd)
                    if replaced and kind == target:
                        raise OSError("private close detail")

                def flock(fd: int, operation: int) -> None:
                    real_flock(fd, operation)
                    if replaced and target == "unlock" and operation == fcntl.LOCK_UN:
                        raise OSError("private unlock detail")

                with (
                    patch("hermes_codex_router.registry_recovery.os.open", side_effect=observe),
                    patch("hermes_codex_router.registry_recovery.os.close", side_effect=close),
                    patch("hermes_codex_router.registry_recovery.os.replace", side_effect=replace),
                    patch("hermes_codex_router.project_admin.fcntl.flock", side_effect=flock),
                ):
                    with self.assertRaises(RegistryError) as caught:
                        self.run_recovery(token)
                self.assertIn("replaced", str(caught.exception))
                self.assertIn("check", str(caught.exception))
                self.assertNotIn("private", str(caught.exception))
                self.assertEqual(load_registry(self.registry).projects[0].project_id, "keep")

    def test_cooperative_replace_between_initial_check_and_lock(self) -> None:
        import hermes_codex_router.registry_recovery as recovery

        real_regular = recovery._regular
        ready = threading.Event()
        changed = threading.Event()
        errors: list[Exception] = []
        first = True

        def writer() -> None:
            try:
                with registry_lock(self.registry):
                    ready.set()
                    self.assertTrue(changed.wait(2))
                    replacement = self.base / "cooperative"
                    replacement.write_bytes(self.registry.read_bytes())
                    os.replace(replacement, self.registry)
            except Exception as exc:
                errors.append(exc)

        def after_initial(fd: int) -> os.stat_result:
            nonlocal first
            result = real_regular(fd)
            if first:
                first = False
                changed.set()
                thread.join(2)
            return result

        # The legacy pre-lock identity check also calls _regular: replacement
        # then occurs between its fstat and stat, exposing its false refusal.
        thread = threading.Thread(target=writer)
        thread.start()
        self.assertTrue(ready.wait(2))
        with patch.object(recovery, "_regular", side_effect=after_initial):
            self.assertTrue(self.run_recovery()["ok"])
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])

    def test_invalid_path_encodings_are_bounded_for_python_and_cli(self) -> None:
        for bad in ("/fictional/\0secret", "/fictional/\ud800secret"):
            with self.subTest(bad=repr(bad)):
                with self.assertRaises(RegistryError) as caught:
                    recover_registry(self.registry, project_id="absent", allowed_root=bad)
                self.assertNotIn("secret", str(caught.exception))
                args = [
                    "registry-recover",
                    str(self.registry),
                    "--project-id",
                    "absent",
                    "--allowed-root",
                    bad,
                ]
                with contextlib.redirect_stdout(io.StringIO()) as output:
                    self.assertEqual(main(args), 2)
                self.assertNotIn("secret", json.loads(output.getvalue())["error"])

    @unittest.skipUnless(hasattr(os, "O_PATH"), "requires Linux O_PATH")
    def test_execute_only_ancestor_is_supported(self) -> None:
        ancestor = self.base / "search-only"
        parent = ancestor / "parent"
        parent.mkdir(parents=True)
        registry = parent / "registry.json"
        registry.write_bytes(self.registry.read_bytes())
        # Equivalent to a 0711 ancestor owned by another user: this process
        # can search it but cannot open it for reading.
        ancestor.chmod(0o311)
        try:
            preview = recover_registry(
                registry, project_id="absent", allowed_root=str(self.missing)
            )
            result = recover_registry(
                registry,
                project_id="absent",
                allowed_root=str(self.missing),
                snapshot=preview["snapshot"],
            )
            self.assertTrue(result["applied"])
        finally:
            ancestor.chmod(0o700)

    @unittest.skipUnless(hasattr(os, "O_PATH"), "requires Linux O_PATH")
    def test_execute_only_missing_path_ancestor_is_supported(self) -> None:
        ancestor = self.base / "search-only"
        ancestor.mkdir()
        self.missing = ancestor / "missing"
        self.doc["allowed_roots"][1] = str(self.missing)
        self.doc["projects"][1]["root"] = str(self.missing / "project")
        self.write()
        ancestor.chmod(0o311)
        try:
            token = self.run_recovery()["snapshot"]
            self.assertTrue(self.run_recovery(token)["applied"])
        finally:
            ancestor.chmod(0o700)

    def test_directory_sync_error_is_preserved_through_all_cleanup_failures(self) -> None:
        import fcntl

        token = self.run_recovery()["snapshot"]
        original_close, original_sync, original_flock = os.close, os.fsync, fcntl.flock
        sync_calls = 0
        failed = False

        def sync(fd: int) -> None:
            nonlocal sync_calls, failed
            sync_calls += 1
            if sync_calls == 2:
                failed = True
                raise OSError("original sync fault")
            original_sync(fd)

        def close(fd: int) -> None:
            original_close(fd)
            if failed:
                raise ValueError("cleanup fault")

        def flock(fd: int, operation: int) -> None:
            original_flock(fd, operation)
            if failed and operation == fcntl.LOCK_UN:
                raise ValueError("unlock fault")

        with (
            patch("hermes_codex_router.registry_recovery.os.fsync", side_effect=sync),
            patch("hermes_codex_router.registry_recovery.os.close", side_effect=close),
            patch("hermes_codex_router.project_admin.fcntl.flock", side_effect=flock),
        ):
            with self.assertRaises(RegistryError) as caught:
                self.run_recovery(token)
        self.assertEqual(
            str(caught.exception),
            "registry replaced, but directory sync failed; outcome uncertain",
        )
        self.assertEqual(str(caught.exception.__cause__), "original sync fault")

    def test_registry_error_is_not_masked_as_invalid_value(self) -> None:
        with self.assertRaisesRegex(RegistryError, "invalid project_id"):
            recover_registry(self.registry, project_id="!", allowed_root=str(self.missing))

    def test_invalid_registry_path_and_surrogate_json_are_bounded(self) -> None:
        cases = (Path(str(self.registry) + "\0private"), Path(str(self.registry) + "\ud800private"))
        for path in cases:
            with self.subTest(path=repr(path)):
                with self.assertRaises(RegistryError) as caught:
                    recover_registry(path, project_id="absent", allowed_root=str(self.missing))
                self.assertNotIn("private", str(caught.exception))
                args = [
                    "registry-recover",
                    str(path),
                    "--project-id",
                    "absent",
                    "--allowed-root",
                    str(self.missing),
                ]
                with contextlib.redirect_stdout(io.StringIO()) as output:
                    self.assertEqual(main(args), 2)
                self.assertNotIn("private", json.loads(output.getvalue())["error"])
        self.doc["extra"] = {"value": "\ud800private"}
        self.write()
        with self.assertRaises(RegistryError) as caught:
            self.run_recovery()
        self.assertNotIn("private", str(caught.exception))

    def test_cli_reports_post_replace_cleanup_failure(self) -> None:
        token = self.run_recovery()["snapshot"]
        args = [
            "registry-recover",
            str(self.registry),
            "--project-id",
            "absent",
            "--allowed-root",
            str(self.missing),
            "--apply",
            "--snapshot",
            token,
        ]
        real_close, real_replace = os.close, os.replace
        replaced = False

        def replace(*args: Any, **kwargs: Any) -> None:
            nonlocal replaced
            real_replace(*args, **kwargs)
            replaced = True

        def close(fd: int) -> None:
            nonlocal replaced
            real_close(fd)
            if replaced:
                replaced = False
                raise ValueError("private cleanup fault")

        with (
            patch("hermes_codex_router.registry_recovery.os.replace", side_effect=replace),
            patch("hermes_codex_router.registry_recovery.os.close", side_effect=close),
            contextlib.redirect_stdout(io.StringIO()) as output,
        ):
            self.assertEqual(main(args), 2)
        error = json.loads(output.getvalue())["error"]
        self.assertIn("replaced", error)
        self.assertIn("check", error)
        self.assertNotIn("private", error)

    def test_new_lock_with_restrictive_umask_and_interrupted_setup_is_unusable(self) -> None:
        lock = self.base / ".registry.json.lock"
        previous = os.umask(0o777)
        try:
            with patch(
                "hermes_codex_router.project_admin.fcntl.flock", side_effect=OSError("fault")
            ):
                with self.assertRaises(RegistryError):
                    self.run_recovery()
        finally:
            os.umask(previous)
        self.assertEqual(lock.stat().st_mode & 0o777, 0)
