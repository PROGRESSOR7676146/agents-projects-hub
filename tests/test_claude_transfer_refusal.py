"""Retained Claude leases cannot enter unsupported native transfer paths."""

from __future__ import annotations

import tempfile
import unittest
from contextlib import ExitStack
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from hermes_codex_router.claude_local import session_writer_lock
from hermes_codex_router.hub_config import AgentDefinition
from hermes_codex_router.state import HubState
from tests.claude_local_fixture import finish_host_turn
from tests.hub_service_harness import ANTIGRAVITY, CODEX, HubHarness

NATIVE_UUID = "00000000-0000-4000-8000-000000000001"
CLAUDE = replace(
    ANTIGRAVITY,
    agent_id="claude",
    runtime="claude",
    display_name="Claude",
    telegram_username="example_claude_bot",
    default_model="example-claude",
)


class ClaudeTransferRefusalTests(unittest.TestCase):
    def harness(
        self, *, agent: AgentDefinition = CLAUDE, dispatch_mode: str = "queue"
    ) -> HubHarness:
        temporary = tempfile.TemporaryDirectory(prefix="example-claude-transfer-")
        self.addCleanup(temporary.cleanup)
        hub = HubHarness(Path(temporary.name), agents=(CODEX, agent), dispatch_mode=dispatch_mode)
        self.addCleanup(hub.close)
        return hub

    @staticmethod
    def retained_snapshot(hub: HubHarness) -> dict[str, list[tuple[object, ...]]]:
        return {
            table: [
                tuple(row)
                for row in hub.service.state._connection.execute(f"SELECT * FROM {table}")
            ]
            for table in (
                "agent_sessions",
                "provider_jobs",
                "provider_job_holds",
                "provider_execution_checkpoints",
                "provider_job_results",
            )
        }

    def test_claude_and_alias_transfer_refuse_before_preparation_or_lease_mutation(self) -> None:
        alias = replace(CLAUDE, agent_id="reviewer", telegram_username="example_reviewer_bot")
        for agent in (CLAUDE, alias):
            for mode in ("queue", "inline"):
                for command, writer in (("/local", "telegram"), ("/return", "local")):
                    with self.subTest(agent=agent.agent_id, mode=mode, command=command):
                        hub = self.harness(agent=agent, dispatch_mode=mode)
                        saved = hub.activate(
                            agent, provider_session_id=NATIVE_UUID, writer_mode=writer
                        )
                        before = self.retained_snapshot(hub)
                        with ExitStack() as stack:
                            for owner, name in (
                                (type(hub.service.state), "writer_transfer_snapshot"),
                                (type(hub.service.state), "set_writer_mode"),
                                (type(hub.service), "_enqueue_provider_turn"),
                            ):
                                stack.enter_context(
                                    patch.object(
                                        owner,
                                        name,
                                        side_effect=AssertionError("transfer boundary crossed"),
                                    )
                                )
                            stack.enter_context(
                                patch(
                                    "hermes_codex_router.service.session_resume_command",
                                    side_effect=AssertionError("resume prepared"),
                                )
                            )
                            self.assertTrue(hub.send(command, message_id=101))
                        self.assertIn(
                            "Claude native session transfer is not supported", hub.last_reply
                        )
                        self.assertIn("did not invoke the provider", hub.last_reply)
                        self.assertEqual(hub.session(), saved)
                        self.assertEqual(self.retained_snapshot(hub), before)
                        self.assertEqual(hub.client.turns, 0)

    def test_retained_local_return_claims_duplicate_control_once(self) -> None:
        hub = self.harness()
        saved = hub.activate(CLAUDE, provider_session_id=NATIVE_UUID, writer_mode="local")
        sent_before = len(hub.telegram.sent)
        self.assertTrue(hub.send("/return", message_id=101))
        self.assertFalse(hub.send("/return", message_id=101))
        self.assertEqual(len(hub.telegram.sent), sent_before + 1)
        self.assertTrue(hub.service.state.message_already_observed(hub.topic().chat_id, 101))
        self.assertTrue(hub.send("/return", message_id=102))
        self.assertEqual(len(hub.telegram.sent), sent_before + 2)
        self.assertEqual(hub.session(), saved)
        self.assertEqual(hub.service.state.provider_jobs_for_topic(hub.topic().topic_id), ())

    def test_missing_native_session_does_not_suggest_productive_work_will_enable_transfer(
        self,
    ) -> None:
        hub = self.harness()
        saved = hub.activate(CLAUDE, provider_session_id=None)
        self.assertTrue(hub.send("/local"))
        self.assertIn("not supported", hub.last_reply)
        self.assertNotIn("productive turn first", hub.last_reply)
        self.assertEqual(hub.session(), saved)

    def test_retained_local_lease_and_earlier_hold_remain_untouched(self) -> None:
        hub = self.harness()
        saved = hub.activate(CLAUDE, provider_session_id=NATIVE_UUID)
        job, _ = hub.service.state.enqueue_provider_job(
            idempotency_key="example-held-transfer",
            chat_id=hub.topic().chat_id,
            message_id=90,
            topic_id=hub.topic().topic_id,
            agent_id=saved.agent_id,
            session_id=saved.session_id,
            session_generation=saved.generation,
            model=saved.model,
            effort=saved.effort,
            payload_text="Fictional earlier authorized task",
        )
        # Retained/inconsistent state is the target; normal /local cannot create it.
        with hub.service.state._connection:
            hub.service.state._connection.execute(
                "UPDATE agent_sessions SET writer_mode='local' WHERE session_id=?",
                (saved.session_id,),
            )
            hub.service.state._connection.execute(
                "INSERT INTO provider_job_holds (job_id, cause_job_id, held_at) VALUES (?, ?, '2026-01-01T00:00:00+00:00')",
                (job.job_id, job.job_id),
            )
        before = self.retained_snapshot(hub)
        self.assertTrue(hub.send("/return", message_id=101))
        self.assertIn("not supported", hub.last_reply)
        self.assertEqual(self.retained_snapshot(hub), before)

    def test_agent_name_claude_does_not_block_supported_runtime(self) -> None:
        other = replace(CLAUDE, runtime="antigravity")
        hub = self.harness(agent=other)
        hub.activate(other, provider_session_id="example-conversation")
        self.assertTrue(hub.send("/local"))
        self.assertEqual(hub.session().writer_mode, "local")
        self.assertIn("--conversation example-conversation", hub.last_reply)
        self.assertTrue(hub.send("/return"))
        jobs = hub.service.state.provider_jobs_for_topic(hub.topic().topic_id)
        self.assertEqual(len(jobs), 1)
        self.assertIn("Summarize only", jobs[0].payload_text)


class ClaudeHostLocalTransferTests(unittest.TestCase):
    def setUp(self) -> None:
        from hermes_codex_router.claude_permissions_config import parse_claude_file_permissions

        temporary = tempfile.TemporaryDirectory(prefix="example-claude-local-")
        self.addCleanup(temporary.cleanup)
        base = Path(temporary.name)
        hub = HubHarness(base, agents=(CODEX, CLAUDE))
        self.addCleanup(hub.close)
        route = base / "route.environment"
        route.write_text("ANTHROPIC_AUTH_TOKEN=example-secret\n")
        hub.service.config = replace(
            hub.service.config,
            source_path=base / "hub.json",
            claude_file_permissions=parse_claude_file_permissions(
                {
                    "profile": "host",
                    "provider_home": str(base / "sessions"),
                    "route_environment": str(route),
                }
            ),
        )
        hub.activate(CLAUDE, provider_session_id=None)
        self.hub, self.state, self.store = hub, hub.service.state, base / "sessions"
        self.assertTrue(hub.send("First task"))
        self.home = finish_host_turn(self.state, hub.topic(), hub.root, self.store)
        self.saved = hub.session()

    def test_return_refuses_busy_once_then_resumes_exact_session_without_summary(self) -> None:
        hub = self.hub
        self.assertTrue(hub.send("/status"))
        self.assertIn("80.0%", hub.last_reply)
        self.assertTrue(hub.send("/local"))
        self.assertIn("hermes_codex_router.claude_local", hub.last_reply)
        self.assertIn(self.saved.session_id, hub.last_reply)
        self.assertNotIn("example-secret", hub.last_reply)
        local = hub.session()
        self.assertEqual(local.writer_mode, "local")
        before = ClaudeTransferRefusalTests.retained_snapshot(hub)
        with session_writer_lock(self.home):
            self.assertTrue(hub.send("/return", message_id=20))
            self.assertEqual(hub.session(), local)
            self.assertIn("/return", hub.last_reply)
        self.assertFalse(hub.send("/return", message_id=20))
        self.assertEqual(ClaudeTransferRefusalTests.retained_snapshot(hub), before)
        self.assertTrue(hub.send("/status"))
        self.assertNotIn("80.0%", hub.last_reply)
        self.assertTrue(hub.send("/return", message_id=21))
        self.assertEqual(hub.session(), self.saved)
        self.assertEqual(
            ClaudeTransferRefusalTests.retained_snapshot(hub)["provider_jobs"],
            before["provider_jobs"],
        )
        self.assertTrue(hub.send("/local"))
        self.assertFalse(hub.send("/return", message_id=21))
        self.assertEqual(hub.session().writer_mode, "local")
        self.assertTrue(hub.send("/return"))
        self.assertTrue(hub.send("/status"))
        self.assertNotIn("80.0%", hub.last_reply)
        self.assertNotIn("39,000", hub.last_reply)
        self.assertTrue(hub.send("Next task"))
        jobs = self.state.provider_jobs_for_topic(hub.topic().topic_id)
        self.assertEqual(len(jobs), 2)
        self.assertEqual(jobs[-1].provider_session_id, self.home.name)
        self.assertEqual(jobs[-1].payload_text, "Next task")
        self.assertEqual(finish_host_turn(self.state, hub.topic(), hub.root, self.store), self.home)
        self.assertTrue(hub.send("/status"))
        self.assertIn("80.0%", hub.last_reply)

    def test_local_refuses_missing_directory_before_handing_over(self) -> None:
        self.home.rmdir()
        self.assertTrue(self.hub.send("/local"))
        self.assertEqual(self.hub.session(), self.saved)
        self.assertFalse(self.home.exists())
        self.assertNotIn("claude_local", self.hub.last_reply)

    def test_local_rechecks_profile_pin_inside_the_writer_transaction(self) -> None:
        from hermes_codex_router.claude_permissions_journal import session_home_digest

        peer = HubState.open(self.hub.config.state_path, codex_permission_profile=None)
        self.addCleanup(peer.close)
        commit = self.state.set_writer_mode

        def interleave(*args, **kwargs):
            with peer._connection as db:
                db.execute(
                    "UPDATE claude_permission_session_modes SET home_digest=?",
                    (session_home_digest(self.home, "editor"),),
                )
            return commit(*args, **kwargs)

        with patch.object(self.state, "set_writer_mode", side_effect=interleave) as transfer:
            self.assertTrue(self.hub.send("/local"))
            transfer.assert_called_once()
        self.assertEqual(self.hub.session(), self.saved)
        self.assertNotIn("claude_local", self.hub.last_reply)
        self.assertTrue(self.hub.send("/local"))
        self.assertEqual(self.hub.session(), self.saved)

    def test_launcher_rechecks_host_pin_if_configuration_changed_since_local(self) -> None:
        from hermes_codex_router import claude_local

        self.assertTrue(self.hub.send("/local"))
        config = self.hub.service.config
        base = self.store.parent
        route = base / "route.environment"
        route.write_text("ANTHROPIC_BASE_URL=http://127.0.0.1:8317\nANTHROPIC_AUTH_TOKEN=example\n")
        route.chmod(0o600)
        cli = base / "release" / "bin" / "claude"
        cli.parent.mkdir(parents=True)
        cli.touch(mode=0o700)
        with self.state._connection as db:
            db.execute("DELETE FROM claude_permission_session_modes")
        with (
            patch("hermes_codex_router.hub_config.load_hub_config", return_value=config),
            patch.object(claude_local.sys, "prefix", str(base / "release" / "venv")),
            patch.object(claude_local.os, "chdir"),
            patch.object(claude_local.os, "execve") as execute,
            patch.object(claude_local, "prepare_interactive_session") as prepare,
            patch.object(claude_local, "_fail", return_value=1) as refused,
        ):
            self.assertEqual(
                claude_local.main(["--config", str(config.source_path), self.saved.session_id]), 1
            )
            execute.assert_not_called()
            prepare.assert_not_called()
            self.assertIn("ClaudeTransferMismatch", refused.call_args.args[0])
        with session_writer_lock(self.home):
            pass

    def test_local_refuses_missing_provenance_or_busy_directory(self) -> None:
        with session_writer_lock(self.home):
            self.assertTrue(self.hub.send("/local"))
            self.assertEqual(self.hub.session(), self.saved)
        with self.state._connection as db:
            db.execute("DELETE FROM provider_execution_checkpoints")
        self.assertTrue(self.hub.send("/local"))
        self.assertEqual(self.hub.session(), self.saved)

    def test_reopen_keeps_receipt_and_context_boundary(self) -> None:
        hub = self.hub
        self.assertTrue(hub.send("/local"))
        self.assertTrue(hub.send("/return", message_id=42))
        config = hub.service.config
        hub.close()
        hub = HubHarness(self.store.parent, agents=(CODEX, CLAUDE))
        self.addCleanup(hub.close)
        hub.service.config = config
        self.assertTrue(hub.send("/status", message_id=43))
        self.assertNotIn("80.0%", hub.last_reply)
        self.assertTrue(hub.send("/local"))
        self.assertFalse(hub.send("/return", message_id=42))
        self.assertEqual(hub.session().writer_mode, "local")
        self.assertTrue(hub.send("/return"))
        self.assertEqual(hub.session(), self.saved)

    def test_different_checkpoint_root_cannot_pass_the_snapshot(self) -> None:
        hub = self.hub
        self.assertTrue(hub.send("/local"))
        with self.state._connection as db:
            db.execute(
                "UPDATE provider_execution_checkpoints SET project_root='/home/example/elsewhere'"
            )
        self.assertTrue(hub.send("/return"))
        self.assertEqual(hub.session().writer_mode, "local")

    def test_lock_covers_transaction_and_changed_generation_cannot_return(self) -> None:
        from hermes_codex_router.claude_local import ClaudeSessionBusy

        self.assertTrue(self.hub.send("/local"))
        peer = HubState.open(self.hub.config.state_path, codex_permission_profile=None)
        self.addCleanup(peer.close)
        commit = self.state.return_local_writer

        def interleave(**kwargs):
            with self.assertRaises(ClaudeSessionBusy), session_writer_lock(self.home):
                self.fail("return did not exclude another writer")
            with peer._connection as db:
                db.execute(
                    "UPDATE agent_sessions SET generation=generation+1 WHERE session_id=?",
                    (self.saved.session_id,),
                )
            return commit(**kwargs)

        with patch.object(self.state, "return_local_writer", side_effect=interleave) as returned:
            self.assertTrue(self.hub.send("/return"))
            returned.assert_called_once()
        self.assertEqual(self.hub.session().writer_mode, "local")
        self.assertEqual(len(self.state.provider_jobs_for_topic(self.saved.topic_id)), 1)
        with session_writer_lock(self.home):
            pass

    def test_missing_or_different_host_directory_keeps_ownership_even_inline(self) -> None:
        hub = self.hub
        self.assertTrue(hub.send("/local"))
        hub.with_config(dispatch_mode="inline")
        local = hub.session()
        self.home.rename(self.home.with_name("moved"))
        self.assertTrue(hub.send("/return"))
        self.assertFalse(self.home.exists())
        self.assertIn("каталог", hub.last_reply)
        self.assertEqual(hub.session(), local)
        other = self.store.with_name("other")
        other.mkdir(mode=0o700)
        (other / self.home.name).mkdir(mode=0o700)
        permissions = hub.service.config.claude_file_permissions
        assert permissions
        hub.with_config(claude_file_permissions=replace(permissions, provider_home=other))
        self.assertTrue(hub.send("/return"))
        self.assertEqual(hub.session(), local)

    def test_held_follower_stays_paused_and_does_not_consume_the_return(self) -> None:
        hub = self.hub
        self.assertTrue(hub.send("Earlier task"))
        prior, pending = self.state.provider_jobs_for_topic(self.saved.topic_id)
        with self.state._connection as db:
            db.execute(
                "UPDATE agent_sessions SET writer_mode='local' WHERE session_id=?",
                (self.saved.session_id,),
            )
        self.assertTrue(hub.send("/return"))
        self.assertEqual(hub.session().writer_mode, "local")
        with self.state._connection as db:
            db.execute(
                "INSERT INTO provider_job_holds(job_id,cause_job_id,held_at) VALUES(?,?,?)",
                (pending.job_id, prior.job_id, "2026-01-01T00:00:00+00:00"),
            )
        self.assertTrue(hub.send("/return"))
        self.assertEqual(hub.session(), self.saved)
        self.assertEqual(self.state.held_provider_job_count(self.saved.topic_id), 1)
        self.assertIsNone(self.state.lease_provider_job("claude", "worker"))
