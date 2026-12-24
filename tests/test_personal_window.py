"""Attended personal switch on an accepted 65→66 baseline, with a simulated archive."""

import json
import sqlite3
import time
from pathlib import Path
from unittest.mock import patch

from scripts import hub_archive_gate as gate
from scripts import hub_attended_prepare as attended
from scripts import hub_deploy as d
from scripts import hub_personal_plan as switch
from scripts import hub_personal_window as transaction
from scripts import hub_worker_window as workers
from tests.test_hub_deploy import WindowFixture
from tests.test_worker_window import check_result


class Cut(BaseException):
    pass


class Supervisor:
    """An independent holder of admission, service observations and archive exclusion."""

    def __init__(self, case):
        self.case = case
        self.manager = case.manager
        self.events = []
        self.bad = ""
        self.outcome = "applied"
        self.current = None
        self.pin = "a" * 64

    def check(self, stage, evidence):
        self.events.append(stage)
        return self.bad != stage

    def services(self, action, units):
        self.events.append(action)
        assert switch.GATEWAY not in units
        assert self.current
        for unit in units:
            self.manager.states[unit] = "active" if action == "start" else "inactive"
        return True

    def plan(self, request):
        return dict(
            generation=7,
            before=self.pin,
            tools="d" * 64,
            until_ns=time.clock_gettime_ns(time.CLOCK_BOOTTIME) + 600_000_000_000,
        )

    def acquire(self, request):
        assert self.current is None
        self.current = request
        return dict(request=request, before=self.pin, exclusive=True, generation=8)

    def finalize(self, request):
        with d._lock(self.case.install):
            assert self.current == request["reservation"]["request"]
            self.events.append("finalize")
            return dict(
                request=request,
                writer="e" * 64,
                after="b" * 64 if self.pin == "a" * 64 else "c" * 64,
            )

    def closed(self, opening):
        return dict(
            opening_sha256=workers.digest(d.canonical_document(opening)),
            closed=self.bad != "closed",
            pin=self.pin,
        )

    def prove(self, hold):
        assert self.current is not None
        assert self.current == hold["reservation"]["request"]
        if self.outcome == "applied":
            self.pin = hold["handoff"]["after"]
        return dict(
            operation=self.current["operation"],
            hold_sha256=workers.digest(d.canonical_document(hold)),
            outcome=self.outcome,
            pin=self.pin,
            exclusive=True,
            sealed=True,
        )


class PersonalWindows(WindowFixture):
    def window_runner(self, argv, **kwargs):
        result = super().window_runner(argv, **kwargs)
        if "backup" in argv:
            Path(argv[-1]).chmod(0o600)
        return result

    def write_layout(self, pinned=False):
        super().write_layout(pinned)
        self.hub.chmod(0o600)
        (self.configs / f"claude-{self.old_sha[:7]}.json").chmod(0o600)

    def setUp(self):
        super().setUp()
        self.assertEqual(self.execute()["outcome"], "ACCEPTED")
        self.window, _, plan = d._accepted_window(self.install)
        self.source = self.window.name
        self.install["restart_order"][-1:-1] = [
            switch.poller(a) for a in ("antigravity", "codex", "opencode")
        ] + [switch.GATEWAY]
        self.write_input()
        plan.update(
            installation=self.install,
            restart_order=self.install["restart_order"],
            state_schema=66,
            state_schema_before=65,
            rollback_runtime=plan["old_runtime"],
            rollback_wheel=plan["old_wheel"],
            rollback_wheel_sha256=plan["old_wheel_sha256"],
        )
        for unit in self.install["restart_order"]:
            self.manager.states[unit] = "active"
            plan["unit_runtime_modes"][unit] = "process"
        for kind in workers.CONFIGS:
            (row,) = [r for r in plan["files"] if r["kind"] == kind]
            target = Path(row["path"])
            raw = workers.encode(json.loads(target.read_bytes()) | dict.fromkeys(workers.COUNTS, 8))
            d._atomic_file(target, raw, 0o600)
            row["after_mode"] = 0o600
            (self.plan / row["after"]["copy"]).write_bytes(raw)
            row["after"]["sha256"] = workers.digest(raw)
        cli = d._runtime_cli(plan["new_runtime"])
        self.commands = {
            unit: [cli, "worker", unit]
            for unit in self.install["restart_order"]
            if unit != switch.GATEWAY
        }
        self.commands["controller.service"] = [cli, "controller", str(self.hub)]
        for agent in ("antigravity", "opencode", "codex"):
            self.commands[switch.poller(agent)] = [cli, "serve", str(self.hub), "--agent", agent]
        drop = switch.listener_path(self.install, "codex")
        drop.parent.mkdir()
        raw = (
            "[Service]\nExecStart=\nExecStart="
            + " ".join(self.commands[switch.poller("codex")])
            + "\n"
        ).encode()
        d._atomic_file(drop, raw, 0o644)
        d._write_private(self.plan / "098-after", raw)
        plan["files"].append(
            dict(
                kind="dropin",
                path=str(drop),
                mode=0o644,
                after_mode=0o644,
                before=None,
                after=dict(copy="098-after", sha256=workers.digest(raw)),
                changed=True,
            )
        )
        # An accepted migration also contains an inactive Claude rescue file.
        rescue = self.configs / "rescue.json"
        plan["rollback_config"] = str(rescue)
        d._write_private(self.plan / "rollback-099", b"{}")
        plan["files"].append(
            dict(
                kind="claude_config",
                path=str(rescue),
                before=None,
                after=None,
                rollback=dict(copy="rollback-099", sha256=workers.digest(b"{}")),
                after_mode=0o600,
                mode=0o600,
            )
        )
        bound = d.bind_plan(plan)
        (self.plan / "plan.json").write_bytes(d.canonical_document(bound))
        meta = self.window / "metadata.json"
        meta.write_bytes(
            d.canonical_document(json.loads(meta.read_bytes()) | dict(plan_sha256=bound["sha256"]))
        )
        self.chats = []
        for n, agent in enumerate(sorted(switch.AGENTS)):
            root = self.base / agent
            root.mkdir(mode=0o700)
            (root / ".git").mkdir()
            self.chats.append(
                dict(
                    root=str(root),
                    device=root.stat().st_dev,
                    inode=root.stat().st_ino,
                    agent_id=agent,
                    owner_user_id=42,
                    bot_user_id=120000 + n,
                )
            )
        for name in ("state.db", "state-opencode-dm.db", "state-antigravity-dm.db"):
            with sqlite3.connect(self.base / name) as db:
                db.execute("pragma user_version=66")
        self.descriptor = self.input.read_bytes()
        self.consumer = {k: ["/example", k] for k in ("check", "adopt", "migration_support")}
        self.host = Supervisor(self)
        self.qualified = (self.new_sha, self.old_sha)
        self.pair = self.prepare()
        self.identity = gate.window_identity(self.install)
        self.check = patch.object(
            gate, "run_consumer", side_effect=lambda *_: check_result(self.identity)
        ).start()
        self.addCleanup(patch.stopall)
        for name in ("_check_runtime", "_guard_rollback", "_verify", "_check_window_dependencies"):
            patch.object(d, name).start()
        patch.object(d, "_preflight", return_value={}).start()

    def prepare(self):
        return switch.prepare(self.input, self.chats, self.commands, self.qualified)

    def change(self, enabled=True, fault=None):
        return transaction.change(
            self.input,
            self.pair,
            enabled,
            self.source,
            self.host,
            self.consumer,
            self.window_runner,
            self.sleeps.append,
            fault=fault,
        )

    def settle(self, fault=None):
        result = transaction.settle(
            self.input,
            self.pair,
            self.host,
            self.consumer,
            self.window_runner,
            self.sleeps.append,
            fault=fault,
        )

        self.assertIsNotNone(gate._read_hold(self.install))
        self.assertEqual(self.finish(), result)
        return result

    def finish(self):
        return transaction.finish(self.input, self.pair, self.host, self.consumer)

    def test_enable_and_disable_keep_state_and_distinct_windows(self):
        for enabled in (True, False):
            old = self.source
            handoff = self.change(enabled)
            self.identity = handoff["request"]["target"]
            self.source = self.identity["window"]
            self.assertNotEqual(self.source, old)
            self.assertEqual(handoff["request"]["reservation"]["request"]["source"]["window"], old)
            self.assertEqual(len(handoff["request"]["backups"]), 3)
            self.assertTrue(switch.listener_path(self.install, "claude").exists() == enabled)
            for f in (self.hub, Path(self.pair[0].read()["candidate_config"])):
                self.assertEqual(
                    json.loads(f.read_bytes()).get("personal_chats", []),
                    self.chats if enabled else [],
                )
            with self.assertRaises(d.Refused):
                self.change(enabled)
            self.assertEqual(self.settle(), "applied")
            self.host.current = None
            inst = d.load_installation(self.input)
            self.assertEqual(attended.install_identity(inst, self.input), self.identity)
            with self.assertRaises(d.Refused):
                d.rollback_window(
                    inst, self.source, self.manager, self.window_runner, self.sleeps.append
                )
            if enabled:
                with sqlite3.connect(self.db) as db:
                    db.execute("create table preserved (id integer)")
        self.assertEqual(self.input.read_bytes(), self.descriptor)
        with sqlite3.connect(self.db) as db:
            db.execute("select * from preserved")
        self.assertEqual(self.host.events.count("finalize"), 2)

    def test_no_fence_or_no_drain_means_no_install(self):
        self.host.bad = "quiescent"
        with self.assertRaises(d.Refused):
            self.change()
        self.assertEqual(self.input.read_bytes(), self.descriptor)
        self.assertIsNotNone(gate._read_hold(self.install))
        self.host.bad = ""
        self.host.outcome = "cancelled"
        self.assertEqual(self.settle(), "cancelled")

    def test_uncertain_archive_never_reissues_or_reopens(self):
        handoff = self.change()
        self.host.outcome = "unknown"
        with self.assertRaises(d.Refused):
            self.settle()
        self.host.outcome = "applied"
        with self.assertRaises(d.Refused):
            self.settle()  # stale, otherwise successful check
        self.identity = handoff["request"]["target"]
        self.host.bad = "confirmed"
        with self.assertRaises(d.Refused):
            self.settle()
        self.assertIsNotNone(gate._read_hold(self.install))
        self.host.bad = ""
        self.assertEqual(self.settle(), "applied")
        self.assertEqual(self.host.events.count("finalize"), 1)

    def test_interrupted_install_and_interrupted_return(self):
        def cut(event):
            if event == "effect:primary":
                raise Cut

        with self.assertRaises(Cut):
            self.change(fault=cut)
        self.host.outcome = "cancelled"
        with self.assertRaises(Cut):
            self.settle(fault=cut)
        self.assertIsNotNone(gate._read_hold(self.install))
        self.assertEqual(self.settle(), "cancelled")
        self.pair[0].check(self.input)
        self.assertEqual(self.require_status()["state"], "ROLLED_BACK")

    def test_registration_replacement_and_foreign_command_refused(self):
        self.commands[switch.poller("codex")][-1] = "claude"
        with self.assertRaises(d.Refused):
            self.prepare()
        self.chats[0]["inode"] += 1
        root = Path(self.chats[0]["root"])
        root.rename(root.with_name("moved"))
        root.mkdir(mode=0o700)
        with self.assertRaises(d.Refused):
            self.change()
        self.assertIsNone(self.host.current)

    def test_durable_hold_precedes_open_and_can_be_cancelled_before_drain(self):
        with patch.object(d, "_open_window", side_effect=Cut), self.assertRaises(Cut):
            self.change()
        self.host.outcome = "cancelled"
        self.assertEqual(self.settle(), "cancelled")
        self.assertNotIn("stop", self.host.events)
        self.assertEqual(self.require_window()["id"], self.source)

    def test_foreign_proof_and_third_hash_do_not_restore_or_clear(self):
        self.change()
        self.host.outcome = "cancelled"
        stop_count = self.host.events.count("stop")
        original = self.host.prove
        for patching in (
            {"operation": "0" * 64},
            {"hold_sha256": "0" * 64},
            {"pin": "c" * 64},
            {"sealed": False},
            {"exclusive": False},
        ):
            with (
                patch.object(self.host, "prove", side_effect=lambda h, v=patching: original(h) | v),
                self.assertRaises(d.Refused),
            ):
                self.settle()
            self.assertEqual(self.host.events.count("stop"), stop_count)
            self.assertIsNotNone(gate._read_hold(self.install))
        self.assertEqual(self.settle(), "cancelled")

    def test_no_fence_no_services_and_no_window(self):
        with (
            patch.object(
                self.host,
                "acquire",
                side_effect=lambda req: dict(request=req, exclusive=False, before="a" * 64),
            ),
            self.assertRaises(d.Refused),
        ):
            self.change()
        self.assertNotIn("stop", self.host.events)
        self.assertEqual(self.require_window()["id"], self.source)

    def test_archived_legacy_db_drift_keeps_hold(self):
        self.identity = self.change()["request"]["target"]
        folder = Path(self.identity["manifest_path"]).parent
        (folder / "opencode-dm.db").write_bytes(b"changed")
        with self.assertRaises(d.Refused):
            self.settle()
        self.assertIsNotNone(gate._read_hold(self.install))

    def test_personal_hold_directs_installer_to_supervisor_through_finish(self):
        for enabled in (True, False):
            handoff = self.change(enabled)
            self.identity = handoff["request"]["target"]
            self.source = self.identity["window"]
            for opening in (False, True):
                if opening:
                    self.assertEqual(
                        transaction.settle(
                            self.input,
                            self.pair,
                            self.host,
                            self.consumer,
                            self.window_runner,
                            self.sleeps.append,
                        ),
                        "applied",
                    )
                hold = gate._read_hold(self.install)
                assert hold is not None
                self.assertEqual("opening" in hold, opening)
                with self.assertRaisesRegex(d.Refused, "personal window supervisor") as error:
                    attended.install_identity(d.load_installation(self.input), self.input)
                self.assertNotIn("verify", str(error.exception))
                self.assertEqual(gate._read_hold(self.install), hold)
            self.host.bad = "opened"
            with self.assertRaisesRegex(d.Refused, "fresh poll evidence missing"):
                self.finish()
            self.assertEqual(gate._read_hold(self.install), hold)
            self.host.bad = ""
            with (
                patch.object(self.host, "closed", wraps=self.host.closed) as receipt,
                patch.object(gate, "run_consumer", return_value=gate.Result("exited", 1, b"")),
                self.assertRaisesRegex(d.Refused, "fresh archive check failed"),
            ):
                self.finish()
            receipt.assert_called_once_with(hold["opening"])
            self.assertEqual(gate._read_hold(self.install), hold)
            self.assertEqual(self.finish(), "applied")
            self.assertEqual(
                attended.install_identity(d.load_installation(self.input), self.input),
                self.identity,
            )
            self.host.current = None
        self.assertEqual(self.host.events.count("finalize"), 2)

    def test_closed_receipt_and_reopened_polls_both_required(self):
        handoff = self.change()
        req = handoff["request"]
        self.identity = req["target"]
        initial = req["reservation"]["request"]
        self.assertEqual(len(set(initial["previous"]["readers"].values())), 3)
        self.assertEqual(len(set(initial["candidate"]["readers"].values())), 1)
        self.assertEqual(len(initial["candidate"]["readers"]), 5)
        self.assertLessEqual(req["deadline_ns"], initial["archive"]["until_ns"])
        self.host.bad = "opened"
        with self.assertRaises(d.Refused):
            self.settle()
        self.host.bad = "closed"
        with self.assertRaises(d.Refused):
            self.finish()
        self.assertIsNotNone(gate._read_hold(self.install))
        self.host.bad = ""
        self.assertEqual(self.finish(), "applied")
        self.assertIsNone(gate._read_hold(self.install))
        self.assertEqual(self.host.events.count("finalize"), 1)

    def test_stale_generation_stops_before_drain(self):
        acquire = self.host.acquire
        with (
            patch.object(
                self.host, "acquire", side_effect=lambda r: acquire(r) | dict(generation=7)
            ),
            self.assertRaises(d.Refused),
        ):
            self.change()
        self.assertNotIn("stop", self.host.events)
