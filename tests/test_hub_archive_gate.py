"""The archive consumer gate around a manual deploy window (ADR 0127)."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import stat
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from scripts import hub_archive_gate as gate
from scripts import hub_deploy
from tests.test_hub_deploy import WindowFixture

SCRIPT = """#!{python}
import json, os, sys, time
d = {directory!r}
verb = sys.argv[1]
spec = json.load(open(d + "/" + verb + ".json"))
locked = any(
    os.readlink("/proc/self/fd/" + name).endswith("gate.lock")
    for name in os.listdir("/proc/self/fd")
    if os.path.islink("/proc/self/fd/" + name)
)
with open(d + "/calls.log", "a") as log:
    log.write(
        json.dumps({{"argv": sys.argv[1:], "hold": os.path.exists({hold!r}), "lock": locked}})
        + "\\n"
    )
if spec.get("sleep"):
    time.sleep(spec["sleep"])
sys.stdout.write(spec["stdout"])
sys.stdout.flush()
if spec.get("linger"):
    os.close(1)
    time.sleep(spec["linger"])
    open(d + "/lingered", "w").close()
sys.exit(spec["code"])
"""


class GateFixture(WindowFixture):
    def setUp(self):
        super().setUp()
        self.fake = self.base / "fake-consumer"
        self.fake.mkdir()
        self.script = self.fake / "consumer.py"
        hold = self.ops / hub_deploy.ARCHIVE_GATE_DIR / "hold.json"
        self.script.write_text(
            SCRIPT.format(python=sys.executable, directory=str(self.fake), hold=str(hold))
        )
        self.script.chmod(0o700)
        self.description = self.base / "consumer.json"
        self.write_description()
        result = self.execute()
        self.assertEqual(result["outcome"], "ACCEPTED", result)
        identity = gate.window_identity(self.install)
        self.observation = {k: v for k, v in identity.items() if k != "window"}
        self.window = identity["window"]

    def write_description(self, **changes: Any) -> Path:
        argv = lambda verb: [str(self.script), verb]  # noqa: E731
        document = {
            "schema_version": 1,
            "migration_support": argv("migration-support"),
            "adopt": argv("adopt"),
            "check": argv("check"),
            **changes,
        }
        self.description.unlink(missing_ok=True)
        self.description.write_text(json.dumps(document))
        self.description.chmod(0o600)
        return self.description

    def consumer(self):
        return gate.load_consumer(self.description)

    def respond(self, verb: str, code: int, body: Any, **extra: Any) -> None:
        stdout = body if isinstance(body, str) else json.dumps(body)
        (self.fake / f"{verb}.json").write_text(
            json.dumps({"code": code, "stdout": stdout, **extra})
        )

    def check_body(self, **changes: Any) -> dict[str, Any]:
        body: dict[str, Any] = {
            "format": 1,
            "inputs": "match",
            "nightly_pending": False,
            "reason": None,
            "state": "ready",
            "verified_release": {
                "git_sha": self.observation["git_sha"],
                "manifest": {
                    "path": self.observation["manifest_path"],
                    "sha256": self.observation["manifest_sha256"],
                },
            },
        }
        body.update(changes)
        return body

    def ready(self) -> None:
        self.respond("adopt", 0, {"format": 1, "state": "adopted"})
        self.respond("check", 0, self.check_body())

    def consumer_calls(self, verb: str | None = None) -> list[dict[str, Any]]:
        path = self.fake / "calls.log"
        rows = [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
        return [row for row in rows if verb is None or row["argv"][0] == verb]

    def hold(self) -> dict[str, Any] | None:
        path = self.ops / hub_deploy.ARCHIVE_GATE_DIR / "hold.json"
        return json.loads(path.read_text()) if path.exists() else None

    def held(self) -> dict[str, Any]:
        hold = self.hold()
        assert hold is not None, "expected a hold"
        return hold

    def adopt(self) -> dict[str, Any]:
        return gate.adopt(self.install, self.consumer(), self.observation)

    def verify(self) -> dict[str, Any]:
        return gate.verify(self.install, self.consumer(), self.observation)


class PreflightTests(GateFixture):
    def with_plan(self, before: int, after: int):
        document = {
            "state_schema": after,
            "state_schema_before": before,
            "installation": self.install,
        }
        return mock.patch.object(hub_deploy, "verify_saved_plan", return_value=document)

    def preflight(self) -> dict[str, Any]:
        return gate.preflight(self.install, self.consumer(), Path("/unused"))

    def test_same_schema_plan_does_not_ask_the_consumer(self):
        with self.with_plan(62, 62):
            self.assertEqual(self.preflight()["outcome"], "NOT_NEEDED")
        self.assertEqual(self.consumer_calls(), [])

    def test_supported_pair_is_admitted_with_exact_arguments(self):
        self.respond(
            "migration-support", 0, {"format": 1, "source": 62, "target": 63, "supported": True}
        )
        with self.with_plan(62, 63):
            self.assertEqual(self.preflight()["outcome"], "ADMITTED")
        self.assertEqual(self.consumer_calls()[0]["argv"], ["migration-support", "62", "63"])

    def test_unsupported_pair_is_refused(self):
        self.respond(
            "migration-support", 1, {"format": 1, "source": 62, "target": 63, "supported": False}
        )
        with self.with_plan(62, 63):
            result = self.preflight()
        self.assertEqual((result["outcome"], result["reason_code"]), ("REFUSED", "not_supported"))

    def test_only_a_strict_answer_with_a_matching_code_admits(self):
        good = {"format": 1, "source": 62, "target": 63, "supported": True}
        cases = {
            "code 0 with unsupported body": (0, {**good, "supported": False}),
            "code 1 with supported body": (1, good),
            "code 2": (2, good),
            "truthy string": (0, {**good, "supported": "true"}),
            "number for bool": (0, {**good, "supported": 1}),
            "bool format": (0, {**good, "format": True}),
            "float source": (0, {**good, "source": 62.0}),
            "bool source": (0, {**good, "source": True}),
            "wrong target": (0, {**good, "target": 64}),
            "missing target": (0, {k: v for k, v in good.items() if k != "target"}),
            "format 2": (0, {**good, "format": 2}),
            "array": (0, [good]),
            "trailing data": (0, json.dumps(good) + "{}"),
            "duplicate key": (
                0,
                '{"format":1,"format":1,"source":62,"target":63,"supported":true}',
            ),
            "NaN": (0, '{"format":1,"source":62,"target":63,"supported":true,"x":NaN}'),
            "empty": (0, ""),
            "garbage": (0, "ready"),
            "deep nesting": (0, "[" * 30000),
        }
        for name, (code, body) in cases.items():
            with self.subTest(name), self.with_plan(62, 63):
                self.respond("migration-support", code, body)
                self.assertNotEqual(self.preflight()["outcome"], "ADMITTED")

    def test_timeout_and_oversized_output_do_not_admit(self):
        good = {"format": 1, "source": 62, "target": 63, "supported": True}
        with self.with_plan(62, 63), mock.patch.dict(gate.TIMEOUTS, {"migration_support": 0.5}):
            self.respond("migration-support", 0, good, sleep=3)
            self.assertEqual(self.preflight()["outcome"], "UNCONFIRMED")
        with self.with_plan(62, 63):
            self.respond("migration-support", 0, " " * (gate.OUTPUT_LIMIT + 10) + json.dumps(good))
            self.assertEqual(self.preflight()["outcome"], "UNCONFIRMED")


class AdoptTests(GateFixture):
    def test_confirmed_adoption_runs_adopt_once_under_a_hold_and_clears_it(self):
        self.ready()
        result = self.adopt()
        self.assertEqual((result["outcome"], result["window"]), ("CONFIRMED", self.window))
        adopts = self.consumer_calls("adopt")
        self.assertEqual(len(adopts), 1)
        self.assertTrue(adopts[0]["hold"], "the hold must be durable before the consumer runs")
        obs = self.observation
        self.assertEqual(
            adopts[0]["argv"],
            [
                "adopt",
                "--observed-release",
                obs["git_sha"],
                obs["manifest_path"],
                obs["manifest_sha256"],
            ],
        )
        self.assertEqual(len(self.consumer_calls("check")), 1)
        self.assertIsNone(self.hold())
        receipt = Path(result["receipt"])
        self.assertEqual(stat.S_IMODE(receipt.stat().st_mode), 0o600)
        self.assertEqual(json.loads(receipt.read_text())["reason_code"], "ready_and_matching")

    def test_current_state_is_also_accepted(self):
        self.ready()
        self.respond("adopt", 0, {"format": 1, "state": "current"})
        self.assertEqual(self.adopt()["outcome"], "CONFIRMED")

    def test_consumer_refusal_holds_and_keeps_the_reason_private(self):
        self.respond("adopt", 1, {"format": 1, "state": "refused", "reason": "secret private name"})
        result = self.adopt()
        self.assertEqual(
            (result["outcome"], result["reason_code"]), ("REFUSED", "consumer_refused")
        )
        self.assertNotIn("secret", json.dumps(result))
        self.assertIn("secret", Path(result["receipt"]).read_text())
        self.assertEqual(self.held()["state"], "refused")
        self.assertEqual(self.consumer_calls("check"), [])

    def test_unknown_outcomes_hold_and_are_never_retried(self):
        cases = {
            "exit 2": (2, {"format": 1, "state": "adopted"}, {}),
            "exit 0 with refused body": (0, {"format": 1, "state": "refused"}, {}),
            "exit 1 with adopted body": (1, {"format": 1, "state": "adopted"}, {}),
            "lost body": (0, "", {}),
            "corrupt body": (0, "{", {}),
            "unknown state": (0, {"format": 1, "state": "maybe"}, {}),
            "bool format": (0, {"format": True, "state": "adopted"}, {}),
            "timeout": (0, {"format": 1, "state": "adopted"}, {"sleep": 3}),
        }
        for name, (code, body, extra) in cases.items():
            with self.subTest(name):
                self.hold_clear()
                (self.fake / "calls.log").unlink(missing_ok=True)
                self.respond("adopt", code, body, **extra)
                self.respond("check", 0, self.check_body())
                with mock.patch.dict(gate.TIMEOUTS, {"adopt": 0.5}):
                    result = self.adopt()
                self.assertEqual(result["outcome"], "UNCONFIRMED", name)
                self.assertEqual(self.held()["state"], "unconfirmed")
                self.assertEqual(self.consumer_calls("check"), [])
                with self.assertRaises(hub_deploy.Refused):
                    self.adopt()
                self.assertEqual(len(self.consumer_calls("adopt")), 1)

    def hold_clear(self):
        directory = self.ops / hub_deploy.ARCHIVE_GATE_DIR
        (directory / "hold.json").unlink(missing_ok=True)
        for record in directory.glob("dispatch-*.json"):
            record.unlink()

    def test_verify_resolves_an_unconfirmed_adopt_whose_reply_was_lost(self):
        self.respond("adopt", 2, "")
        self.respond("check", 0, self.check_body())
        self.assertEqual(self.adopt()["outcome"], "UNCONFIRMED")
        self.assertEqual(self.verify()["outcome"], "CONFIRMED")
        self.assertIsNone(self.hold())
        self.assertEqual(len(self.consumer_calls("adopt")), 1)

    def test_a_check_that_does_not_match_the_observation_keeps_the_hold(self):
        good = self.check_body()
        release = good["verified_release"]
        cases = {
            "state refused": {"state": "refused"},
            "inputs differ": {"inputs": "mismatch"},
            "nightly pending": {"nightly_pending": True},
            "nightly pending as string": {"nightly_pending": "false"},
            "bool format": {"format": True},
            "other revision": {"verified_release": {**release, "git_sha": "e" * 40}},
            "other manifest path": {
                "verified_release": {**release, "manifest": {**release["manifest"], "path": "/x"}}
            },
            "other manifest digest": {
                "verified_release": {
                    **release,
                    "manifest": {**release["manifest"], "sha256": "0" * 64},
                }
            },
            "no release": {"verified_release": None},
        }
        for name, changes in cases.items():
            with self.subTest(name):
                self.hold_clear()
                self.respond("adopt", 0, {"format": 1, "state": "adopted"})
                self.respond("check", 0, self.check_body(**changes))
                result = self.adopt()
                self.assertEqual(result["reason_code"], "check_not_confirming")
                self.assertEqual(self.held()["state"], "check_failed")
        self.hold_clear()
        self.respond("check", 1, good)  # a ready body with a failing exit code
        self.respond("adopt", 0, {"format": 1, "state": "adopted"})
        self.assertEqual(self.adopt()["outcome"], "UNCONFIRMED")

    def test_an_observation_that_hub_did_not_record_is_refused_without_effects(self):
        self.ready()
        for key, value in (
            ("git_sha", "e" * 40),
            ("manifest_path", str(self.base / "elsewhere.json")),
            ("manifest_sha256", "0" * 64),
        ):
            with self.subTest(key), self.assertRaises(hub_deploy.Refused):
                gate.adopt(self.install, self.consumer(), {**self.observation, key: value})
        self.assertEqual(self.consumer_calls(), [])
        self.assertIsNone(self.hold())

    def test_a_busy_deploy_lock_refuses_before_the_consumer_runs(self):
        self.ready()
        fd = os.open(self.ops / "deploy.lock", os.O_CREAT | os.O_RDWR, 0o600)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX)
        with self.assertRaisesRegex(hub_deploy.Refused, "deploy lock"):
            self.adopt()
        self.assertEqual(self.consumer_calls(), [])
        self.assertIsNone(self.hold())

    def test_a_concurrent_gate_call_is_refused(self):
        self.ready()
        with gate._gate_lock(self.install), self.assertRaisesRegex(hub_deploy.Refused, "another"):
            self.adopt()
        self.assertEqual(self.consumer_calls(), [])

    def test_an_unstartable_command_leaves_no_hold(self):
        self.ready()
        consumer = self.consumer()
        self.script.unlink()
        with self.assertRaisesRegex(hub_deploy.Refused, "could not be started"):
            gate.adopt(self.install, consumer, self.observation)
        self.assertIsNone(self.hold())
        self.assertEqual(list((self.ops / hub_deploy.ARCHIVE_GATE_DIR).glob("dispatch-*")), [])

    def test_an_identity_change_during_the_check_keeps_the_hold_and_never_clears_it(self):
        self.ready()
        real = gate.window_identity
        calls = []

        def changing(installation):
            calls.append(1)
            identity = real(installation)
            return identity if len(calls) == 1 else {**identity, "manifest_sha256": "0" * 64}

        with mock.patch.object(gate, "window_identity", changing):
            result = self.adopt()
        self.assertEqual(
            (result["outcome"], result["reason_code"]), ("UNCONFIRMED", "identity_changed")
        )
        self.assertEqual(self.held()["state"], "stale_identity")

    def test_a_busy_deploy_lock_at_confirmation_keeps_the_hold(self):
        self.ready()
        real = gate._deploy_lock
        entered = []

        def busy_second(installation):
            entered.append(1)
            if len(entered) == 2:
                raise hub_deploy.Refused("deploy lock is busy")
            return real(installation)

        with mock.patch.object(gate, "_deploy_lock", busy_second):
            result = self.adopt()
        self.assertEqual(result["reason_code"], "deploy_lock_busy")
        self.assertEqual(self.held()["state"], "attempted")
        self.assertEqual(self.verify()["outcome"], "CONFIRMED")
        self.assertIsNone(self.hold())

    def test_a_confirmed_adoption_is_not_replayed_by_repeating_the_command(self):
        self.ready()
        self.assertEqual(self.adopt()["outcome"], "CONFIRMED")
        self.assertIsNone(self.hold())
        with self.assertRaisesRegex(hub_deploy.Refused, "already handed over"):
            self.adopt()
        self.assertEqual(len(self.consumer_calls("adopt")), 1)
        self.assertIsNone(self.hold(), "a refused repeat must not pause later deploys")
        hub_deploy._unfinished(self.install)

    def test_an_error_after_the_command_started_keeps_the_hold_and_the_guard(self):
        self.ready()
        with mock.patch.object(gate.select, "select", side_effect=OSError("pipe")):
            result = self.adopt()
        self.assertEqual(
            (result["outcome"], result["reason_code"]), ("UNCONFIRMED", "adopt_outcome_unknown")
        )
        self.assertEqual(self.held()["state"], "unconfirmed")
        self.assertEqual(len(list((self.ops / hub_deploy.ARCHIVE_GATE_DIR).glob("dispatch-*"))), 1)
        with self.assertRaises(hub_deploy.Refused):
            self.adopt()

    def test_the_hold_is_bound_to_the_consumer_that_was_handed_the_release(self):
        self.respond("adopt", 2, "")
        self.adopt()
        other = self.fake / "other.py"
        other.write_text(self.script.read_text())
        other.chmod(0o700)
        document = json.loads(self.description.read_text())
        document["check"] = [str(other), "check"]
        self.description.write_text(json.dumps(document))
        self.respond("check", 0, self.check_body())
        with self.assertRaisesRegex(hub_deploy.Refused, "another consumer"):
            self.verify()
        self.assertEqual(self.held()["state"], "unconfirmed")

    def test_a_missing_check_command_after_adoption_is_unknown_not_a_refusal(self):
        check = self.fake / "check.py"
        check.write_text(self.script.read_text())
        check.chmod(0o700)
        document = json.loads(self.description.read_text())
        document["check"] = [str(check), "check"]
        self.description.write_text(json.dumps(document))
        consumer = self.consumer()
        check.unlink()
        self.respond("adopt", 0, {"format": 1, "state": "adopted"})
        result = gate.adopt(self.install, consumer, self.observation)
        self.assertEqual(
            (result["outcome"], result["reason_code"]), ("UNCONFIRMED", "check_not_confirming")
        )
        self.assertTrue(Path(result["receipt"]).exists())
        self.assertEqual(self.held()["state"], "check_failed")

    def test_a_reply_followed_by_slow_cleanup_is_not_killed(self):
        self.ready()
        self.respond("adopt", 0, {"format": 1, "state": "adopted"}, linger=1)
        self.assertEqual(self.adopt()["outcome"], "CONFIRMED")
        self.assertTrue((self.fake / "lingered").exists())

    def test_the_gate_lock_follows_the_adopter_and_not_the_check(self):
        self.ready()
        self.adopt()
        self.assertTrue(self.consumer_calls("adopt")[0]["lock"])
        self.assertFalse(self.consumer_calls("check")[0]["lock"])

    def test_a_hold_replaced_during_the_check_is_not_cleared_by_a_stale_verifier(self):
        self.ready()
        real = gate.run_consumer

        def replacing(argv, timeout, keep_fds=()):
            result = real(argv, timeout, keep_fds)
            if argv[1] == "check":
                gate._write_hold(self.install, {**self.held(), "generation": 1})
            return result

        with mock.patch.object(gate, "run_consumer", replacing):
            result = self.adopt()
        self.assertEqual(result["reason_code"], "hold_changed")
        self.assertEqual(self.held()["generation"], 1)

    def test_an_amendment_manifest_is_the_identity_and_the_window_manifest_is_refused(self):
        window_manifest = self.ops / self.window / "release-manifest.json"
        candidate = self.base / "private" / "candidate.json"
        candidate.parent.mkdir(mode=0o700)
        config = json.loads(self.hub.read_bytes())
        config["topic_panel"] = {"enabled": True}
        candidate.write_text(json.dumps(config))
        candidate.chmod(0o600)
        result = hub_deploy.reconfigure(
            self.install,
            self.manager,
            self.window_runner,
            self.sleeps.append,
            candidate=candidate,
            load=lambda: 0,
        )
        self.assertEqual(result["outcome"], "ACCEPTED", result)
        amended = self.ops / self.window / "amendment-001" / "release-manifest.json"
        identity = gate.window_identity(self.install)
        self.assertEqual(identity["manifest_path"], str(amended))
        self.assertEqual(
            identity["manifest_sha256"], hashlib.sha256(amended.read_bytes()).hexdigest()
        )
        self.assertEqual(identity["git_sha"], self.new_sha)
        self.assertNotEqual(self.observation["manifest_path"], str(amended))
        self.assertTrue(window_manifest.exists())
        self.ready()
        with self.assertRaisesRegex(hub_deploy.Refused, "differs"):
            self.adopt()  # the observation of the window manifest
        self.assertEqual(self.consumer_calls(), [])

    def test_nothing_is_confirmed_after_the_window_is_rolled_back(self):
        hub_deploy.rollback_window(
            self.install, self.window, self.manager, self.window_runner, self.sleeps.append
        )
        self.respond("check", 0, self.check_body())
        with self.assertRaisesRegex(hub_deploy.Refused, "not accepted"):
            self.verify()
        with self.assertRaises(hub_deploy.Refused):
            self.adopt()


class HoldTests(GateFixture):
    def test_a_hold_pauses_deploy_and_reconfigure_but_not_rollback(self):
        self.respond("adopt", 2, "")
        self.adopt()
        with self.assertRaisesRegex(hub_deploy.Refused, "archive consumer hold"):
            hub_deploy._unfinished(self.install)
        with self.assertRaisesRegex(hub_deploy.Refused, "archive consumer hold"):
            self.execute()
        result = hub_deploy.rollback_window(
            self.install, self.window, self.manager, self.window_runner, self.sleeps.append
        )
        self.assertEqual(result["outcome"], "ROLLED_BACK", result)

    def test_a_hold_pauses_reconfigure_itself(self):
        self.respond("adopt", 2, "")
        self.adopt()
        with self.assertRaisesRegex(hub_deploy.Refused, "archive consumer hold"):
            hub_deploy.reconfigure(
                self.install,
                self.manager,
                self.window_runner,
                self.sleeps.append,
                candidate=None,
                load=lambda: 0,
            )

    def test_only_an_ordinary_hold_suggests_archive_verification(self):
        self.respond("adopt", 2, "")
        self.adopt()
        with self.assertRaisesRegex(hub_deploy.Refused, "hub_archive_gate.py verify"):
            hub_deploy._unfinished(self.install)
        path = self.ops / hub_deploy.ARCHIVE_GATE_DIR / "hold.json"
        for raw in (
            b"{",
            b'{"state":"personal","state":"attempted"}',
            b'{"state":"unknown","observation":{}}',
            b'{"state":"refused","consumer":"x","observation":{}}',
            b'{"state":[]}',
            b'{"state":"personal"}' + b" " * 65536,
        ):
            with self.subTest(raw=raw):
                path.write_bytes(raw)
                with self.assertRaisesRegex(hub_deploy.Refused, "archive consumer hold") as error:
                    hub_deploy._unfinished(self.install)
                self.assertEqual(
                    str(error.exception),
                    "archive consumer hold; inspect the archive hold with its owner",
                )
                self.assertEqual(path.read_bytes(), raw)
        path.write_bytes(b'{"state":"worker_window"}')
        with self.assertRaisesRegex(hub_deploy.Refused, "worker window supervisor"):
            hub_deploy._unfinished(self.install)

    def test_unsafe_hold_files_remain_blocked_without_specific_advice(self):
        directory = self.ops / hub_deploy.ARCHIVE_GATE_DIR
        directory.mkdir(mode=0o700)
        path = directory / "hold.json"
        target = directory / "other"
        target.write_bytes(b'{"state":"personal"}')
        target.chmod(0o600)
        for kind in ("link", "hardlink", "mode", "fifo"):
            with self.subTest(kind=kind):
                if kind == "link":
                    path.symlink_to(target)
                elif kind == "hardlink":
                    os.link(target, path)
                elif kind == "mode":
                    path.write_bytes(target.read_bytes())
                    path.chmod(0o640)
                else:
                    os.mkfifo(path, 0o600)
                before = path.lstat()
                with self.assertRaisesRegex(hub_deploy.Refused, "inspect the archive hold"):
                    hub_deploy._unfinished(self.install)
                self.assertEqual(path.lstat(), before)
                path.unlink()

    def test_a_dangling_hold_link_is_still_a_hold(self):
        directory = self.ops / hub_deploy.ARCHIVE_GATE_DIR
        directory.mkdir(mode=0o700)
        (directory / "hold.json").symlink_to(self.base / "gone")
        with self.assertRaisesRegex(hub_deploy.Refused, "archive consumer hold"):
            hub_deploy._unfinished(self.install)
        with self.assertRaises(hub_deploy.Refused):
            self.adopt()
        gate.supersede(self.install, "restore damaged the link")
        hub_deploy._unfinished(self.install)

    def test_preflight_answers_only_for_its_own_installation(self):
        plan = {"state_schema": 62, "installation": {**self.install, "state_db": "/elsewhere"}}
        with (
            mock.patch.object(hub_deploy, "verify_saved_plan", return_value=plan),
            self.assertRaisesRegex(hub_deploy.Refused, "another installation"),
        ):
            gate.preflight(self.install, self.consumer(), Path("/unused"))

    def test_verify_without_a_hold_reports_but_never_creates_one(self):
        self.respond("check", 0, self.check_body(inputs="mismatch"))
        self.assertEqual(self.verify()["outcome"], "UNCONFIRMED")
        self.assertIsNone(self.hold())
        self.respond("check", 0, self.check_body())
        self.assertEqual(self.verify()["outcome"], "CONFIRMED")

    def test_verify_refuses_a_hold_that_belongs_to_another_observation(self):
        self.respond("adopt", 2, "")
        self.adopt()
        other = {**self.observation, "manifest_sha256": "0" * 64}
        with self.assertRaisesRegex(hub_deploy.Refused, "another observation"):
            gate.verify(self.install, self.consumer(), other)
        self.assertEqual(self.held()["state"], "unconfirmed")

    def test_a_corrupt_hold_still_pauses_and_only_supersede_clears_it(self):
        directory = self.ops / hub_deploy.ARCHIVE_GATE_DIR
        directory.mkdir(mode=0o700)
        (directory / "hold.json").write_text("{")
        (directory / "hold.json").chmod(0o600)
        with self.assertRaisesRegex(hub_deploy.Refused, "archive consumer hold"):
            hub_deploy._unfinished(self.install)
        with self.assertRaises(hub_deploy.Refused):
            self.verify()
        gate.supersede(self.install, "corrupt after a disk fault")
        hub_deploy._unfinished(self.install)

    def test_supersede_is_audited_and_needs_a_hold(self):
        with self.assertRaisesRegex(hub_deploy.Refused, "no hold"):
            gate.supersede(self.install, "none")
        self.respond("adopt", 2, "")
        self.adopt()
        result = gate.supersede(self.install, "consumer repaired by its owner")
        self.assertIsNone(self.hold())
        document = json.loads(Path(result["receipt"]).read_text())
        self.assertEqual(document["note"], "consumer repaired by its owner")
        self.assertEqual(document["superseded_hold"]["state"], "unconfirmed")
        with self.assertRaises(hub_deploy.Refused):
            gate.supersede(self.install, "")


class ConsumerDescriptionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.dir = Path(self.temp.name)
        self.tool = self.dir / "tool"
        self.tool.write_text("#!/bin/sh\n")
        self.tool.chmod(0o700)

    def document(self, **changes: Any) -> dict[str, Any]:
        argv = [str(self.tool)]
        return {
            "schema_version": 1,
            "migration_support": argv,
            "adopt": argv,
            "check": argv,
            **changes,
        }

    def write(self, document: Any, mode: int = 0o600) -> Path:
        path = self.dir / "consumer.json"
        path.unlink(missing_ok=True)
        path.write_text(document if isinstance(document, str) else json.dumps(document))
        path.chmod(mode)
        return path

    def test_a_valid_description_loads(self):
        self.assertEqual(gate.load_consumer(self.write(self.document()))["check"], [str(self.tool)])

    def test_unsafe_or_malformed_descriptions_are_refused(self):
        bad = {
            "unknown key": self.document(extra=1),
            "missing verb": {k: v for k, v in self.document().items() if k != "adopt"},
            "relative executable": self.document(adopt=["tool"]),
            "missing executable": self.document(adopt=[str(self.dir / "absent")]),
            "empty argv": self.document(check=[]),
            "string argv": self.document(check=str(self.tool)),
            "non-string item": self.document(check=[str(self.tool), 1]),
            "schema 2": self.document(schema_version=2),
            "bool schema": self.document(schema_version=True),
            "duplicate keys": '{"schema_version":1,"schema_version":1}',
            "array": "[]",
        }
        for name, document in bad.items():
            with self.subTest(name), self.assertRaises(hub_deploy.Refused):
                gate.load_consumer(self.write(document))

    def test_a_fifo_is_refused_without_blocking(self):
        fifo = self.dir / "fifo.json"
        os.mkfifo(fifo, 0o600)
        with self.assertRaises(hub_deploy.Refused):
            gate.load_consumer(fifo)

    def test_a_group_writable_directory_is_refused(self):
        path = self.write(self.document())
        self.dir.chmod(0o770)
        self.addCleanup(self.dir.chmod, 0o700)
        with self.assertRaises(hub_deploy.Refused):
            gate.load_consumer(path)

    def test_mode_and_symlink_are_checked_on_the_opened_file(self):
        with self.assertRaises(hub_deploy.Refused):
            gate.load_consumer(self.write(self.document(), mode=0o644))
        real = self.write(self.document())
        link = self.dir / "link.json"
        link.symlink_to(real)
        with self.assertRaises(hub_deploy.Refused):
            gate.load_consumer(link)
        with self.assertRaises(hub_deploy.Refused):
            gate.load_consumer(Path("consumer.json"))


class RunnerTests(unittest.TestCase):
    def test_a_descendant_holding_the_pipe_cannot_outlive_the_call(self):
        with tempfile.TemporaryDirectory() as tmp:
            pid_file = Path(tmp) / "pid"
            script = Path(tmp) / "leaky"
            script.write_text(
                f"#!{sys.executable}\nimport subprocess\n"
                f"p = subprocess.Popen(['/bin/sleep','30'])\n"
                f"open({str(pid_file)!r}, 'w').write(str(p.pid))\nprint('{{}}')\n"
            )
            script.chmod(0o700)
            started = time.monotonic()
            result = gate.run_consumer([str(script)], 3.0)
            elapsed = time.monotonic() - started
            pid = int(pid_file.read_text())
        self.assertLess(elapsed, 10)
        self.assertEqual(result.status, "timeout")  # no EOF: never trusted
        alive = True
        for _ in range(50):
            try:
                alive = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
            except (FileNotFoundError, ProcessLookupError):
                alive = False
            if not alive:
                break
            time.sleep(0.1)
        self.assertFalse(alive, "the descendant must be killed with the process group")

    def test_a_wait_failure_after_the_command_ran_is_unknown_not_a_crash(self):
        self.assertEqual(
            gate.run_consumer([sys.executable, "-c", "print(1)"], 5.0).status, "exited"
        )
        with mock.patch.object(gate.subprocess.Popen, "wait", side_effect=PermissionError):
            result = gate.run_consumer([sys.executable, "-c", "print(1)"], 5.0)
        self.assertNotEqual(result.status, "exited")

    def test_the_process_group_is_signalled_before_the_leader_is_reaped(self):
        order = []
        real_kill, real_wait = gate.os.killpg, gate.subprocess.Popen.wait

        def kill(pid, sig):
            order.append("kill")
            return real_kill(pid, sig)

        def wait(proc, *args, **kwargs):
            order.append("reap")
            return real_wait(proc, *args, **kwargs)

        with (
            mock.patch.object(gate.os, "killpg", kill),
            mock.patch.object(gate.subprocess.Popen, "wait", wait),
        ):
            gate.run_consumer([sys.executable, "-c", "print(1)"], 5.0)
        self.assertEqual(order[:2], ["kill", "reap"])

    def test_a_missing_executable_is_reported_as_not_started(self):
        self.assertEqual(gate.run_consumer(["/nonexistent/tool"], 1.0).status, "not_started")

    def test_the_environment_is_minimal(self):
        with mock.patch.dict(os.environ, {"SECRET_TOKEN": "x", "HOME": "/home/example"}):
            env = gate._environment()
        self.assertNotIn("SECRET_TOKEN", env)
        self.assertEqual(env["PATH"], "/usr/bin:/bin")


if __name__ == "__main__":
    unittest.main()
