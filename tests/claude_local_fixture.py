"""A host conversation with a real worker checkpoint and a delivered test result."""

from pathlib import Path

from hermes_codex_router.claude_local import host_session_home
from hermes_codex_router.claude_permissions_journal import ClaudePermissionJournal
from hermes_codex_router.claude_usage import usage_metadata_json
from hermes_codex_router.execution_journal import ExecutionJournal
from hermes_codex_router.state import HubState, TopicRecord


def finish_host_turn(state: HubState, topic: TopicRecord, root: Path, store: Path) -> Path:
    job = state.lease_provider_job("claude", "example-worker")
    assert job and job.lease_token and job.topic_id == topic.topic_id
    token = job.lease_token
    state.mark_provider_job_executing(job.job_id, token)
    native = ExecutionJournal(state).prepare_claude_session(job.job_id, token, root)
    store.mkdir(mode=0o700, exist_ok=True)
    home = host_session_home(store, native.session_id, create=native.is_new)
    ClaudePermissionJournal(state).bind_session_mode(
        job.job_id,
        token,
        native.session_id,
        root,
        mode="file_tools",
        home=home,
        is_new=native.is_new,
        profile="host",
    )
    state.commit_provider_result(
        job.job_id,
        token,
        visible_response="Example",
        sender_agent_id="claude",
        telegram_html="Example",
        provider_session_id=native.session_id,
        safe_metadata_json=usage_metadata_json(
            {"last_context": 39000, "last_output": 1000, "context_window": 200000}
        ),
    )
    with state._connection as db:
        db.execute("UPDATE provider_jobs SET status='completed' WHERE job_id=?", (job.job_id,))
        db.execute("UPDATE telegram_outbox SET status='delivered' WHERE job_id=?", (job.job_id,))
    return home
