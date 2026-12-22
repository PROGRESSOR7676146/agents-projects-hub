"""Inactive service adapter. No installed unit or real Codex state is used."""

import fcntl
import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from hermes_codex_router import cli_store as core
from hermes_codex_router import codex_gate as gate
from hermes_codex_router import codex_package as npm
from hermes_codex_router import codex_switch as switch
from hermes_codex_router import codex_switch_guard as guard
from hermes_codex_router import codex_switch_services as services
from scripts import hub_deploy as deploy
from tests import test_codex_cli_store as fixtures
from tests import test_codex_cli_switch as switches
from tests import test_hub_deploy as windows


class ServiceTests(fixtures.StoreFixture):
    def setUp(self):
        super().setUp()
        self.path = self.root / "manifest.json"
        self.home = self.root / "home"
        self.home.mkdir(mode=0o700)
        self.old = npm.publish(self.store, "1.2.3", fixtures.package(), now=10)
        self.new = npm.publish(self.store, "1.3.0", fixtures.package("1.3.0"), now=10)
        self.manifest: dict = dict(
            hub_git_sha=switches.SHA,
            codex_binary=switch.pin(self.store, self.old),
            codex_home=str(self.home),
            state_path=str(self.root / "state"),
            hub_config=str(self.root / "hub"),
            socket_path=str(self.home / "socket"),
        )
        core.write(self.path, self.manifest)
        self.config = SimpleNamespace(
            codex_permission_profile="full",
            tlive_enabled=False,
            queue_runtime="external",
            dispatch_mode="queue",
            manage_codex_server=False,
            codex_worker_count=2,
            state_path=Path(self.manifest["state_path"]),
            codex_socket_path=Path(self.manifest["socket_path"]),
            external_worker_agent_ids=("codex",),
        )
        self.binding = self.root / "launch.json"
        core.write(self.binding, dict(store=str(self.store), manifest=str(self.path)))
        self.enterContext(patch.dict(os.environ, HUB_CODEX_LAUNCH_CONFIG=str(self.binding)))
        self.enterContext(patch.object(guard, "load_codex_worker_config", return_value=self.config))
        self.enterContext(patch.object(guard, "independent"))
        self.deploy_lock = self.enterContext((self.root / "deploy.lock").open("w"))
        fcntl.flock(self.deploy_lock, fcntl.LOCK_EX)
        self.svc = services.Services(
            self.store, self.path, switches.SHA, deploy_fd=self.deploy_lock.fileno()
        )

    def test_released_deploy_lock_refuses_service_control(self):
        fcntl.flock(self.deploy_lock, fcntl.LOCK_UN)
        with patch.object(services, "control") as effect, self.assertRaises(ValueError):
            self.svc.stop_server()
        effect.assert_not_called()

    def test_worker_cycle_skips_both_fences_without_lease(self):
        from contextlib import nullcontext

        from hermes_codex_router.external_worker import ExternalQueueWorker

        worker = Mock(agent=SimpleNamespace(runtime="codex"))
        worker.activity.operation.return_value = nullcontext(True)
        with core.lock(self.store, exclusive=True):
            self.assertFalse(ExternalQueueWorker.run_cycle(worker))
            self.assertFalse(ExternalQueueWorker._run_connect_cycle(worker))
        core.write(self.store / "pending.json", {})
        self.assertFalse(ExternalQueueWorker.run_cycle(worker))
        worker._run_admitted_cycle.assert_not_called()
        worker._run_admitted_connect_cycle.assert_not_called()
        (self.store / "pending.json").unlink()

        def execute():
            with self.assertRaises(BlockingIOError), core.lock(self.store, exclusive=True):
                self.fail("switch during execution")
            return True

        worker._run_admitted_cycle.side_effect = execute
        self.assertTrue(ExternalQueueWorker.run_cycle(worker))

    def test_failed_start_is_recoverable_but_uncertain_stop_is_not(self):
        result = Mock(
            stdout="LoadState=loaded\nActiveState=failed\nSubState=failed\nMainPID=0\nControlGroup=\nResult=exit-code"
        )
        with patch.object(subprocess, "run", return_value=result):
            self.assertEqual(services.unit_state(services.SERVER), ("inactive", 0))
            result.stdout = result.stdout.replace("exit-code", "timeout")
            with self.assertRaises(ValueError):
                services.unit_state(services.SERVER)

    def test_failed_unit_with_remaining_processes_is_not_stopped(self):
        output = "LoadState=loaded\nActiveState=failed\nSubState=failed\nMainPID=0\nResult=exit-code\nControlGroup=/example.service"
        with (
            patch.object(services, "control", return_value=output),
            patch.object(Path, "read_text", return_value="populated 1\nfrozen 0\n"),
        ):
            with self.assertRaisesRegex(ValueError, "populated_unit"):
                services.unit_state(services.SERVER)

    def test_socket_left_behind_blocks_snapshot_before_any_change(self):
        path = Path(self.manifest["socket_path"])
        path.symlink_to("missing")
        with (
            patch.object(self.svc, "_pending", return_value=self.manifest),
            patch.object(services, "unit_state", return_value=("inactive", 0)),
            patch.object(services.codex_snapshot, "rollback_check") as snap,
        ):
            with self.assertRaisesRegex(ValueError, "socket_remains"):
                self.svc.check_state(self.old, self.new)
            snap.assert_not_called()
        self.assertTrue(path.is_symlink())

    def test_systemd_argv_deadline_and_stop_requires_process_exit(self):
        with patch.object(subprocess, "run", return_value=SimpleNamespace(stdout="")) as run:
            services.control("stop", services.SERVER)
            self.assertEqual(
                run.call_args.args[0], ["/usr/bin/systemctl", "--user", "stop", services.SERVER]
            )
            self.assertLessEqual(run.call_args.kwargs["timeout"], 45)
            with self.assertRaises(ValueError):
                services.control("start", "unrelated.service")
            run.assert_called_once()
        with (
            patch.object(
                services, "unit_state", side_effect=[("active", os.getpid()), ("inactive", 0)]
            ),
            patch.object(services, "control"),
        ):
            with self.assertRaises(ValueError):
                services.stop(services.SERVER)

    def test_failed_scope_or_client_never_stops_a_unit(self):
        with (
            patch.object(services, "control") as effect,
            patch.object(self.svc, "verify_server"),
            patch.object(services, "_server", return_value=42),
            patch.object(
                services,
                "unit_state",
                side_effect=lambda u: ("active", list(self.svc.workers).index(u) + 100),
            ),
            patch.object(self.svc, "worker_ready", return_value=True),
            patch.object(guard, "inventory", side_effect=ValueError) as seen,
            patch.object(guard, "idle"),
        ):
            self.assertFalse(self.svc.preflight(self.old))
            seen.assert_called_once_with(
                self.store, self.manifest, server=42, workers={100, 101}, stopped=True
            )
            self.config.tlive_enabled = True
            with self.assertRaises(ValueError):
                self.svc.stop_workers(list(guard.units(2)))
            effect.assert_not_called()

    def test_start_needs_matching_live_lock_holder_and_is_single_use(self):
        pending = dict(
            run_id="example",
            amendment=dict(old=core.sha(self.path), new="c" * 64, release=switches.SHA),
        )
        core.write(self.store / "pending.json", pending)
        with self.assertRaises((ValueError, OSError)):
            with guard.server_start(self.path, self.manifest):
                self.fail("ordinary start while pending")
        with (
            patch("hermes_codex_router.codex_server_service.verify_pins"),
            core.lock(self.store, exclusive=True) as fd,
            patch.object(guard, "inventory"),
            patch.object(guard, "idle"),
        ):
            with guard.start_permit(self.store, self.path, fd):
                with guard.server_start(self.path, self.manifest) as switching:
                    self.assertTrue(switching)
                with self.assertRaises((ValueError, OSError)):
                    with guard.server_start(self.path, self.manifest):
                        self.fail("reused permit")
            with guard.start_permit(self.store, self.path, fd):
                core.write(self.path, dict(self.manifest, other=True))
                with self.assertRaises((ValueError, OSError)):
                    with guard.server_start(self.path, core.read(self.path)):
                        self.fail("foreign manifest")

    def test_ordinary_boot_keeps_lock_through_exec_and_needs_committed_pin(self):
        core.write(self.store / "active.json", dict(active=self.old))
        with guard.server_start(self.path, self.manifest) as switching:
            self.assertFalse(switching)
            with self.assertRaises(BlockingIOError), core.lock(self.store, exclusive=True):
                self.fail("unfenced start")
        core.write(self.store / "active.json", dict(active=self.new))
        with self.assertRaises(ValueError), guard.server_start(self.path, self.manifest):
            self.fail("uncommitted pin")

    def test_socket_proof_rejects_fallback_and_changed_listener(self):
        core.write(self.store / "active.json", dict(active=self.old))
        peer = Mock(transport_mode="stdio-fallback")
        supervisor = Mock()
        supervisor.client.return_value = peer
        with patch.object(guard, "listener", return_value=123):
            with self.assertRaises(ValueError):
                guard.worker_start(self.config, supervisor, "codex-worker", "marker")
            peer.transport_mode = "socket"
            guard.worker_start(self.config, supervisor, "codex-worker", "marker")
            self.assertFalse(supervisor.client.call_args.kwargs["allow_fallback"])
            self.assertTrue(
                guard.proven(self.store, self.manifest, "codex-worker", os.getpid(), "marker")
            )
            self.assertFalse(
                guard.proven(self.store, self.manifest, "codex-worker", os.getpid(), "other")
            )
        with patch.object(guard, "listener", return_value=456):
            self.assertFalse(
                guard.proven(self.store, self.manifest, "codex-worker", os.getpid(), "marker")
            )

    def test_after_stop_only_untouched_queue_is_allowed(self):
        core.write(
            self.store / "pending.json",
            dict(
                workers=list(guard.units(2)),
                amendment=dict(release=switches.SHA, old=core.sha(self.path), new="b" * 64),
            ),
        )
        with (
            patch.object(services, "stop") as stop,
            patch.object(guard, "idle", side_effect=[None, ValueError]) as idle,
            patch.object(guard, "inventory"),
        ):
            with self.assertRaises(ValueError):
                self.svc.stop_workers(list(guard.units(2)))
            self.assertEqual(stop.call_count, 2)
            idle.assert_called_with(self.manifest, queued=True)

    def test_start_permit_dies_with_holder_even_if_file_survives(self):
        core.write(
            self.store / "pending.json",
            dict(amendment=dict(old=core.sha(self.path), new="b" * 64, release=switches.SHA)),
        )
        with core.lock(self.store, exclusive=True) as fd:
            with guard.start_permit(self.store, self.path, fd):
                stale = core.read(self.store / "start.json")
        core.write(self.store / "start.json", stale)
        with self.assertRaises((OSError, ValueError)), guard.server_start(self.path, self.manifest):
            self.fail("dead owner authorized a new start")

    def test_inactive_fallback_and_selected_guardian_have_different_argv(self):
        import sys

        from hermes_codex_router.codex_transports import StdioJsonLineTransport

        with (
            patch.object(subprocess, "Popen") as popen,
            patch.object(StdioJsonLineTransport, "__init__", return_value=None),
        ):
            StdioJsonLineTransport.start("/example", managed=True)
            self.assertEqual(
                popen.call_args.args[0],
                (
                    sys.executable,
                    "-I",
                    "-B",
                    "-m",
                    "hermes_codex_router.codex_launcher",
                    "app-server",
                    "--stdio",
                ),
            )
            StdioJsonLineTransport.start("/example")
            self.assertEqual(popen.call_args.args[0], ("/example", "app-server", "--stdio"))

    def test_one_slot_with_bad_heartbeat_keeps_committed_fence(self):
        window = self.root / "window"
        window.mkdir(mode=0o700)
        gate.evidence(self.store, switches.SHA, self.new, self.old, gate=lambda *_: "passed")
        tx = switch.Transaction(self.store, self.path, window, switches.SHA, self.svc)
        states = {
            unit: ("active", 1000000000 + i)
            for i, unit in enumerate((services.SERVER, *self.svc.workers))
        }
        events = []

        def action(command, unit):
            events.append((command, unit))
            if command == "start":
                if unit == services.SERVER:
                    with guard.server_start(self.path, core.read(self.path)) as switching:
                        self.assertTrue(switching)
                else:
                    self.assertTrue((self.store / "active.json").exists())
                    self.assertFalse((self.store / "pending.json").exists())
                states[unit] = ("active", 1000000000)
            else:
                states[unit] = ("inactive", 0)

        def worker(unit, *, idle):
            if not idle and unit.endswith("@2.service"):
                raise ValueError("changed heartbeat")
            return True

        with (
            patch.object(services, "control", side_effect=action),
            patch.object(services, "unit_state", side_effect=states.__getitem__),
            patch.object(services, "_server", return_value=1000000000),
            patch.object(services, "verify_manifest"),
            patch.object(guard, "idle"),
            patch.object(guard, "inventory"),
            patch.object(self.svc, "verify_server"),
            patch.object(self.svc, "worker_ready", side_effect=worker),
            patch.object(services.codex_snapshot, "rollback_check", return_value=True),
            patch("hermes_codex_router.codex_server_service.verify_pins"),
        ):
            self.assertEqual(
                tx.change("one", self.old, self.new, allowed=lambda: True)["outcome"],
                "inspection_required",
            )
            self.assertTrue((self.store / "service.json").exists())
            self.assertEqual(core.read(self.path)["codex_binary"], switch.pin(self.store, self.new))
            before = events.copy()
            with patch.object(self.svc, "worker_ready", return_value=True):
                self.assertEqual(
                    tx.change("one", self.old, self.new, allowed=lambda: True)["outcome"],
                    "promoted",
                )
            self.assertEqual(before, events)
            self.assertEqual(
                events,
                [("stop", u) for u in (*self.svc.workers, services.SERVER)]
                + [("start", u) for u in (services.SERVER, *self.svc.workers)],
            )

    def test_real_worker_heartbeat_requires_matching_release_pid_listener_and_marker(self):
        import sqlite3
        from datetime import datetime, timezone

        from hermes_codex_router.release_identity import ReleaseIdentity
        from hermes_codex_router.state import HubState

        db = HubState.open(self.config.state_path, codex_permission_profile="full")
        self.addCleanup(db.close)
        now = datetime.now(timezone.utc)
        with (
            patch.object(guard, "listener", return_value=123),
            patch.object(services, "unit_state", return_value=("active", os.getpid())),
        ):
            unit = next(iter(self.svc.workers))
            self.assertFalse(self.svc.worker_ready(unit, idle=True))
            db.upsert_runtime_health(
                component="provider_worker",
                instance_id="codex-worker",
                runtime="codex",
                agent_id="codex",
                pid=os.getpid(),
                process_start_marker="marker",
                started_at=now,
                heartbeat_at=now,
                activity_state="idle",
                release_identity=ReleaseIdentity("1.0.0", switches.SHA, now.isoformat(), True),
            )
            core.write(
                self.store / "codex-worker.json", guard._proof(self.manifest, os.getpid(), "marker")
            )
            self.assertTrue(self.svc.worker_ready(unit, idle=True))
            with sqlite3.connect(self.config.state_path) as con:
                con.execute("UPDATE runtime_health SET release_git_sha=?", ("b" * 40,))
            self.assertFalse(self.svc.worker_ready(unit, idle=True))

    def test_preflight_uses_strict_idle_before_stop(self):
        with patch.object(guard, "independent"):
            with patch(
                "hermes_codex_router.codex_server_service.require_idle_state",
                side_effect=ValueError,
            ) as check:
                self.assertEqual(self.svc.preflight(self.old), [])
                check.assert_called_once_with(self.config.state_path, allow_queued_tail=False)

    def test_inventory_rejects_aliased_native_file_and_unknown_consumer(self):
        from hermes_codex_router import codex_server_service as server

        manifest = dict(self.manifest, tlive_daemon={"path": "/usr/bin/true"})
        with (
            patch.object(
                server, "_same_uid_processes", return_value=[("42", [[b"other"]], b"other")]
            ),
            patch.object(Path, "stat", return_value=Path("/usr/bin/true").stat()),
        ):
            with self.assertRaisesRegex(ValueError, "native_client"):
                guard.inventory(self.store, manifest)
        with patch.object(
            server,
            "_same_uid_processes",
            return_value=[("42", [[b"hcr", b"worker", b"--agent", b"codex"]], b"")],
        ):
            with self.assertRaisesRegex(ValueError, "worker_present"):
                guard.inventory(self.store, manifest, stopped=True)
        with patch.object(
            server,
            "_same_uid_processes",
            return_value=[
                ("42", [[b"hcr", b"controller", os.fsencode(self.manifest["hub_config"])]], b"")
            ],
        ):
            guard.inventory(self.store, manifest, stopped=True)


class DeployTests(windows.WindowFixture):
    def test_pending_fences_before_any_window_effect(self):
        store = self.ops / "codex-cli-store"
        core.initialize(store, "codex")
        for name in ("pending.json", "service.json"):
            core.write(store / name, {})
            with self.assertRaisesRegex(deploy.Refused, "Codex"):
                self.execute()
            (store / name).unlink()
        self.assertIsNone(deploy.last_window(self.install))

    def test_hub_rollback_preserves_committed_cli_and_rejects_edits(self):
        store = self.ops / "codex-cli-store"
        core.initialize(store, "codex")
        old = npm.publish(store, "1.2.3", fixtures.package(), now=10)
        new = npm.publish(store, "1.3.0", fixtures.package("1.3.0"), now=10)
        core.write(
            self.manifest, dict(hub_git_sha=self.old_sha, codex_binary=switch.pin(store, old))
        )
        previous = deploy.discover_installation(
            self.install, self.runner, lambda *_: True, lambda _: 0
        )
        candidate = deploy.prepare_stage(
            self.install, previous, "v2.0.0", self.runner, python=Path("/usr/bin/python3")
        )
        self.plan = deploy.create_plan(self.install, previous, candidate, self.runner)
        window = self.ops / self.execute()["id"]
        gate.evidence(store, self.new_sha, new, old, gate=lambda *_: "passed")
        tx = switch.Transaction(store, self.manifest, window, self.new_sha, switches.Services())
        self.assertEqual(tx.change("next", old, new, allowed=lambda: True)["outcome"], "promoted")
        changed = self.manifest.read_bytes()

        def runner(argv, **kwargs):
            if "hermes_codex_router.codex_store_command" in argv:
                from hermes_codex_router.codex_store_command import project_rollback

                return SimpleNamespace(
                    stdout=json.dumps(project_rollback(json.loads(kwargs["input"])))
                )
            return self.window_runner(argv, **kwargs)

        def rollback():
            return deploy.rollback_window(
                self.install, window.name, self.manager, runner, self.sleeps.append
            )

        with self.assertRaises(ValueError):
            rollback()
        gate.evidence(store, self.old_sha, new, new, gate=lambda *_: "passed")
        core.write(self.manifest, dict(core.read(self.manifest), foreign=True))
        with self.assertRaises(ValueError):
            rollback()
        core.replace(self.manifest, changed)
        self.assertEqual(rollback()["outcome"], "ROLLED_BACK")
        self.assertEqual(
            core.read(self.manifest),
            dict(hub_git_sha=self.old_sha, codex_binary=switch.pin(store, new)),
        )
        self.assertEqual(rollback()["outcome"], "ROLLED_BACK")
