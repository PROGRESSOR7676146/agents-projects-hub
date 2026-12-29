"""One worker thread owns admission, input receipts and the SQLite connection."""

from __future__ import annotations

import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from .acp_dialogue import Target, require, supported
from .antigravity_model import exact_route_id
from .codex_control_predicates import control_owner_for_topic
from .delivery_hold_predicates import job_blocks_topic_fifo
from .hub_config import AgentDefinition, HubConfig
from .state import HubState
from .state_errors import StateError
from .state_provider_jobs import ProviderJobRecord
from .stop_coverage import pending_stop_for_job
from .telegram_turn_provenance import TelegramTurnProvenance


class AcpQueue:
    def __init__(
        self,
        config: HubConfig,
        state: HubState,
        agent: AgentDefinition,
        job: ProviderJobRecord,
        token: str,
        root: Path,
    ):
        self.config, self.state, self.agent = config, state, agent
        self.job, self.token, self.root = job, token, root
        self.target: Target | None = None
        self.pending: tuple[str, str] | None = None
        self.renew_at = 0.0
        self.turn = "acp-" + uuid.uuid4().hex

    def bind_route(
        self, model: str | None, effort: str | None, served: frozenset[str] | None
    ) -> None:
        """Pin the same snapshot used by the launch preflight, before starting agy."""
        require(self.target is None and (model, effort) == (self.job.model, self.job.effort))
        assert model and effort
        exact = exact_route_id(model, effort, served) if served is not None else None
        self.target = Target(model, effort, exact or model)

    def claim(self, session: str) -> str | None:
        from .worker_execution import (
            resolve_external_worker_target,
            revalidate_worker_execution_root,
        )

        db, job = self.state._connection, self.job
        if (
            self.pending
            or not db.execute(
                "SELECT 1 FROM provider_jobs WHERE topic_id=? AND status='queued' LIMIT 1",
                (job.topic_id,),
            ).fetchone()
        ):
            return None
        target = resolve_external_worker_target(self.config, self.state, job)
        if Path(revalidate_worker_execution_root(self.state, target).project.root) != self.root:
            raise StateError("ACP execution root changed")
        with self.state._immediate_transaction():
            now = datetime.now(timezone.utc)
            parent = live_parent(self.state, job.job_id, self.token, session, now)
            if not parent:
                return None
            child = db.execute(
                f"""SELECT * FROM provider_jobs c WHERE topic_id=? AND topic_sequence>?
                    AND {job_blocks_topic_fifo("c")} ORDER BY topic_sequence LIMIT 1""",
                (job.topic_id, job.topic_sequence),
            ).fetchone()
            if child is None:
                return None
            key, text = child["job_id"], child["payload_text"]
            provenance = TelegramTurnProvenance(db)
            if (
                child["status"] != "queued"
                or not child["idempotency_key"].startswith("telegram:")
                or any(
                    child[f] != parent[f]
                    for f in (
                        "chat_id",
                        "agent_id",
                        "session_id",
                        "session_generation",
                        "model",
                        "effort",
                        "codex_permission_profile",
                    )
                )
                or child["provider_session_id"] not in (None, session)
                or child["context_watermark"] is not None
                or child["handoff_id"] is not None
                or child["attempt_count"] >= child["max_attempts"]
                or (child["next_attempt_at"] and child["next_attempt_at"] > now.isoformat())
                or not text.strip()
                or text.lstrip().startswith("/")
                or len(text) > 4096
                or pending_stop_for_job(db, key) is not None
                or provenance.identity(key) != provenance.identity(job.job_id)
                or db.execute(
                    """SELECT 1 FROM provider_job_holds WHERE job_id=? AND decision='pending'
                        UNION ALL SELECT 1 FROM incoming_materials WHERE job_id=?
                        UNION ALL SELECT 1 FROM provider_preexecution_retries WHERE child_job_id=?""",
                    (key, key, key),
                ).fetchone()
            ):
                return None
            token = str(uuid.uuid4())
            db.execute(
                """UPDATE provider_jobs SET status='executing',attempt_count=attempt_count+1,
                lease_owner=?, lease_token=?, lease_expires_at=?, provider_started_at=?,
                updated_at=?,next_attempt_at=NULL WHERE job_id=?""",
                (
                    parent["lease_owner"],
                    token,
                    parent["lease_expires_at"],
                    now.isoformat(),
                    now.isoformat(),
                    key,
                ),
            )
            self.state.queue_visibility.executing_in_transaction(key, now=now)
        self.pending = (key, token)
        self.renew_at = 0
        return text

    def stopping(self, session: str) -> bool:
        job_id = self.job.job_id
        return (
            pending_stop_for_job(self.state._connection, job_id) is not None
            and _owned_parent(self.state, job_id, self.token, session, datetime.now(timezone.utc))
            is not None
        )

    def tick(self) -> None:
        if self.pending and time.monotonic() >= self.renew_at:
            self.state.heartbeat_provider_job(*self.pending)
            self.renew_at = time.monotonic() + 10

    def receipt(self) -> None:
        if not self.pending:
            raise StateError("unexpected ACP receipt")
        self.state.complete_steered_job(
            *self.pending,
            parent_job_id=self.job.job_id,
            provider_turn_id=self.turn,
            parent_lease_token=self.token,
        )
        self.pending = None

    def close(self) -> None:
        if self.pending:
            self.state.mark_provider_job_indeterminate(
                *self.pending, error_code="acp_input_unconfirmed"
            )
            self.pending = None


def for_turn(
    config: HubConfig,
    state: HubState,
    agent: AgentDefinition,
    job: ProviderJobRecord,
    token: str,
    root: Path,
) -> AcpQueue | None:
    if (
        agent.runtime != "antigravity"
        or not agent.acp_route_environment
        or not supported(job.model, job.effort)
        or not job.idempotency_key.startswith("telegram:")
        or job.context_watermark is not None
        or job.handoff_id is not None
        or state._connection.execute(
            "SELECT 1 FROM incoming_materials WHERE job_id=?", (job.job_id,)
        ).fetchone()
    ):
        return None
    return AcpQueue(config, state, agent, job, token, root)


def live_parent(state: HubState, job_id: str, token: str, session: str, now: datetime):
    parent = _owned_parent(state, job_id, token, session, now)
    if parent is None or pending_stop_for_job(state._connection, job_id) is not None:
        return None
    return parent


def _owned_parent(state: HubState, job_id: str, token: str, session: str, now: datetime):
    db = state._connection
    parent = db.execute(
        """SELECT j.* FROM provider_jobs j JOIN agent_sessions s ON j.session_id=s.session_id
                   JOIN topics t ON t.topic_id=j.topic_id
                   WHERE j.job_id=? AND j.status='executing' AND j.lease_token=? AND j.lease_expires_at>?
                     AND s.writer_mode='telegram' AND s.status!='archived' AND s.generation=j.session_generation
                     AND s.model=j.model AND s.effort=j.effort AND t.chat_id=j.chat_id
                     AND (s.provider_session_id IS NULL OR s.provider_session_id=?)
                     AND (j.provider_session_id IS NULL OR j.provider_session_id=?)""",
        (job_id, token, now.isoformat(), session, session),
    ).fetchone()
    if (
        not parent
        or getattr(state.active_session(parent["topic_id"]), "session_id", None)
        != parent["session_id"]
        or control_owner_for_topic(db, parent["topic_id"]) is not None
    ):
        return None
    return parent
