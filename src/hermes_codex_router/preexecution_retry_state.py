"""Saved text-only preparation retries with exact notice and execution bindings."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING

from .claude_retry import NOTICE, REFUSED, ClaudeRetryBinding, has_claude_evidence, retry_route
from .codex_retry_policy import PreparationRetryBinding
from .provider_admission_state import ProviderAdmissionState
from .state_errors import StateError

if TYPE_CHECKING:
    from .hub_config import HubConfig
    from .state import HubState, ProviderJobRecord


_UNSAVED_REPLACEMENT_CONTEXT = (
    "Повтор недоступен: при подготовке сменился тред Codex, а снимка контекста нет. "
    "Отправьте задачу заново целиком, с нужным контекстом."
)

# Suffixes appended to a pre-execution failure notice (ADR 0106 copy contract).
RETRY_MATERIALS = "\nВ запросе были вложения: отправьте задачу и вложения заново."
RETRY_ROOT_UNVERIFIED = "\nПовтор недоступен: не удалось проверить папку проекта на компьютере."
RETRY_BINDING_CHANGED = (
    "\nПовтор недоступен: сессия или настройки изменились. Отправьте задачу заново."
)
RETRY_INPUT_MISSING = "\nПовтор недоступен: исходный запрос не сохранён. Отправьте задачу заново."
RETRY_OFFERED = (
    "\nЧтобы повторить в той же сессии, ответьте retry на это сообщение. "
    "Разрешения на инструменты понадобятся заново."
)


class PreparationRetryRefused(StateError):
    """A saved failed request cannot safely become a new invocation."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.public_message = message


class PreexecutionRetryState:
    def __init__(self, state: HubState) -> None:
        self.state = state
        self.connection = state._connection

    def source_for_notice(
        self, *, chat_id: int, thread_id: int, notice_message_id: int
    ) -> str | None:
        row = self.connection.execute(
            """SELECT jobs.job_id FROM telegram_outbox_parts parts
               JOIN telegram_outbox outbox ON outbox.outbox_id=parts.outbox_id
               JOIN provider_jobs jobs ON jobs.job_id=outbox.job_id
               JOIN topics ON topics.topic_id=jobs.topic_id
               WHERE outbox.status='delivered' AND parts.delivered_at IS NOT NULL
                 AND parts.telegram_message_id=? AND outbox.chat_id=?
                 AND outbox.thread_id=? AND topics.thread_id=?
                 AND outbox.sender_agent_id=jobs.agent_id
                 AND jobs.status='failed' AND jobs.error_class='pre_execution'
               LIMIT 1""",
            (notice_message_id, chat_id, thread_id, thread_id),
        ).fetchone()
        return str(row[0]) if row is not None else None

    def has_execution_evidence(self, job_id: str) -> bool:
        return (
            self.connection.execute(
                """SELECT 1 WHERE EXISTS (
                 SELECT 1 FROM provider_execution_checkpoints WHERE job_id=?
                   AND (provider_turn_id IS NOT NULL OR completed_text IS NOT NULL)
               ) OR EXISTS (SELECT 1 FROM provider_visible_items WHERE job_id=?)
                 OR EXISTS (SELECT 1 FROM provider_job_results WHERE job_id=?)
                 OR EXISTS (SELECT 1 FROM task_activity WHERE job_id=?)
                 OR EXISTS (SELECT 1 FROM provider_turn_terminal_evidence WHERE job_id=?)
                 OR EXISTS (SELECT 1 FROM preacceptance_requests requests
                   JOIN preacceptance_scopes scopes ON scopes.scope_id=requests.scope_id
                   WHERE scopes.job_id=?)""",
                (job_id,) * 6,
            ).fetchone()
            is not None
        )

    def has_materials(self, job_id: str) -> bool:
        return (
            self.connection.execute(
                "SELECT 1 FROM incoming_materials WHERE job_id=? LIMIT 1", (job_id,)
            ).fetchone()
            is not None
        )

    def contradicts_refusal(self, job_id: str, runtime: str | None) -> bool:
        return runtime in {"codex", "claude"} and (
            self.has_execution_evidence(job_id)
            or (runtime == "claude" and has_claude_evidence(self.connection, job_id))
        )

    def unstarted_claude_child(self, child: str, native: str, root: str) -> bool:
        """A binding refusal can precede the child's own checkpoint.

        Require its original ticket and matching reservation. This proves
        nothing about unrelated attempts, which the journal checks separately.
        """
        link = self.connection.execute(
            """SELECT r.source_job_id FROM provider_preexecution_retries r
               JOIN provider_preexecution_retry_tickets t USING(source_job_id)
               JOIN provider_jobs j ON j.job_id=r.child_job_id
               JOIN provider_jobs s ON s.job_id=r.source_job_id
               JOIN provider_execution_checkpoints c ON c.job_id=s.job_id
               WHERE j.job_id=? AND j.idempotency_key='preexecution-retry:'||s.job_id
               AND t.expected_thread_id=? AND t.canonical_root=?
               AND j.provider_session_id=t.expected_thread_id
               AND c.provider_thread_id=t.expected_thread_id AND c.project_root=t.canonical_root
               AND s.session_id=t.session_id AND j.session_id=t.session_id
               AND s.session_generation=t.session_generation AND j.session_generation=t.session_generation
               AND s.agent_id=j.agent_id AND s.topic_id=j.topic_id
               AND s.status='failed' AND s.error_class='pre_execution' AND s.error_code=?""",
            (child, native, root, REFUSED),
        ).fetchone()
        return link is not None and not any(
            self.contradicts_refusal(job_id, "claude") for job_id in (child, link[0])
        )

    def failure_notice(
        self,
        row: sqlite3.Row,
        runtime: str | None,
        code: str,
        binding: PreparationRetryBinding | ClaudeRetryBinding | None,
        timestamp: str,
        html: str,
    ) -> str:
        if (
            runtime == "codex"
            and code == "CodexPreparationError"
            and isinstance(binding, PreparationRetryBinding)
        ):
            return html + self.record_ticket_in_transaction(row, binding, timestamp)
        if runtime == "claude" and code == REFUSED and isinstance(binding, ClaudeRetryBinding):
            route = retry_route(self.state, row["job_id"], binding.canonical_root, binding.config)
            if route is not None:
                suffix = self.record_ticket_in_transaction(
                    row,
                    PreparationRetryBinding(binding.canonical_root, route),
                    timestamp,
                    claude=True,
                )
                if suffix == RETRY_OFFERED:
                    return NOTICE
        return html

    def record_ticket_in_transaction(
        self,
        job: sqlite3.Row,
        binding: PreparationRetryBinding,
        timestamp: str,
        *,
        claude: bool = False,
    ) -> str:
        if not self.connection.in_transaction:
            raise StateError("preparation retry ticket requires its failure transaction")
        job_id = str(job["job_id"])
        if self.has_materials(job_id):
            return RETRY_MATERIALS
        session = self.state.get_session(str(job["session_id"]))
        topic = self.state.get_topic(int(job["topic_id"]))
        try:
            root = str(binding.canonical_root.resolve(strict=True))
        except (OSError, RuntimeError):
            return RETRY_ROOT_UNVERIFIED
        checkpoint = self.connection.execute(
            "SELECT * FROM provider_execution_checkpoints WHERE job_id=?", (job_id,)
        ).fetchone()
        if (
            topic.execution_scope not in {"root:" + root, "project:" + topic.project_id}
            or session.topic_id != topic.topic_id
            or session.agent_id != job["agent_id"]
            or session.generation != job["session_generation"]
            or session.status not in {"active", "satellite"}
            or session.writer_mode != "telegram"
            or session.model != job["model"]
            or session.effort != job["effort"]
            or not (
                session.codex_permission_profile
                == job["codex_permission_profile"]
                == (None if claude else self.state.codex_permission_profile)
            )
            or (checkpoint is None and session.provider_session_id != job["provider_session_id"])
            or (
                checkpoint is not None
                and (
                    checkpoint["project_root"] != root
                    or checkpoint["provider_thread_id"] != session.provider_session_id
                    or checkpoint["codex_permission_profile"] != job["codex_permission_profile"]
                )
            )
        ):
            return RETRY_BINDING_CHANGED
        context_refusal = self._context_refusal(job_id, session.provider_session_id)
        if context_refusal is not None:
            return "\n" + context_refusal
        inputs = self._inputs(job_id)
        if inputs == "[]":
            return RETRY_INPUT_MISSING
        self.connection.execute(
            """INSERT INTO provider_preexecution_retry_tickets
               (source_job_id,project_id,canonical_root,session_id,session_generation,
                expected_thread_id,model,effort,codex_permission_profile,model_provider,
                payload_text,context_watermark,handoff_id,source_inputs_json,created_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                job_id,
                topic.project_id,
                root,
                session.session_id,
                session.generation,
                session.provider_session_id,
                job["model"],
                job["effort"],
                job["codex_permission_profile"],
                binding.model_provider,
                job["payload_text"],
                job["context_watermark"],
                job["handoff_id"],
                inputs,
                timestamp,
            ),
        )
        return RETRY_OFFERED

    def _inputs(self, job_id: str) -> str:
        rows = self.connection.execute(
            "SELECT chat_id,message_id,part_index,input_text,received_at "
            "FROM provider_job_inputs WHERE job_id=? ORDER BY part_index",
            (job_id,),
        ).fetchall()
        return json.dumps([list(row) for row in rows], ensure_ascii=True, separators=(",", ":"))

    def _context_refusal(self, source_id: str, prepared_thread_id: str | None) -> str | None:
        """Check inherited context without revalidating ancestors against today's session."""
        seen: set[str] = set()
        current = source_id
        for _ in range(64):
            if current in seen:
                break
            row = self.connection.execute(
                """SELECT jobs.provider_session_id,tickets.source_job_id AS ticket_source,
                          tickets.expected_thread_id,retries.source_job_id AS retry_parent
                   FROM provider_jobs jobs
                   LEFT JOIN provider_preexecution_retry_tickets tickets
                     ON tickets.source_job_id=jobs.job_id
                   LEFT JOIN provider_preexecution_retries retries
                     ON retries.child_job_id=jobs.job_id
                   WHERE jobs.job_id=?""",
                (current,),
            ).fetchone()
            if row is None or (seen and row["ticket_source"] is None):
                break
            expected = prepared_thread_id if not seen else row["expected_thread_id"]
            if row["provider_session_id"] is not None and row["provider_session_id"] != expected:
                return _UNSAVED_REPLACEMENT_CONTEXT
            seen.add(current)
            if row["retry_parent"] is None:
                return None
            current = str(row["retry_parent"])
        return (
            "Saved-task retry is unavailable: retry ancestry cannot be verified within "
            "its safety bound. Send a new request containing the complete task and relevant context."
        )

    def _validate(
        self,
        source_id: str,
        *,
        canonical_root: Path,
        model_provider: str | None,
        provider_runtime: str,
        claude_config: HubConfig | None = None,
        controller: bool = False,
    ) -> sqlite3.Row:
        claude = provider_runtime == "claude" and claude_config is not None
        if provider_runtime == "claude" and not claude:
            raise PreparationRetryRefused(
                "Сообщение retry не запускает Claude. Для безопасного повтора используйте кнопку "
                "«Повторить задание», если она есть под уведомлением."
            )
        if provider_runtime != "codex" and not claude:
            raise PreparationRetryRefused(
                "Saved-task retry is unavailable for this runtime; no new task was started."
            )
        ticket = self.connection.execute(
            "SELECT * FROM provider_preexecution_retry_tickets WHERE source_job_id=?",
            (source_id,),
        ).fetchone()
        if self.has_materials(source_id):
            raise PreparationRetryRefused(
                "Retry unavailable: this request included materials. Send the original "
                "task and materials again; no incomplete task was started."
            )
        if ticket is None:
            raise PreparationRetryRefused(
                "Retry unavailable: this failure has no verified saved retry binding. "
                "Send the original task again; no new task was started."
            )
        old = self.state.get_provider_job(source_id)
        session = self.state.get_session(ticket["session_id"])
        topic = self.state.get_topic(old.topic_id)
        try:
            root = str(canonical_root.resolve(strict=True))
        except (OSError, RuntimeError) as error:
            raise PreparationRetryRefused(
                "Retry unavailable: the project root cannot be verified. Inspect local registration; "
                "no new task was started."
            ) from error
        if claude and claude_config is not None:
            route = retry_route(
                self.state, source_id, Path(root), claude_config, controller=controller
            )
            saved = ticket["model_provider"]
            if (
                not route
                or not saved
                or not (saved.startswith(route) if controller else saved == route)
            ):
                raise PreparationRetryRefused("Привязка Claude изменилась. Повтор не запущен.")
            model_provider = saved
        if (
            old.status != "failed"
            or old.error_class != "pre_execution"
            or old.error_code != (REFUSED if claude else "CodexPreparationError")
            or self.has_execution_evidence(source_id)
            or root != ticket["canonical_root"]
            or topic.project_id != ticket["project_id"]
            or topic.execution_scope not in {"root:" + root, "project:" + topic.project_id}
            or model_provider != ticket["model_provider"]
            or session.topic_id != old.topic_id
            or session.agent_id != old.agent_id
            or session.session_id != old.session_id
            or session.generation != old.session_generation
            or session.generation != ticket["session_generation"]
            or session.status not in {"active", "satellite"}
            or session.writer_mode != "telegram"
            or session.provider_session_id != ticket["expected_thread_id"]
            or old.model != ticket["model"]
            or old.effort != ticket["effort"]
            or session.model != ticket["model"]
            or session.effort != ticket["effort"]
            or not (
                old.codex_permission_profile
                == ticket["codex_permission_profile"]
                == session.codex_permission_profile
                == (None if claude else self.state.codex_permission_profile)
            )
            or old.payload_text != ticket["payload_text"]
            or old.context_watermark != ticket["context_watermark"]
            or old.handoff_id != ticket["handoff_id"]
            or self._inputs(source_id) != ticket["source_inputs_json"]
        ):
            raise PreparationRetryRefused(
                "Retry paused: saved session, root, route, permissions or execution evidence "
                "changed. Inspect /status; no new task was started."
            )
        context_refusal = self._context_refusal(source_id, ticket["expected_thread_id"])
        if context_refusal is not None:
            raise PreparationRetryRefused(context_refusal)
        return ticket

    def retry_from_notice(
        self,
        *,
        source_job_id: str,
        chat_id: int,
        thread_id: int,
        notice_message_id: int,
        reply_message_id: int,
        canonical_root: Path,
        model_provider: str | None,
        provider_runtime: str,
        telegram_ingress_identity: str | None = None,
        claude_config: HubConfig | None = None,
    ) -> tuple[ProviderJobRecord, bool]:
        with self.state._immediate_transaction():
            if (
                self.source_for_notice(
                    chat_id=chat_id, thread_id=thread_id, notice_message_id=notice_message_id
                )
                != source_job_id
            ):
                raise StateError("preparation retry notice binding changed")
            if claude_config is not None and (
                provider_runtime != "claude"
                or reply_message_id != notice_message_id
                or not self.connection.execute(
                    """SELECT 1 FROM telegram_outbox WHERE job_id=? AND purpose='execution_notice'
                       AND telegram_html=? AND status='delivered' AND telegram_message_id=?""",
                    (source_job_id, NOTICE, notice_message_id),
                ).fetchone()
            ):
                raise StateError("missing delivered Claude retry notice")
            prior = self.connection.execute(
                "SELECT child_job_id FROM provider_preexecution_retries WHERE source_job_id=?",
                (source_job_id,),
            ).fetchone()
            if prior is not None:
                self._control(
                    source_job_id, chat_id, thread_id, notice_message_id, reply_message_id
                )
                return self.state.get_provider_job(prior[0]), False
            ticket = self._validate(
                source_job_id,
                canonical_root=canonical_root,
                model_provider=model_provider,
                provider_runtime=provider_runtime,
                claude_config=claude_config,
                controller=True,
            )
            if self.state.message_already_observed(chat_id, reply_message_id):
                raise StateError("preparation retry control was already consumed")
            old = self.state.get_provider_job(source_job_id)
            child, created = ProviderAdmissionState(self.state).admit_in_transaction(
                idempotency_key="preexecution-retry:" + source_job_id,
                chat_id=chat_id,
                message_id=reply_message_id,
                topic_id=old.topic_id,
                agent_id=old.agent_id,
                session_id=old.session_id,
                session_generation=old.session_generation,
                model=ticket["model"],
                effort=ticket["effort"],
                payload_text=ticket["payload_text"],
                provider_session_id=ticket["expected_thread_id"],
                context_watermark=ticket["context_watermark"],
                handoff_id=ticket["handoff_id"],
                max_attempts=1,
                prepare_task_notices=True,
                control_input="retry",
                attach_forwarded_materials=False,
                telegram_ingress_identity=telegram_ingress_identity,
            )
            if not created:
                raise StateError("preparation retry child lacks its committed provenance")
            self.connection.execute(
                "INSERT INTO provider_preexecution_retries VALUES (?,?,?)",
                (source_job_id, child.job_id, datetime.now(timezone.utc).isoformat()),
            )
            self._control(source_job_id, chat_id, thread_id, notice_message_id, reply_message_id)
            return child, True

    def _control(self, source: str, chat: int, thread: int, notice: int, reply: int) -> None:
        if reply <= 0:
            raise StateError("invalid retry reply identity")
        existing = self.connection.execute(
            "SELECT * FROM provider_preexecution_retry_controls WHERE chat_id=? AND message_id=?",
            (chat, reply),
        ).fetchone()
        if existing is not None:
            if (
                existing["source_job_id"],
                existing["thread_id"],
                existing["notice_message_id"],
            ) != (source, thread, notice):
                raise StateError("retry control identity belongs to another notice")
            return
        if (
            self.state.message_already_observed(chat, reply)
            and not self.connection.execute(
                "SELECT 1 FROM provider_preexecution_retries retries JOIN provider_jobs child "
                "ON child.job_id=retries.child_job_id WHERE retries.source_job_id=? "
                "AND child.chat_id=? AND child.message_id=?",
                (source, chat, reply),
            ).fetchone()
        ):
            raise StateError("retry control was already observed for another action")
        now = datetime.now(timezone.utc).isoformat()
        self.connection.execute(
            "INSERT INTO provider_preexecution_retry_controls VALUES (?,?,?,?,?,?)",
            (chat, reply, thread, notice, source, now),
        )
        self.connection.execute(
            "INSERT OR IGNORE INTO observed_messages VALUES (?,?,'hub',?)",
            (chat, reply, now),
        )

    def require_execution_binding(
        self,
        job: ProviderJobRecord,
        *,
        root: Path,
        model_provider: str | None,
        provider_runtime: str,
        claude_config: HubConfig | None = None,
    ) -> None:
        link = self.connection.execute(
            "SELECT source_job_id FROM provider_preexecution_retries WHERE child_job_id=?",
            (job.job_id,),
        ).fetchone()
        if link is None:
            if job.idempotency_key.startswith("preexecution-retry:"):
                raise PreparationRetryRefused("Missing retry provenance.")
            return
        ticket = self._validate(
            link[0],
            canonical_root=root,
            model_provider=model_provider,
            provider_runtime=provider_runtime,
            claude_config=claude_config,
        )
        source = self.state.get_provider_job(link[0])
        if provider_runtime == "claude" and (
            self.has_execution_evidence(job.job_id)
            or has_claude_evidence(self.connection, job.job_id)
            or not self.connection.execute(
                """SELECT 1 FROM provider_preexecution_retry_controls c
                   JOIN provider_job_inputs i ON i.chat_id=c.chat_id AND i.message_id=c.message_id
                   JOIN provider_jobs j ON j.job_id=i.job_id
                   JOIN topics t ON t.topic_id=j.topic_id AND t.thread_id=c.thread_id
                   WHERE c.source_job_id=? AND c.message_id=c.notice_message_id
                   AND j.job_id=? AND j.chat_id=c.chat_id AND j.message_id=c.message_id
                   AND i.input_text='retry' AND i.part_index=1 AND j.max_attempts=1
                   AND NOT EXISTS (SELECT 1 FROM provider_job_inputs extra
                                   WHERE extra.job_id=j.job_id AND extra.part_index<>1)""",
                (source.job_id, job.job_id),
            ).fetchone()
        ):
            raise PreparationRetryRefused("Claude retry control or execution evidence changed.")
        if (
            job.idempotency_key != "preexecution-retry:" + source.job_id
            or job.chat_id != source.chat_id
            or job.agent_id != source.agent_id
            or job.topic_id != source.topic_id
            or job.session_id != ticket["session_id"]
            or job.session_generation != ticket["session_generation"]
            or job.model != ticket["model"]
            or job.effort != ticket["effort"]
            or job.codex_permission_profile != ticket["codex_permission_profile"]
            or self.has_materials(job.job_id)
            or job.provider_session_id != ticket["expected_thread_id"]
            or job.payload_text != ticket["payload_text"]
            or job.context_watermark != ticket["context_watermark"]
            or job.handoff_id != ticket["handoff_id"]
        ):
            raise PreparationRetryRefused(
                "Retry execution snapshot changed; provider was not started."
            )
