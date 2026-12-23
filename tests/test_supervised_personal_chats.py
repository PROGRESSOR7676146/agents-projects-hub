"""A retained direct-message store need not own a live polling barrier."""

from __future__ import annotations

import json
import sqlite3
import unittest
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import patch

import test_supervised_nightly as fixture

from scripts import hub_deploy as deploy
from scripts import hub_supervised_nightly as supervised

AGENTS = ("codex", "opencode", "antigravity", "claude")


def unit(agent):
    return f"{supervised.POLLERS}{agent}.service"


class PersonalPollerTests(unittest.TestCase):
    def installation(self, registered=AGENTS):
        class Installation(fixture.SupervisedTests):
            def write_layout(self, pinned=False):
                if not pinned:
                    agents = AGENTS if "claude" in registered else AGENTS[:-1]
                    self.direct = {unit(agent): agent for agent in agents}
                    self.install["restart_order"].extend(self.direct)
                    self.write_input()
                    self.retained = {
                        f"{agent}-dm": self.base / f"state-{agent}-dm.db"
                        for agent in ("opencode", "antigravity")
                    }
                    for path in self.retained.values():
                        with closing(sqlite3.connect(path)) as db:
                            db.execute("PRAGMA user_version=7")
                super().write_layout(pinned)
                primary = json.loads(self.hub.read_bytes())
                primary.update(
                    schema_version=1,
                    owner_user_ids=[42],
                    state_path=str(self.db),
                    registry_path=str(self.base / "projects.json"),
                    projects=[dict(project_id="example", telegram_chat_id=-1001234567890)],
                    direct_message_project_id="example",
                    dispatch_mode="queue",
                    queue_runtime="external",
                    outbox_runtime="external",
                    external_worker_agent_ids=list(AGENTS),
                    hub_bot=dict(
                        telegram_username="example_hub_bot", token_file=str(self.base / "hub-token")
                    ),
                    personal_chats=[],
                )
                (self.base / "projects.json").write_text("{}")
                claude = primary.pop("agents")[0]
                primary["agents"] = []
                for index, agent in enumerate(AGENTS, 1):
                    record = claude if agent == "claude" else {"runtime": agent}
                    record.update(
                        agent_id=agent,
                        display_name=agent.title(),
                        telegram_username=f"example_{agent}_bot",
                        token_file=str(self.base / f"{agent}-token"),
                        default_model="model",
                    )
                    primary["agents"].append(record)
                    if agent in registered:
                        primary["personal_chats"].append(
                            dict(
                                agent_id=agent,
                                owner_user_id=42,
                                bot_user_id=100000 + index,
                                root=str(self.base / agent),
                                device=1,
                                inode=index,
                            )
                        )
                for path in (self.hub, self.configs / f"claude-{self.old_sha[:7]}.json"):
                    path.write_text(json.dumps(primary))
                    path.chmod(0o600)

            def read_command(self, argv):
                result = super().read_command(argv)
                if argv[0] == "busctl" and argv[-1] == "ExecStartEx":
                    for name, agent in self.direct.items():
                        if argv[-3].endswith(name.replace(".", "_")):
                            body = json.loads(result.stdout)
                            command = body["data"][0]
                            command[1] = [command[0], "serve", str(self.hub), "--agent", agent]
                            return SimpleNamespace(stdout=json.dumps(body))
                if argv[5:7] == ["release-manifest", "backup-inputs"]:
                    body = json.loads(result.stdout)
                    for label, path in self.retained.items():
                        body["databases"][label] = dict(path=str(path), schema_version=7)
                    return SimpleNamespace(stdout=json.dumps(body))
                return result

        case = Installation("test_blocked_adoption_cannot_repeat_or_trigger_rollback")
        self.addCleanup(case.doCleanups)
        case.setUp()
        return case

    def test_five_readers_share_one_hold_and_keep_both_prior_stores(self):
        case = self.installation()
        self.assertEqual(case.guarded()["outcome"], "INSPECTION_REQUIRED")
        expected = dict.fromkeys(["controller.service", *case.direct], str(case.db))
        self.assertEqual(case.ops_adapter.pollers, expected)
        self.assertTrue(case.hold.exists())
        self.assertFalse(any(supervised._marker(p).exists() for p in case.retained.values()))
        metadata = json.loads((case.window() / "metadata.json").read_bytes())
        self.assertEqual(
            set(metadata["nightly"]["ticket"]["before"]["databases"]), {"shared", *case.retained}
        )
        with patch.object(
            supervised, "holds_descriptor", side_effect=lambda *_: case.hold.exists()
        ) as check:
            self.assertEqual(case.finish(), "ACCEPTED")
            self.assertGreaterEqual(check.call_count, 5)
        self.assertFalse(case.hold.exists())
        self.assertTrue(all(p.is_file() for p in case.retained.values()))

    def test_legacy_and_mixed_readers_keep_separate_holds(self):
        for registered in ((), ("opencode",)):
            with self.subTest(registered=registered):
                case = self.installation(registered)
                self.assertEqual(case.guarded()["outcome"], "INSPECTION_REQUIRED")
                for agent in ("opencode", "antigravity"):
                    old = case.retained[f"{agent}-dm"]
                    expected = case.db if agent in registered else old
                    self.assertEqual(case.ops_adapter.pollers[unit(agent)], str(expected))
                    self.assertEqual(supervised._marker(old).exists(), old == expected)
                self.assertEqual(case.finish(), "ACCEPTED")
                case.doCleanups()

    def test_stale_assignment_is_rejected_before_recovery(self):
        case = self.installation()
        self.assertEqual(case.guarded()["outcome"], "INSPECTION_REQUIRED")
        path = case.window() / "metadata.json"
        data = json.loads(path.read_bytes())
        data["nightly"]["maintenance"]["supervision"]["pollers"][unit("opencode")] = str(
            case.retained["opencode-dm"]
        )
        path.write_text(json.dumps(data))
        calls = list(case.manager.calls)
        self.assertEqual(case.finish(), "INSPECTION_REQUIRED")
        self.assertEqual(case.manager.calls, calls)
        self.assertEqual(case.archive_calls, [])
        self.assertTrue(case.hold.is_file())
        self.assertEqual(
            supervised._read(case.window() / "supervision-blocked.json")["reason"],
            "poller inventory changed",
        )

    def test_admission_rejects_unknown_missing_or_relabelled_archived_store(self):
        case = self.installation()
        plan = deploy.verify_saved_plan(case.plan_dir)
        dbs = case.read()["ticket"]["before"]["databases"]
        for invalid in (
            {k: v for k, v in dbs.items() if k != "opencode-dm"},
            {**dbs, "claude-dm": dict(path=str(case.base / "state-claude-dm.db"))},
            {**dbs, "unexpected": dbs["shared"]},
            {**dbs, "opencode-dm": dbs["antigravity-dm"]},
        ):
            with self.assertRaises(deploy.Refused):
                supervised._pollers(plan, case.read_command, invalid)
        (case.base / "state-claude-dm.db").touch(mode=0o600)
        with self.assertRaises(deploy.Refused):
            supervised._pollers(
                plan,
                case.read_command,
                {**dbs, "claude-dm": dict(path=str(case.base / "state-claude-dm.db"))},
            )

    def test_missing_reader_wrong_command_and_config_drift_refuse(self):
        case = self.installation()
        plan = deploy.verify_saved_plan(case.plan_dir)
        dbs = case.read()["ticket"]["before"]["databases"]
        missing = {
            **plan,
            "restart_order": [u for u in plan["restart_order"] if u != unit("claude")],
        }
        with self.assertRaises(deploy.Refused):
            supervised._pollers(missing, case.read_command, dbs)
        case.direct[unit("claude")] = "codex"
        with self.assertRaisesRegex(deploy.Refused, "unexpected poller"):
            supervised._pollers(plan, case.read_command, dbs)
        case.direct[unit("claude")] = "claude"
        case.hub.write_text("{}")
        with self.assertRaisesRegex(deploy.Refused, "polling configuration changed"):
            supervised._pollers(plan, case.read_command, dbs)

    def test_attended_return_uses_same_shared_barrier(self):
        case = self.installation()
        position = case.install["restart_order"].index(unit("opencode"))
        case.interrupt_return(index=position)
        self.assertEqual(case.complete(), "ROLLED_BACK")
        self.assertEqual(case.archive_calls, ["/check"])
        self.assertFalse(case.hold.exists())
        with closing(sqlite3.connect(case.db)) as db:
            self.assertEqual(db.execute("SELECT * FROM retained").fetchall(), [("new work",)])

    def test_one_reader_missing_the_shared_descriptor_blocks_everyone(self):
        case = self.installation()
        case.guarded()
        with patch.object(
            supervised, "holds_descriptor", side_effect=[True, True, True, True, False]
        ):
            self.assertEqual(case.finish(), "INSPECTION_REQUIRED")
        self.assertTrue(case.hold.exists())
        self.assertEqual(case.archive_calls, [])
