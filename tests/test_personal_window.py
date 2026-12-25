"""Attended personal switch on an accepted 65→66 baseline, with a simulated archive."""

import json
import sqlite3
import time
from pathlib import Path
from typing import Any
from unittest.mock import patch

from scripts import hub_archive_gate as gate
from scripts import hub_attended_prepare as attended
from scripts import hub_deploy as d
from scripts import hub_personal_confirmation as confirmation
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
        self.alerts = set()
        self.bad = ""
        self.outcome = "applied"
        self.current = None
        self.pin = "a" * 64

    def alert_once(self, operation, generation, state):
        self.alerts.add((operation, generation, state))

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

    def cohort(self, side):
        return {
            unit: {"pid": i, "marker": f"{i:032x}"}
            for i, unit in enumerate(sorted(side.binding(self.case.input)["readers"]), 101)
        }

    def observe(self, opening) -> dict[str, Any]:
        now = time.time_ns()
        return dict(
            operation=opening["proof"]["operation"],
            generation=opening["generation"],
            opening_sha256=workers.digest(d.canonical_document(opening)),
            released_ns=now - 1000,
            polls={unit: dict(who, success_ns=now) for unit, who in opening["cohort"].items()},
        )

    def verify_held(self, operation, generation, hold_sha256, receipt_sha256):
        inst = self.case.install
        with d._lock(inst):
            path = d._personal_receipt_path(inst, operation)
            return (
                d._personal_receipt(inst, operation, generation)["operation"] == operation
                and workers.digest(gate._hold_path(inst).read_bytes()) == hold_sha256
                and workers.digest(path.read_bytes()) == receipt_sha256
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
        key = self.key()
        self.assertEqual(
            transaction.finish(self.input, self.pair, self.host, self.consumer),
            "awaiting_confirmation",
        )
        return self.confirm(**key)

    def key(self):
        hold = gate._read_hold(self.install)
        assert hold is not None
        reservation = hold["reservation"]
        return dict(
            operation=reservation["request"]["operation"], generation=reservation["generation"]
        )

    def confirm(self, **key):

        return confirmation.confirm(self.input, self.pair, self.host, self.consumer, **key)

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
        self.assertEqual(attended.install_identity(self.install, self.input), self.identity)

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
        self.assertEqual(attended.install_identity(self.install, self.input), self.identity)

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

    def prepare_confirmation(self, enabled=True, *, cancel=False):
        handoff = self.change(enabled)
        if not cancel:
            self.identity = handoff["request"]["target"]
            self.source = self.identity["window"]
        else:
            self.host.outcome = "cancelled"
        result = transaction.settle(
            self.input, self.pair, self.host, self.consumer, self.window_runner, self.sleeps.append
        )
        self.assertEqual(result, "cancelled" if cancel else "applied")
        return self.key()

    def stage_confirmation(self):
        self.assertEqual(
            transaction.finish(self.input, self.pair, self.host, self.consumer),
            "awaiting_confirmation",
        )

    def test_lost_finish_keeps_every_writer_held_until_independent_readback(self):
        for enabled in (True, False):
            key = self.prepare_confirmation(enabled)
            with sqlite3.connect(self.base / "state.db") as db:
                db.execute("CREATE TABLE IF NOT EXISTS fresh_writes(enabled INTEGER)")
                db.execute("INSERT INTO fresh_writes VALUES (?)", (enabled,))
            self.stage_confirmation()

            self.assertEqual(confirmation.inspect(self.install, **key)["state"], "pending")
            held = gate._read_hold(self.install)
            with d._lock(self.install):
                with self.assertRaisesRegex(d.Refused, "personal window supervisor"):
                    d._unfinished(self.install)
                d._unfinished(self.install, hold=False)
            for f in (
                lambda: gate.supersede(self.install, "obsolete"),
                lambda: gate.verify(self.install, self.consumer, self.identity),
                lambda: gate.adopt(self.install, self.consumer, self.identity),
                lambda: d.apply_window(
                    self.install,
                    self.plan,
                    self.manager,
                    self.window_runner,
                    self.sleeps.append,
                    input_path=str(self.input),
                ),
            ):
                with self.assertRaises(d.Refused):
                    f()
            self.assertEqual(gate._read_hold(self.install), held)
            self.assertEqual(self.confirm(**key), "applied")
            self.assertIsNone(gate._read_hold(self.install))
            d._unfinished(self.install)
            self.assertEqual(confirmation.inspect(self.install, **key)["outcome"], "applied")
            with sqlite3.connect(self.base / "state.db") as db:
                self.assertEqual(
                    db.execute("SELECT enabled FROM fresh_writes ORDER BY rowid").fetchall(),
                    [(1,)] if enabled else [(1,), (0,)],
                )
            self.host.current = None

    def test_independent_observation_cannot_substitute_another_cohort_or_generation(self):
        key = self.prepare_confirmation()
        self.stage_confirmation()
        hold = gate._read_hold(self.install)
        assert hold is not None
        observed = self.host.observe(hold["opening"])
        for change in [
            {"generation": -1},
            {"opening_sha256": "0" * 64},
            {"operation": "1" * 64},
            {"polls": {}},
            {"released_ns": time.time_ns() + 1_000_000_000},
        ]:
            with (
                patch.object(self.host, "observe", return_value=observed | change),
                self.assertRaises(d.Refused),
            ):
                self.confirm(**key)
        unit = next(iter(observed["polls"]))
        for change in [
            {"pid": True},
            {"pid": 1},
            {"marker": "f" * 32},
            {"success_ns": 0},
            {"success_ns": observed["released_ns"]},
        ]:
            polls = observed["polls"] | {unit: observed["polls"][unit] | change}
            with (
                patch.object(self.host, "observe", return_value=observed | dict(polls=polls)),
                self.assertRaises(d.Refused),
            ):
                self.confirm(**key)
        for change in [{"generation": True}, {"generation": 9}, {"operation": "0" * 64}]:
            with self.assertRaises(d.Refused):
                self.confirm(**(key | change))
        self.assertEqual(gate._read_hold(self.install), hold)
        self.assertEqual(self.confirm(**key), "applied")

    def test_lost_ack_before_and_after_unlink_uses_the_same_decision(self):
        key = self.prepare_confirmation(cancel=True)
        self.stage_confirmation()
        clear = gate._clear_hold
        with patch.object(gate, "_clear_hold", side_effect=Cut), self.assertRaises(Cut):
            self.confirm(**key)
        first = confirmation.inspect(self.install, **key)
        self.assertEqual(first["state"], "recorded")
        with self.assertRaises(d.Refused):
            d._unfinished(self.install)

        def after(inst):
            clear(inst)
            raise Cut

        with patch.object(gate, "_clear_hold", side_effect=after), self.assertRaises(Cut):
            self.confirm(**key)
        second = confirmation.inspect(self.install, **key)
        self.assertEqual(second, first | {"state": "confirmed"})
        self.assertEqual(second["outcome"], "cancelled")
        with self.assertRaises(d.Refused):
            confirmation.inspect(self.install, **(key | {"generation": 9}))
        d._unfinished(self.install)
        self.assertEqual(self.host.events.count("finalize"), 1)

    def test_recover_at_each_receipt_boundary_without_reopening_or_dispatching(self):
        key = self.prepare_confirmation()

        def snapshot():
            return confirmation.check_completion(self.install, self.host, **key)

        atomic = d._atomic_file

        def after_write(*args):
            atomic(*args)
            raise Cut

        with patch.object(d, "_atomic_file", side_effect=Cut), self.assertRaises(Cut):
            self.stage_confirmation()
        self.assertFalse(snapshot()["staged"])
        with patch.object(d, "_atomic_file", side_effect=after_write), self.assertRaises(Cut):
            self.stage_confirmation()
        self.assertTrue(snapshot()["staged"])
        with self.assertRaises(d.Refused):
            self.stage_confirmation()
        with patch.object(d, "_atomic_file", side_effect=Cut), self.assertRaises(Cut):
            self.confirm(**key)
        self.assertEqual(snapshot()["state"], "pending")
        with patch.object(d, "_atomic_file", side_effect=after_write), self.assertRaises(Cut):
            self.confirm(**key)
        result = snapshot()
        self.assertEqual(result["state"], "recorded")
        with d._lock(self.install), self.assertRaises(d.Refused):
            d._unfinished(self.install)
        self.assertEqual(self.confirm(**key), "applied")
        self.assertEqual(snapshot(), result | dict(state="confirmed"))
        self.assertEqual({a[2] for a in self.host.alerts}, {"pending", "recorded"})
        self.assertEqual(len(self.host.alerts), 2)
        self.assertEqual(self.host.events.count("finalize"), 1)
        self.assertEqual(self.host.events.count("start"), 1)
        with self.assertRaises(d.Refused):
            self.confirm(**key)

    def test_missing_hold_does_not_allow_saved_plan_or_damaged_receipt(self):
        key = self.prepare_confirmation()
        self.stage_confirmation()
        path = gate._hold_path(self.install)
        raw = path.read_bytes()
        path.unlink()
        with self.assertRaisesRegex(d.Refused, "personal window supervisor"):
            d.apply_window(
                self.install,
                self.plan,
                self.manager,
                self.window_runner,
                self.sleeps.append,
                input_path=str(self.input),
            )
        with self.assertRaises(d.Refused):
            confirmation.inspect(self.install, **key)
        d._atomic_file(path, raw, 0o600)
        with (
            patch.object(self.host, "closed", return_value={"closed": False}),
            self.assertRaises(d.Refused),
        ):
            self.confirm(**key)
        self.assertEqual(path.read_bytes(), raw)
        self.confirm(**key)
        receipt = d._personal_receipt_path(self.install, key["operation"])
        original = receipt.read_bytes()
        for data in (b"{", b"{}", original.replace(b'"applied"', b'"cancelled"')):
            receipt.write_bytes(data)
            with self.assertRaises(d.Refused):
                d._unfinished(self.install)
            with self.assertRaises(d.Refused):
                confirmation.inspect(self.install, **key)
        receipt.write_bytes(original)
        d._unfinished(self.install)

    def test_missing_hold_before_held_verification_never_admits_writers(self):
        key = self.prepare_confirmation()
        self.stage_confirmation()
        with (
            patch.object(self.host, "verify_held", return_value=False),
            self.assertRaises(d.Refused),
        ):
            self.confirm(**key)
        pending = gate._hold_path(self.install)
        raw = pending.read_bytes()
        pending.unlink()
        with self.assertRaises(d.Refused):
            d._unfinished(self.install)
        self.assertEqual(
            confirmation.check_completion(self.install, self.host, **key)["state"], "unknown"
        )
        with self.assertRaises(d.Refused):
            gate._write_hold(self.install, {"state": "other"})
        d._atomic_file(pending, raw, 0o600)
        clear = d._atomic_file

        def cut(path, data, mode):
            if path == pending:
                raise Cut
            clear(path, data, mode)

        with patch.object(d, "_atomic_file", side_effect=cut), self.assertRaises(Cut):
            self.confirm(**key)
        self.assertEqual(pending.read_bytes(), raw)
        self.assertEqual(confirmation.inspect(self.install, **key)["state"], "recorded")
        with self.assertRaises(d.Refused):
            d._unfinished(self.install)
        self.assertEqual(self.confirm(**key), "applied")
        d._unfinished(self.install)

    def test_interrupted_release_never_confirms_a_damaged_residual_hold(self):
        key = self.prepare_confirmation()
        self.stage_confirmation()
        pending = gate._hold_path(self.install)
        tag = pending.with_name("personal-hold.kind")
        receipt = d._personal_receipt_path(self.install, key["operation"])
        write = d._atomic_file

        def interrupt(path, data, mode):
            if path == pending and data is None:
                self.assertFalse(tag.exists())
                raise Cut
            write(path, data, mode)

        with patch.object(d, "_atomic_file", side_effect=interrupt), self.assertRaises(Cut):
            self.confirm(**key)
        raw, saved = pending.read_bytes(), receipt.read_bytes()
        events = self.host.events.copy()

        def check(state):
            result = confirmation.check_completion(self.install, self.host, **key)
            self.assertEqual(result["state"], state)
            self.assertIn((key["operation"], key["generation"], state), self.host.alerts)
            self.assertEqual(receipt.read_bytes(), saved)
            self.assertEqual(self.host.events, events)
            self.assertFalse(tag.exists())
            with self.assertRaises(d.Refused):
                d._unfinished(self.install)

        check("recorded")
        changed = json.loads(raw)
        changed["reservation"]["request"]["operation"] = "f" * 64
        for data in (
            b'{"state":"other"}\n',
            b'{"state":"attempted"}\n',
            b'{"state":"personal"}\n',
            d.canonical_document(changed) + b"\n",
            b"{",
        ):
            with self.subTest(data=data[:30]):
                self.host.alerts.clear()
                pending.write_bytes(data)
                check("unknown")
                self.assertEqual(pending.read_bytes(), data)

    def test_confirmed_result_does_not_consume_a_later_personal_window(self):
        key = self.prepare_confirmation()
        self.stage_confirmation()
        self.assertEqual(self.confirm(**key), "applied")
        old = confirmation.check_completion(self.install, self.host, **key)
        self.assertEqual(old["state"], "confirmed")
        self.host.current = None
        plan, acquire = self.host.plan, self.host.acquire
        with (
            patch.object(self.host, "plan", side_effect=lambda r: plan(r) | dict(generation=8)),
            patch.object(
                self.host, "acquire", side_effect=lambda r: acquire(r) | dict(generation=9)
            ),
        ):
            self.change(False)
        later = self.key()
        self.assertNotEqual(key["operation"], later["operation"])
        pending = gate._hold_path(self.install)
        raw = pending.read_bytes()
        self.assertEqual(confirmation.check_completion(self.install, self.host, **key), old)
        self.assertFalse(self.host.alerts)
        self.assertEqual(confirmation.inspect(self.install, **later)["state"], "pending")
        self.assertEqual(pending.read_bytes(), raw)
        with self.assertRaises(d.Refused):
            d._unfinished(self.install)

    def test_new_boot_stops_both_outcomes_before_opening(self):
        with patch.object(transaction, "_boot_id", return_value="prior"):
            handoff = self.change()
        before = gate._hold_path(self.install).read_bytes()
        for outcome in ("applied", "cancelled"):
            self.host.outcome = outcome
            self.identity = (
                handoff["request"]["target"]
                if outcome == "applied"
                else handoff["request"]["reservation"]["request"]["source"]
            )
            with self.assertRaisesRegex(d.Refused, "boot changed"):
                self.settle()
            self.assertEqual(gate._hold_path(self.install).read_bytes(), before)
            self.assertNotIn("recovery", self.host.events)

    def test_damaged_hold_after_recording_alerts_instead_of_reporting_success(self):
        key = self.prepare_confirmation()
        self.stage_confirmation()
        with patch.object(gate, "_clear_hold", side_effect=Cut), self.assertRaises(Cut):
            self.confirm(**key)
        pending = gate._hold_path(self.install)
        original = pending.read_bytes()
        for damaged in (b"{}", b'{"state":"generic"}', original + b" "):
            pending.write_bytes(damaged)
            self.assertEqual(
                confirmation.check_completion(self.install, self.host, **key)["state"], "unknown"
            )
            self.assertIn((key["operation"], key["generation"], "unknown"), self.host.alerts)
            with self.assertRaises(d.Refused):
                d._unfinished(self.install)
        pending.write_bytes(original)
        self.assertEqual(self.confirm(**key), "applied")

    def test_cancellation_rejects_changed_or_missing_snapshot_before_recovery(self):
        handoff = self.change()
        self.host.outcome = "cancelled"
        root = Path(self.install["ops_dir"]) / handoff["request"]["target"]["window"]
        snapshot = root / "state.db"
        raw = snapshot.read_bytes()
        snapshot.write_bytes(raw + b"changed")
        for missing in (False, True):
            if missing:
                snapshot.unlink()
            with self.assertRaises((d.Refused, OSError)):
                self.settle()
            self.assertNotIn("recovery", self.host.events)
            self.assertFalse(confirmation.inspect(self.install, **self.key())["opened"])
        d._atomic_file(snapshot, raw, 0o600)
        self.assertEqual(self.settle(), "cancelled")

    def test_every_reserved_snapshot_must_survive_until_release(self):
        key = self.prepare_confirmation()
        self.stage_confirmation()
        root = Path(self.install["ops_dir"]) / self.source
        for name in ("state.db", "opencode-dm.db", "antigravity-dm.db"):
            snapshot = root / name
            data = snapshot.read_bytes()
            snapshot.write_bytes(data + b"changed")
            with self.assertRaises(d.Refused):
                self.confirm(**key)
            self.assertEqual(confirmation.inspect(self.install, **key)["state"], "pending")
            snapshot.write_bytes(data)
        self.assertEqual(self.confirm(**key), "applied")

    def test_archive_reads_exact_held_bytes_without_deploy_lock_before_release(self):
        key = self.prepare_confirmation()
        self.stage_confirmation()
        path = gate._hold_path(self.install)
        receipt = d._personal_receipt_path(self.install, key["operation"])
        raw = path.read_bytes()
        path.write_bytes(raw + b"\n")
        with self.assertRaises(d.Refused):
            self.confirm(**key)
        path.write_bytes(raw)
        for unknown in (False, None, 1):
            with (
                patch.object(self.host, "verify_held", return_value=unknown),
                self.assertRaises(d.Refused),
            ):
                self.confirm(**key)
            self.assertEqual(confirmation.inspect(self.install, **key)["state"], "recorded")
            self.assertEqual(path.read_bytes(), raw)
        saved = receipt.read_bytes()
        with patch.object(self.host, "verify_held", wraps=self.host.verify_held) as check:
            self.assertEqual(self.confirm(**key), "applied")
        check.assert_called_once_with(
            key["operation"], key["generation"], workers.digest(raw), workers.digest(saved)
        )
        self.assertEqual(receipt.read_bytes(), saved)

    def test_recheck_after_held_read_before_removing_hold(self):
        key = self.prepare_confirmation()
        self.stage_confirmation()
        path = gate._hold_path(self.install)
        receipt = d._personal_receipt_path(self.install, key["operation"])
        snapshot = Path(self.install["ops_dir"]) / self.source / "state.db"
        raw, data = path.read_bytes(), snapshot.read_bytes()
        now = time.time_ns

        def drift(*args):
            if action == "age":
                clock.side_effect = lambda: now() + 61_000_000_000
            elif action == "reader":
                self.host.bad = "opened"
            else:
                assert isinstance(action, Path)
                action.write_bytes(action.read_bytes() + b" ")
            return True

        for action in ("age", "reader", path, receipt, snapshot):
            with (
                patch.object(time, "time_ns", side_effect=now) as clock,
                patch.object(self.host, "verify_held", side_effect=drift),
                self.assertRaises(d.Refused),
            ):
                self.confirm(**key)
            self.assertTrue(path.exists())
            with self.assertRaises(d.Refused):
                d._unfinished(self.install)
            self.host.bad = ""
            if action == receipt:
                receipt.write_bytes(receipt.read_bytes()[:-1])
            path.write_bytes(raw)
            snapshot.write_bytes(data)
        self.assertEqual(self.confirm(**key), "applied")

    def test_confirmation_rechecks_live_binding_and_pending_writes(self):
        key = self.prepare_confirmation()
        self.stage_confirmation()
        hold = gate._read_hold(self.install)
        assert hold is not None
        with self.assertRaises(BlockingIOError), d._lock(self.install):
            self.confirm(**key)

        def race(opening):
            with d._lock(self.install):
                gate._write_hold(self.install, hold | {"changed": True})
            return Supervisor.observe(self.host, opening)

        with patch.object(self.host, "observe", side_effect=race), self.assertRaises(d.Refused):
            self.confirm(**key)
        updated = gate._read_hold(self.install)
        assert updated is not None
        self.assertTrue(updated["changed"])
        with self.assertRaises(d.Refused):
            d._unfinished(self.install)

    def test_unreadable_pre_window_personal_hold_cannot_be_superseded(self):
        with patch.object(d, "_open_window", side_effect=Cut), self.assertRaises(Cut):
            self.change()
        key = self.key()
        path = gate._hold_path(self.install)
        raw = path.read_bytes()
        for data in (b"{", b"{}", raw):
            path.write_bytes(data)
            path.chmod(0o644 if data == raw else 0o600)
            with self.assertRaises(d.Refused):
                gate.supersede(self.install, "obsolete")
            with self.assertRaises(d.Refused):
                gate.verify(self.install, self.consumer, self.identity)
            with self.assertRaises(d.Refused):
                d._unfinished(self.install)
            self.assertEqual(
                confirmation.check_completion(self.install, self.host, **key)["state"], "unknown"
            )
            self.assertEqual(path.read_bytes(), data)

    def test_disable_cancel_after_recording_requires_same_original_processes(self):
        self.identity = self.change()["request"]["target"]
        self.source = self.identity["window"]
        self.settle()
        self.host.current = None
        key = self.prepare_confirmation(False, cancel=True)
        self.stage_confirmation()
        with patch.object(gate, "_clear_hold", side_effect=Cut), self.assertRaises(Cut):
            self.confirm(**key)
        recorded = confirmation.inspect(self.install, **key)
        self.assertEqual(recorded["state"], "recorded")
        original = self.host.cohort

        def restarted(side):
            cohort = original(side)
            cohort[next(iter(cohort))]["pid"] = 9999
            return cohort

        with patch.object(self.host, "cohort", side_effect=restarted), self.assertRaises(d.Refused):
            self.confirm(**key)
        self.assertEqual(confirmation.inspect(self.install, **key), recorded)
        with self.assertRaises(d.Refused):
            d._unfinished(self.install)
        self.assertEqual(self.confirm(**key), "cancelled")
        self.assertEqual(
            confirmation.inspect(self.install, **key), recorded | dict(state="confirmed")
        )

    def test_busy_inspection_is_distinct_from_unknown_outcome(self):
        key = self.prepare_confirmation()
        with d._lock(self.install):
            self.assertEqual(
                confirmation.check_completion(self.install, self.host, **key)["state"], "busy"
            )
        self.assertFalse(self.host.alerts)
        self.assertIsNotNone(gate._read_hold(self.install))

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
