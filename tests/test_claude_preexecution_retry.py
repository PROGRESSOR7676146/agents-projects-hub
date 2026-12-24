"""One delivered owner control, from the owned launch boundary through the queue."""

from __future__ import annotations

import errno
import os
import subprocess
import unittest
from dataclasses import replace
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch

from hermes_codex_router.external_runtime import ExternalCliAdapter
from hermes_codex_router.final_delivery import deliver_final_part
from hermes_codex_router.hub_config import HubTelegramBot
from hermes_codex_router.owner_decision_callback import handle_owner_decision_callback
from hermes_codex_router.telegram import TopicCallback
from tests import test_claude_native_worker as native
from tests.test_uncertain_decision import FakeBot, FakeTelegram


class ClaudeRetryTests(unittest.TestCase):
    def setUp(self) -> None:
        fixture = self.fixture = native.ClaudeNativeWorkerTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.config = fixture.fixture.config = replace(
            fixture.fixture.config,
            hub_bot=HubTelegramBot("example_hub_bot", fixture.root / "unused", 777000),
        )
        environment = patch.dict(
            os.environ,
            {"ANTHROPIC_BASE_URL": "http://127.0.0.1:8317", "ANTHROPIC_AUTH_TOKEN": "example"},
            clear=True,
        )
        environment.start()
        self.addCleanup(environment.stop)
        self.source = fixture.enqueue(1)
        self.adapter = ExternalCliAdapter("claude", executable="example-claude")
        self.worker = fixture.worker(cast(Any, self.adapter))
        self.state = self.worker.state
        self.db = self.state._connection
        self.telegram = FakeTelegram()
        self.service = SimpleNamespace(
            config=self.config,
            state=self.state,
            telegram=self.telegram,
            registry=fixture.fixture.registry,
            ingress_identity="hub",
        )

    def spawn_failure(self, code: int = errno.EAGAIN) -> None:
        original = subprocess.Popen
        calls = []

        def refuse(argv: Any, *args: Any, **kwargs: Any) -> Any:
            if "example-claude" in argv:
                calls.append(argv)
                raise OSError(code, "private diagnostic")
            return original(argv, *args, **kwargs)

        with (
            patch.object(
                self.adapter._claude_capabilities, "require", return_value="example-claude"
            ),
            patch("subprocess.Popen", side_effect=refuse),
        ):
            self.worker.run_cycle()
            self.assertEqual(len(calls), 1)

    def deliver(self) -> TopicCallback:
        hub = FakeBot(800)
        provider = FakeBot(100)
        outbox = self.state.lease_telegram_outbox("claude", "sender")
        assert outbox is not None
        result = deliver_final_part(
            self.state.delivery, provider, outbox, state_path=self.fixture.path, choice_telegram=hub
        )
        self.assertTrue(result.receipt_committed, result.error)
        self.assertEqual(len(hub.sent), 1)
        self.assertNotIn("private diagnostic", hub.sent[0][0])
        button = cast(Any, hub.sent[0][1])["inline_keyboard"][0][0]
        self.assertIn("Повторить", button["text"])
        return TopicCallback(
            "press",
            801,
            outbox.chat_id,
            outbox.thread_id,
            42,
            button["callback_data"],
            message_sender_id=777000,
        )

    def press(self, callback: TopicCallback) -> str:
        handle_owner_decision_callback(self.service, callback)
        return self.telegram.answers[-1]

    def count(self, table: str = "provider_preexecution_retry_tickets") -> int:
        return int(self.db.execute("SELECT count(*) FROM " + table).fetchone()[0])

    def test_one_press_repeats_saved_text_once_with_same_new_native_id(self) -> None:
        self.spawn_failure()
        self.assertEqual(self.count(), 1)
        self.assertFalse(self.worker.run_cycle())
        button = self.deliver()
        self.assertIn("поставлено в очередь", self.press(button))
        self.assertIn("уже", self.press(replace(button, callback_id="again")))
        self.assertEqual(self.count("provider_jobs"), 2)
        child = self.db.execute(
            "SELECT child_job_id FROM provider_preexecution_retries"
        ).fetchone()[0]
        job = self.state.get_provider_job(child)
        self.assertEqual(job.payload_text, "durable task")
        self.assertEqual(job.max_attempts, 1)
        adapter = native.ObservingClaudeAdapter(self.fixture.path)
        self.worker.adapter = cast(Any, adapter)
        self.worker.run_cycle()
        self.assertEqual(len(adapter.calls), 1)
        self.assertEqual(adapter.calls[0]["new_session_id"], job.provider_session_id)
        self.assertEqual(self.state.get_provider_job(child).status, "result_ready")
        self.assertEqual(self.state.get_provider_job(self.source).status, "failed")

    def test_permanent_os_error_and_generic_preexecution_label_do_not_qualify(self) -> None:
        self.spawn_failure(errno.EACCES)
        self.assertEqual(self.count(), 0)
        self.assertEqual(self.state.get_provider_job(self.source).error_class, "pre_execution")

    def visible(self) -> None:
        with self.db:
            self.db.execute(
                """INSERT INTO provider_visible_items
               (job_id,item_id,phase,visible_text,created_at)
               SELECT job_id,'item','commentary','Already started',created_at
               FROM provider_jobs WHERE job_id=?""",
                (self.source,),
            )

    def child_id(self) -> str:
        return str(
            self.db.execute("SELECT child_job_id FROM provider_preexecution_retries").fetchone()[0]
        )

    def assert_refused_before_call(self) -> None:
        adapter = native.ObservingClaudeAdapter(self.fixture.path)
        self.worker.adapter = cast(Any, adapter)
        self.worker.run_cycle()
        self.assertFalse(adapter.calls)
        self.assertEqual(self.state.get_provider_job(self.child_id()).status, "failed")
        self.assertEqual(self.count(), 1)

    def test_wrong_owner_bot_receipt_topic_or_job_cannot_consume(self) -> None:
        self.spawn_failure()
        button = self.deliver()
        for changed in (
            replace(button, sender_id=123),
            replace(button, message_sender_id=None),
            replace(button, message_sender_id=123),
            replace(button, message_id=802),
            replace(button, chat_id=42),
            replace(button, thread_id=78),
            replace(button, data=button.data[:-1]),
        ):
            self.press(changed)
            self.assertEqual(self.count("provider_jobs"), 1)
        self.assertIn("поставлено в очередь", self.press(button))

    def test_repeat_failure_cannot_offer_grandchild(self) -> None:
        self.spawn_failure()
        button = self.deliver()
        self.press(button)
        self.spawn_failure(errno.EMFILE)
        self.assertEqual(self.state.get_provider_job(self.child_id()).status, "failed")
        self.assertEqual(self.count(), 1)
        self.assertIn("уже", self.press(button))
        self.assertFalse(self.worker.run_cycle())

    def test_help_timeout_with_cleanup_but_no_launch_is_eligible(self) -> None:
        from hermes_codex_router.claude_cli_capabilities import ClaudeHelpTimeout

        with patch.object(
            self.adapter._claude_capabilities, "require", side_effect=ClaudeHelpTimeout()
        ):
            self.worker.run_cycle()
        self.assertEqual(self.count(), 1)

    def test_cleanup_failure_remains_uncertain(self) -> None:
        from hermes_codex_router.claude_cli_capabilities import ClaudeCliCleanupError

        with patch.object(
            self.adapter._claude_capabilities, "require", side_effect=ClaudeCliCleanupError()
        ):
            self.worker.run_cycle()
        self.assertEqual(self.count(), 0)
        self.assertEqual(self.state.get_provider_job(self.source).status, "indeterminate")

    def test_code_alone_is_not_launch_proof(self) -> None:
        from hermes_codex_router.claude_retry import REFUSED
        from hermes_codex_router.external_runtime import ProviderUnavailableError

        with patch.object(
            self.adapter, "run_turn", side_effect=ProviderUnavailableError(REFUSED, "refused")
        ):
            self.worker.run_cycle()
        self.assertEqual(self.count(), 0)
        self.assertEqual(self.state.get_provider_job(self.source).error_class, "pre_execution")

    def test_visible_text_overrides_preexecution_class_and_blocks_root(self) -> None:
        from hermes_codex_router.external_runtime import ProviderUnavailableError
        from hermes_codex_router.root_blockers import persistent_root_blocker

        def contradict(**kwargs: Any) -> None:
            self.visible()
            raise ProviderUnavailableError("claude_cli_unavailable", "refused")

        with patch.object(self.adapter, "run_turn", side_effect=contradict):
            self.worker.run_cycle()
        job = self.state.get_provider_job(self.source)
        self.assertEqual(job.status, "indeterminate")
        self.assertIsNotNone(persistent_root_blocker(self.db, topic_id=job.topic_id))
        self.assertEqual(self.count(), 0)

    def test_observed_process_overrides_typed_failure(self) -> None:
        from hermes_codex_router.external_runtime import ClaudeLaunchRefused

        def contradict(**kwargs: Any) -> None:
            kwargs["on_claude_process_started"]()
            raise ClaudeLaunchRefused()

        with patch.object(self.adapter, "run_turn", side_effect=contradict):
            self.worker.run_cycle()
        self.assertEqual(self.count("claude_activity_observations"), 1)
        self.assertEqual(self.count(), 0)
        self.assertEqual(self.state.get_provider_job(self.source).status, "indeterminate")

    def test_route_and_evidence_rechecked_at_press(self) -> None:
        self.spawn_failure()
        button = self.deliver()
        self.service.config = replace(
            self.config, agents=(replace(self.config.agents[0], auth_route="subscription"),)
        )
        self.assertIn("недоступен", self.press(button))
        self.service.config = self.config
        self.visible()
        self.assertIn("недоступен", self.press(button))
        self.assertEqual(self.count("provider_jobs"), 1)

    def test_queued_retry_loses_authority_on_visible_item(self) -> None:
        self.spawn_failure()
        self.press(self.deliver())
        self.visible()
        self.assert_refused_before_call()

    def test_queued_retry_loses_authority_on_endpoint_change(self) -> None:
        self.spawn_failure()
        self.press(self.deliver())
        os.environ["ANTHROPIC_BASE_URL"] = "http://127.0.0.1:8000"
        self.assert_refused_before_call()

    def test_missing_checkpoint_or_changed_store_at_press(self) -> None:
        self.spawn_failure()
        button = self.deliver()
        original = self.db.execute(
            "SELECT home_digest FROM claude_permission_session_modes"
        ).fetchone()[0]
        with self.db:
            self.db.execute("UPDATE claude_permission_session_modes SET home_digest=?", ("a" * 64,))
        self.assertIn("недоступен", self.press(button))
        with self.db:
            self.db.execute("UPDATE claude_permission_session_modes SET home_digest=?", (original,))
            self.db.execute(
                "DELETE FROM provider_execution_checkpoints WHERE job_id=?", (self.source,)
            )
        self.assertIn("недоступен", self.press(button))
        self.assertEqual(self.count("provider_jobs"), 1)

    def test_resume_remains_resume_and_duplicate_after_restart_is_inert(self) -> None:
        adapter = native.ObservingClaudeAdapter(self.fixture.path)
        self.worker.adapter = cast(Any, adapter)
        self.worker.run_cycle()
        first = adapter.calls[0]["new_session_id"]
        notice = self.state.lease_telegram_outbox("claude", "sender")
        assert notice is not None
        self.assertTrue(
            deliver_final_part(
                self.state.delivery, FakeBot(600), notice, state_path=self.fixture.path
            ).receipt_committed
        )
        self.source = self.fixture.enqueue(2)
        self.worker.adapter = self.adapter
        self.spawn_failure()
        button = self.deliver()
        self.assertIn("поставлено в очередь", self.press(button))
        from hermes_codex_router.state import HubState

        reopened = HubState.open(self.fixture.path, codex_permission_profile=None)
        self.addCleanup(reopened.close)
        self.service.state = reopened
        self.assertIn("уже", self.press(button))
        self.worker.adapter = cast(Any, adapter)
        self.worker.run_cycle()
        self.assertEqual(len(adapter.calls), 2)
        self.assertEqual(adapter.calls[1]["session_id"], first)
        self.assertIsNone(adapter.calls[1]["new_session_id"])

    def test_host_stream_preparation_is_not_a_receipt_and_retry_takes_no_correction(self) -> None:
        from pathlib import Path

        from hermes_codex_router.claude_cli_capabilities import ClaudeHelpTimeout
        from hermes_codex_router.claude_permissions_config import parse_claude_file_permissions

        home = self.fixture.root.parent / "sessions"
        home.mkdir(mode=0o700)
        agent = replace(self.config.agents[0], executable=str(Path("/usr/bin/true")))
        self.worker.config = replace(
            self.config,
            agents=(agent,),
            claude_stream_input=True,
            claude_file_permissions=parse_claude_file_permissions(
                {"profile": "host", "provider_home": str(home)}
            ),
        )
        self.worker.agent = agent
        self.service.config = replace(self.worker.config, agents=self.config.agents)
        with patch.object(
            self.adapter._claude_capabilities, "require", side_effect=ClaudeHelpTimeout()
        ):
            self.worker.run_cycle()
        self.assertEqual(self.count("claude_input_runs"), 1)
        self.assertEqual(self.count(), 1)
        button = self.deliver()
        self.assertIn("поставлено в очередь", self.press(button))
        adapter = native.ObservingClaudeAdapter(self.fixture.path)
        self.worker.adapter = cast(Any, adapter)
        self.worker.run_cycle()
        self.assertEqual(len(adapter.calls), 1)
        self.assertIsNone(adapter.calls[0]["claude_corrections"])
        self.assertEqual(self.count("claude_permission_launches"), 2)

    def test_real_help_timeout_reaped_then_one_native_process_receives_saved_text(self) -> None:
        import sys

        from tests.test_claude_cli_capabilities import HELP

        child = self.fixture.root / "example-claude"
        log = self.fixture.root / "invocations"
        child.write_text(f"""#!{sys.executable}
import time
time.sleep(30)
""")
        child.chmod(0o700)
        self.adapter.executable = str(child)
        with patch("hermes_codex_router.claude_cli_capabilities._PROBE_TIMEOUT_SECONDS", 0.15):
            self.worker.run_cycle()
        self.assertEqual(self.count(), 1)
        self.assertFalse(log.exists())
        child.write_text(f"""#!{sys.executable}
import sys,json
if sys.argv[1:] == ['--help']:
    print({HELP!r})
    sys.exit(0)
native = sys.argv[sys.argv.index('--session-id')+1]
assert 'durable task' in ' '.join(sys.argv)
with open({str(log)!r},'a') as f:
    print(native,file=f)
print(json.dumps(dict(type='result',subtype='success',is_error=False,session_id=native,result='Done')))
""")
        button = self.deliver()
        self.assertIn("поставлено в очередь", self.press(button))
        self.assertIn("уже", self.press(button))
        self.worker.run_cycle()
        job = self.state.get_provider_job(self.child_id())
        self.assertEqual(job.status, "result_ready")
        self.assertEqual(log.read_text().splitlines(), [job.provider_session_id])

    def test_earlier_queued_input_does_not_get_overtaken_or_change_retry_context(self) -> None:
        self.spawn_failure()
        button = self.deliver()
        earlier = self.fixture.enqueue(2)
        self.assertIn("поставлено в очередь", self.press(button))
        adapter = native.ObservingClaudeAdapter(self.fixture.path)
        self.worker.adapter = cast(Any, adapter)
        self.worker.run_cycle()
        self.assertEqual(self.state.get_provider_job(earlier).status, "result_ready")
        notice = self.state.lease_telegram_outbox("claude", "sender")
        assert notice is not None
        self.assertTrue(
            deliver_final_part(
                self.state.delivery, FakeBot(900), notice, state_path=self.fixture.path
            ).receipt_committed
        )
        self.assert_refused_before_call()

    def test_worker_rechecks_after_session_preparation(self) -> None:
        self.spawn_failure()
        self.press(self.deliver())
        from hermes_codex_router import external_worker

        prepare = external_worker.prepare_claude_execution

        def changed(*args: Any) -> Any:
            result = prepare(*args)
            self.visible()
            return result

        with patch.object(external_worker, "prepare_claude_execution", side_effect=changed):
            self.assert_refused_before_call()

    def test_material_membership_after_notice_blocks_even_if_unavailable(self) -> None:
        from hermes_codex_router.incoming_materials import IncomingMaterialDraft

        self.spawn_failure()
        button = self.deliver()
        job = self.state.get_provider_job(self.source)
        draft = IncomingMaterialDraft(
            1,
            None,
            "document",
            None,
            None,
            "example.txt",
            None,
            None,
            None,
            None,
            None,
            "unavailable",
            "unavailable",
            "Example unavailable",
        )
        with self.state._immediate_transaction():
            self.state._insert_incoming_materials(
                job_id=self.source,
                topic_id=job.topic_id,
                chat_id=job.chat_id,
                message_id=job.message_id,
                agent_id=job.agent_id,
                session_id=job.session_id,
                session_generation=job.session_generation,
                materials=(draft,),
                timestamp=job.created_at,
            )
        self.assertIn("недоступен", self.press(button))
        self.assertEqual(self.count("provider_jobs"), 1)

    def test_failed_child_commit_rolls_back_control_and_allows_next_press(self) -> None:
        import sqlite3

        self.spawn_failure()
        button = self.deliver()
        self.db.execute("""CREATE TEMP TRIGGER fail_control BEFORE INSERT ON provider_preexecution_retry_controls
                           BEGIN SELECT RAISE(ABORT, 'example fault'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.press(button)
        self.assertEqual(self.count("provider_jobs"), 1)
        self.assertEqual(self.count("provider_preexecution_retries"), 0)
        self.db.execute("DROP TRIGGER fail_control")
        self.assertIn("поставлено в очередь", self.press(button))

    def next_after_refusal(self, *, established: bool = False) -> None:
        child = self.state.get_provider_job(self.child_id())
        self.assertEqual(child.error_code, "claude_retry_binding_refused")
        self.fixture.enqueue(3)
        adapter = native.ObservingClaudeAdapter(self.fixture.path)
        self.worker.adapter = cast(Any, adapter)
        self.assertTrue(self.worker.run_cycle())
        self.assertEqual(len(adapter.calls), 1)
        self.assertEqual(
            adapter.calls[0]["session_id" if established else "new_session_id"],
            child.provider_session_id,
        )
        self.assertIsNone(adapter.calls[0]["new_session_id" if established else "session_id"])

    def test_refusal_before_staging_preserves_unstarted_native_id(self) -> None:
        self.spawn_failure()
        self.press(self.deliver())
        with patch.dict(os.environ, {"ANTHROPIC_BASE_URL": "http://127.0.0.1:8000"}):
            self.assert_refused_before_call()
        self.next_after_refusal()

    def test_refusal_after_preparation_preserves_unstarted_native_id(self) -> None:
        from hermes_codex_router import external_worker

        self.spawn_failure()
        self.press(self.deliver())
        prepare = external_worker.prepare_claude_execution

        def changed(*args: Any) -> Any:
            result = prepare(*args)
            os.environ["ANTHROPIC_BASE_URL"] = "http://127.0.0.1:8000"
            return result

        with patch.object(external_worker, "prepare_claude_execution", side_effect=changed):
            self.assert_refused_before_call()
        self.next_after_refusal()

    def test_refusal_after_established_turn_does_not_recreate_session(self) -> None:
        adapter = native.ObservingClaudeAdapter(self.fixture.path)
        self.worker.adapter = cast(Any, adapter)
        self.worker.run_cycle()
        notice = self.state.lease_telegram_outbox("claude", "sender")
        assert notice is not None
        self.assertTrue(
            deliver_final_part(
                self.state.delivery, FakeBot(600), notice, state_path=self.fixture.path
            ).receipt_committed
        )
        self.source = self.fixture.enqueue(2)
        self.worker.adapter = self.adapter
        self.spawn_failure()
        self.press(self.deliver())
        with patch.dict(os.environ, {"ANTHROPIC_BASE_URL": "http://127.0.0.1:8000"}):
            self.assert_refused_before_call()
        self.next_after_refusal(established=True)

    def test_control_environment_is_not_the_worker_store(self) -> None:
        self.spawn_failure()
        button = self.deliver()
        with patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(self.fixture.root / "other")}):
            self.assertIn("поставлено в очередь", self.press(button))
            self.assert_refused_before_call()

    def test_rotated_first_job_cannot_lose_its_private_summary(self) -> None:
        with patch(
            "hermes_codex_router.external_worker.rotation_note",
            return_value="Example rotation summary",
        ):
            self.spawn_failure()
        self.assertEqual(self.count(), 0)

    def test_missing_link_does_not_make_an_uncheckpointed_child_safe_to_recreate(self) -> None:
        self.spawn_failure()
        self.press(self.deliver())
        with patch.dict(os.environ, {"ANTHROPIC_BASE_URL": "http://127.0.0.1:8000"}):
            self.assert_refused_before_call()
        native_id = self.state.get_provider_job(self.child_id()).provider_session_id
        with self.db:
            self.db.execute("DELETE FROM provider_preexecution_retry_controls")
            self.db.execute("DELETE FROM provider_preexecution_retries")
        self.fixture.enqueue(3)
        adapter = native.ObservingClaudeAdapter(self.fixture.path)
        self.worker.adapter = cast(Any, adapter)
        self.worker.run_cycle()
        self.assertEqual(adapter.calls[0]["session_id"], native_id)
        self.assertIsNone(adapter.calls[0]["new_session_id"])
