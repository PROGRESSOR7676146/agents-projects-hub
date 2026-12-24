"""Claude-specific evidence for the shared immutable preparation retry ticket."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from .claude_permission_binding import (
    claude_session_root_matches,
    session_home_digest,
    text_session_store,
)

if TYPE_CHECKING:
    from .hub_config import HubConfig
    from .state import HubState

REFUSED = "claude_launch_temporarily_refused"
BINDING_REFUSED = "claude_retry_binding_refused"
PREFIX = "cr:"
NOTICE = (
    "Claude не запущен из-за временного сбоя. Текст задания сохранён.\n"
    "Можно один раз повторить его в той же сессии. Автоповтора не будет."
)


@dataclass(frozen=True, slots=True)
class ClaudeRetryBinding:
    canonical_root: Path
    config: HubConfig


def has_claude_evidence(db: sqlite3.Connection, job_id: str) -> bool:
    # A reserved stream input and a closed permission host precede spawn.
    # An observed process, native receipt, tool request or linked input does not.
    return (
        db.execute(
            """SELECT 1 WHERE EXISTS (SELECT 1 FROM claude_activity_observations WHERE job_id=?)
        OR EXISTS (SELECT 1 FROM claude_permission_launches l
                   JOIN claude_permission_requests r USING(launch_epoch) WHERE l.job_id=?)
        OR EXISTS (SELECT 1 FROM claude_input_children WHERE parent_job_id=? OR child_job_id=?)
        OR EXISTS (SELECT 1 FROM claude_input_runs WHERE parent_job_id=?
                   AND (initial_receipt_terminal IS NOT NULL OR terminal_count<>0
                        OR completion_validated<>0))
        OR EXISTS (SELECT 1 FROM provider_progress_deliveries WHERE job_id=?)""",
            (job_id,) * 6,
        ).fetchone()
        is not None
    )


def _digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, separators=(",", ":")).encode()).hexdigest()


def retry_route(
    state: HubState, source: str, root: Path, config: HubConfig, *, controller: bool = False
) -> str | None:
    """Bind configuration and native store. Only the worker has the CPA environment."""
    db = state._connection
    job = state.get_provider_job(source)
    session = state.get_session(job.session_id)
    topic = state.get_topic(job.topic_id)
    native = session.provider_session_id
    agent = config.require_agent(job.agent_id)
    bot = config.hub_bot.telegram_user_id if config.hub_bot else None
    if (
        agent.runtime != "claude"
        or not bot
        or job.chat_id >= 0
        or config.queue_runtime != "external"
        or config.outbox_runtime != "external"
        or job.agent_id not in config.external_worker_agent_ids
        or not native
        or job.provider_session_id not in (None, native)
        or job.idempotency_key != f"telegram:{job.chat_id}:{job.message_id}"
        or job.handoff_id is not None
        or job.chat_id != topic.chat_id
        or topic.active_agent_id != job.agent_id
        or not claude_session_root_matches(db, session, str(root))
        or session.status != "active"
        or has_claude_evidence(db, source)
    ):
        return None
    checkpoint = db.execute(
        """SELECT c.provider_thread_id,c.project_root,m.mode,m.home_digest,l.status
           FROM provider_execution_checkpoints c JOIN claude_permission_session_modes m
           ON m.provider_session_id=c.provider_thread_id
           LEFT JOIN claude_permission_launches l ON l.job_id=c.job_id
           WHERE c.job_id=? AND c.claude_material_notice IS NULL AND c.codex_permission_profile IS NULL""",
        (source,),
    ).fetchone()
    if checkpoint is None:
        return None
    settings = config.claude_file_permissions
    profile = settings.profile if settings else "editor"
    home = settings.provider_home / native if settings else text_session_store(root)
    try:
        # The Controller has its own HOME. Match the worker's persisted store
        # pin to the immutable ticket there, then check the live store at dispatch.
        home_pin = (
            checkpoint["home_digest"]
            if controller and not settings
            else session_home_digest(home, profile)
        )
        project = config.project_for_chat(job.chat_id)
    except (OSError, RuntimeError, KeyError):
        return None
    if (
        project.project_id != topic.project_id
        or tuple(checkpoint)
        != (
            native,
            str(root),
            "file_tools" if settings else "text_only",
            home_pin,
            "closed" if settings else None,
        )
        or db.execute(
            """SELECT 1 FROM provider_jobs later
               WHERE later.session_id=? AND later.topic_sequence>? AND later.provider_started_at IS NOT NULL
               AND NOT EXISTS (SELECT 1 FROM provider_preexecution_retries r
                               WHERE r.source_job_id=? AND r.child_job_id=later.job_id)""",
            (job.session_id, job.topic_sequence, source),
        ).fetchone()
    ):
        return None
    # The shared ticket's model_provider column contains a namespaced route pin.
    # No token, credential digest or API response enters it.
    selector = dict(agent.subscription_token_by_project).get(topic.project_id)
    common = _digest(
        [
            bot,
            job.agent_id,
            job.chat_id,
            topic.thread_id,
            job.topic_id,
            job.topic_sequence,
            job.message_id,
            job.provider_session_id,
            agent.auth_route,
            selector,
            profile,
            home_pin,
            str(settings.route_environment) if settings else None,
            config.claude_stream_input,
        ]
    )
    prefix = "claude:v1:" + common + ":"
    if controller:
        return prefix
    endpoint = os.environ.get("ANTHROPIC_BASE_URL") if agent.auth_route == "cpa" else "subscription"
    return prefix + _digest([endpoint, agent.executable]) if endpoint else None
