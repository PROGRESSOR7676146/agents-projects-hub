from __future__ import annotations

import hashlib
import sqlite3
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any, Callable, Literal

from .hub_config import HubConfig
from .incoming_materials import (
    ALBUM_DOWNLOAD_HOLD_MILLISECONDS,
    ALBUM_MAX_MILLISECONDS,
    ALBUM_QUIET_MILLISECONDS,
    IncomingDownloadTransport,
    IncomingMaterialDraft,
    receive_incoming_materials,
)
from .input_recipient import refuse_before_activation, refuse_if_connected, retain_refusal
from .provider_queue_capacity import QueueCapacityConfig
from .state import (
    HubState,
    ProviderJobRecord,
    SessionRecord,
    StateError,
    TopicRecord,
    WriterTransferSnapshot,
)
from .state_errors import CodexPermissionSelectionChanged
from .state_handoff import HandoffAdmission
from .telegram import TelegramError, TopicMessage
from .telegram_quoted_context import bounded_payload, with_quoted_context
from .telegram_turn_provenance import validate_ingress_identity
from .topic_recipient import RecipientChanged
from .topic_workspaces import prepare_topic_workspace

AdmissionRejection = Literal[
    "topic_worktree",
    "input_too_long",
    "input_before_session_activation",
    "local_transfer_changed",
    "persistent_root_blocker",
    "codex_permission_selection_changed",
    "session_changed",
    "session_connected",
]
AdmissionFailureReason = Literal["material_download", "enqueue_uncommitted"]


@dataclass(frozen=True, slots=True)
class DurableAdmissionRequest:
    message: TopicMessage
    topic: TopicRecord
    session: SessionRecord
    prompt: str
    context_watermark: int | None = None
    handoff_id: str | None = None
    batchable_user_text: str | None = None
    take_local_writer: bool = False
    writer_transfer_snapshot: WriterTransferSnapshot | None = None
    session_handoff: HandoffAdmission | None = None


@dataclass(frozen=True, slots=True)
class CommittedAdmission:
    job: ProviderJobRecord


@dataclass(frozen=True, slots=True)
class DuplicateAdmission:
    pass


@dataclass(frozen=True, slots=True)
class RejectedAdmission:
    reason: AdmissionRejection


@dataclass(frozen=True, slots=True)
class DurableAdmissionFailure:
    reason: AdmissionFailureReason
    error: Exception = field(repr=False)


DurableAdmissionResult = (
    CommittedAdmission | DuplicateAdmission | RejectedAdmission | DurableAdmissionFailure
)
WriterTransferPreflight = Callable[[], WriterTransferSnapshot]


class DurableProviderAdmission:
    def __init__(
        self,
        *,
        state: HubState,
        telegram: IncomingDownloadTransport,
        state_path: Path,
        observer_agent_id: str,
        message_batch_quiet_ms: int,
        message_batch_max_ms: int,
        config: HubConfig | None = None,
        prepare_task_notices: bool = False,
        queue_capacity: QueueCapacityConfig | None = None,
        telegram_ingress_identity: str | None = None,
        retain_refusal: Callable[[TopicMessage], None] | None = None,
    ) -> None:
        self.retain_refusal = retain_refusal
        self.config = config
        self.state = state
        self.telegram = telegram
        self.state_path = state_path
        self.observer_agent_id = observer_agent_id
        self.message_batch_quiet_ms = message_batch_quiet_ms
        self.message_batch_max_ms = message_batch_max_ms
        self.prepare_task_notices = prepare_task_notices
        self.queue_capacity = queue_capacity
        self.telegram_ingress_identity = validate_ingress_identity(telegram_ingress_identity)

    def _recipient(self, message: TopicMessage) -> tuple[int, int] | None:
        if (
            self.telegram_ingress_identity == "hub"
            and message.chat_id < 0
            and self.config is not None
            and message.sender_id in self.config.owner_user_ids
            and self.config.hub_bot is not None
            and self.config.hub_bot.telegram_user_id is not None
        ):
            return message.sender_id, self.config.hub_bot.telegram_user_id
        return None

    def _materials(
        self, request: DurableAdmissionRequest, group_key: str | None
    ) -> tuple[IncomingMaterialDraft, ...] | DurableAdmissionFailure:
        message = request.message
        materials: tuple[IncomingMaterialDraft, ...] = ()
        if message.attachments or message.unavailable_materials:
            if group_key is not None and not request.take_local_writer:
                self.state.hold_queued_input_group(
                    topic_id=request.topic.topic_id,
                    agent_id=request.session.agent_id,
                    session_id=request.session.session_id,
                    session_generation=request.session.generation,
                    input_group_key=group_key,
                    hold_ms=ALBUM_DOWNLOAD_HOLD_MILLISECONDS,
                    max_ms=ALBUM_MAX_MILLISECONDS,
                )
            try:
                materials = receive_incoming_materials(
                    message,
                    telegram=self.telegram,
                    state_path=self.state_path,
                    antigravity=self.config is not None
                    and self.config.require_agent(request.session.agent_id).runtime
                    == "antigravity",
                )
            except TelegramError as exc:
                return DurableAdmissionFailure("material_download", exc)

        return materials

    def admit(
        self,
        request: DurableAdmissionRequest,
        *,
        writer_transfer_preflight: WriterTransferPreflight | None = None,
    ) -> DurableAdmissionResult:
        try:
            result = self._admit(request, writer_transfer_preflight)
        except StateError as exc:
            refused = self._refuse_connected(request)
            if refused is not None:
                return refused
            if isinstance(exc, RecipientChanged):
                return self._changed_recipient(request)
            raise
        if isinstance(result, DurableAdmissionFailure) and result.reason == "enqueue_uncommitted":
            refused = self._refuse_connected(request)
            if refused is not None and not isinstance(refused, DurableAdmissionFailure):
                return refused
        return result

    def _admit(
        self,
        request: DurableAdmissionRequest,
        writer_transfer_preflight: WriterTransferPreflight | None,
    ) -> DurableAdmissionResult:
        message = request.message
        handoff = request.session_handoff
        recipient = self._recipient(message)
        model_handoff = (
            handoff is not None and handoff.source_session_id != request.session.session_id
        )
        if self.state.message_already_observed(message.chat_id, message.message_id):
            return DuplicateAdmission()

        if handoff is not None and (
            request.batchable_user_text is not None
            or message.attachments
            or message.unavailable_materials
            or request.take_local_writer
        ):
            raise ValueError("session rotation admits one plain text input")
        # A rotated input runs in a new generation with the current selection.
        if request.session.agent_id == "codex" and handoff is None:
            refusal = self._permission_refusal(request)
            if refusal is not None:
                return refusal

        if request.batchable_user_text is not None and len(request.batchable_user_text) > 18_000:
            if not self.state.claim_message(
                message.chat_id,
                message.message_id,
                observer_agent_id=self.observer_agent_id,
            ):
                return DuplicateAdmission()
            return RejectedAdmission("input_too_long")

        if not request.take_local_writer and not model_handoff:
            # A fresh opted-in topic has no isolation proof until its first checkout.
            # Never provision past local ownership or a pending native control.
            if self.config and self.config.topic_worktree_projects:
                blocker = self.state.root_blocker_for_topic(request.topic.topic_id)
                if (
                    blocker is not None
                    and blocker.kind == "uncertain"
                    and blocker.topic_id != request.topic.topic_id
                    and not prepare_topic_workspace(
                        self.config, self.state, request.topic, message.sender_id
                    )
                ):
                    return RejectedAdmission("topic_worktree")
            try:
                blocked = self.state.reject_blocked_provider_input(
                    chat_id=message.chat_id,
                    message_id=message.message_id,
                    topic_id=request.topic.topic_id,
                    session_id=request.session.session_id,
                    session_generation=request.session.generation,
                )
            except StateError:
                if handoff is not None:
                    return RejectedAdmission("session_changed")
                raise
            if blocked is not None:
                return RejectedAdmission("persistent_root_blocker")

        if self.config and not prepare_topic_workspace(
            self.config, self.state, request.topic, message.sender_id
        ):
            return RejectedAdmission("topic_worktree")
        payload = bounded_payload(
            request.prompt,
            message,
            current_text_length=len(request.batchable_user_text or ""),
            limit=20_000,
        )

        group_key = self._album_group_key(message)
        materials = self._materials(request, group_key)
        if isinstance(materials, DurableAdmissionFailure):
            return materials

        expected_transfer = request.writer_transfer_snapshot
        if request.take_local_writer and expected_transfer is None:
            if writer_transfer_preflight is not None:
                # This callback deliberately sits after material collection. The
                # Controller owns root validation and therefore owns its errors.
                expected_transfer = writer_transfer_preflight()

        try:
            if (
                request.batchable_user_text is not None or materials
            ) and not request.take_local_writer:
                appended_text = with_quoted_context(
                    request.batchable_user_text or "Review the attached Telegram material.",
                    message,
                    limit=20_000,
                )
                job, created = self.state.enqueue_or_append_provider_job(
                    idempotency_key=f"telegram:{message.chat_id}:{message.message_id}",
                    chat_id=message.chat_id,
                    message_id=message.message_id,
                    topic_id=request.topic.topic_id,
                    agent_id=request.session.agent_id,
                    session_id=request.session.session_id,
                    session_generation=request.session.generation,
                    provider_session_id=request.session.provider_session_id,
                    model=request.session.model,
                    effort=request.session.effort,
                    payload_text=payload,
                    context_watermark=request.context_watermark,
                    handoff_id=request.handoff_id,
                    appended_user_text=appended_text,
                    materials=materials,
                    input_group_key=group_key,
                    prepare_task_notices=self.prepare_task_notices,
                    queue_capacity=self.queue_capacity,
                    telegram_ingress_identity=self.telegram_ingress_identity,
                    rescue_recipient=recipient,
                    quiet_ms=(
                        ALBUM_QUIET_MILLISECONDS
                        if group_key is not None
                        else self.message_batch_quiet_ms
                    ),
                    max_ms=(
                        ALBUM_MAX_MILLISECONDS
                        if group_key is not None
                        else self.message_batch_max_ms
                    ),
                )
            else:
                job, created = self.state.enqueue_provider_job(
                    idempotency_key=f"telegram:{message.chat_id}:{message.message_id}",
                    chat_id=message.chat_id,
                    message_id=message.message_id,
                    topic_id=request.topic.topic_id,
                    agent_id=request.session.agent_id,
                    session_id=request.session.session_id,
                    session_generation=request.session.generation,
                    provider_session_id=None if handoff else request.session.provider_session_id,
                    model=request.session.model,
                    effort=request.session.effort,
                    payload_text=payload,
                    context_watermark=request.context_watermark,
                    handoff_id=request.handoff_id,
                    materials=materials,
                    input_group_key=group_key,
                    take_local_writer=request.take_local_writer,
                    expected_transfer=expected_transfer,
                    session_handoff=handoff,
                    prepare_task_notices=self.prepare_task_notices,
                    queue_capacity=self.queue_capacity,
                    telegram_ingress_identity=self.telegram_ingress_identity,
                    rescue_recipient=recipient,
                )
        except RecipientChanged:
            raise
        except CodexPermissionSelectionChanged as exc:
            if model_handoff:
                return RejectedAdmission("codex_permission_selection_changed")
            return self._permission_refusal(request) or DurableAdmissionFailure(
                "enqueue_uncommitted", exc
            )
        except StateError as exc:
            if str(exc) == "execution root has a persistent local writer or uncertainty":
                if model_handoff:
                    return RejectedAdmission("persistent_root_blocker")
                blocked = self.state.reject_blocked_provider_input(
                    chat_id=message.chat_id,
                    message_id=message.message_id,
                    topic_id=request.topic.topic_id,
                    session_id=request.session.session_id,
                    session_generation=request.session.generation,
                )
                if blocked is not None:
                    return RejectedAdmission("persistent_root_blocker")
                # The blocker disappeared between two SQLite transactions.
                # Leave the update unclaimed so ingress retries normal admission.
                return DurableAdmissionFailure("enqueue_uncommitted", exc)
            if str(exc) == "input_before_session_activation":
                return self._refuse_before_activation(request)
            if request.take_local_writer:
                return RejectedAdmission("local_transfer_changed")
            if handoff is not None:
                # The session or its guards changed: nothing committed or claimed.
                return RejectedAdmission("session_changed")
            return DurableAdmissionFailure("enqueue_uncommitted", exc)
        except Exception as exc:
            return DurableAdmissionFailure("enqueue_uncommitted", exc)

        if not created:
            return DuplicateAdmission()
        return CommittedAdmission(job)

    def _changed_recipient(
        self, request: DurableAdmissionRequest
    ) -> DuplicateAdmission | RejectedAdmission:
        # An ordinary update must not be redelivered to the new provider;
        # a stale handoff card, by contrast, is not an ordinary message.
        message = request.message
        if request.session_handoff is None and not self.state.claim_message(
            message.chat_id, message.message_id, observer_agent_id=self.observer_agent_id
        ):
            return DuplicateAdmission()
        return RejectedAdmission("session_changed")

    def _refuse_connected(
        self, request: DurableAdmissionRequest
    ) -> DuplicateAdmission | RejectedAdmission | DurableAdmissionFailure | None:
        """Refuse an ordinary input whose session a finished /connect replaced."""
        if request.session_handoff is not None:
            return None
        try:
            refused = refuse_if_connected(
                self.state,
                request.message,
                request.topic.topic_id,
                request.session.session_id,
                self.observer_agent_id,
                self.retain_refusal,
            )
        except sqlite3.Error as exc:
            return DurableAdmissionFailure("enqueue_uncommitted", exc)
        if refused is None:
            return None
        return RejectedAdmission("session_connected") if refused else DuplicateAdmission()

    def _refuse_before_activation(
        self, request: DurableAdmissionRequest
    ) -> DuplicateAdmission | RejectedAdmission | DurableAdmissionFailure:
        try:
            refused = refuse_before_activation(self.state, request.message, self.observer_agent_id)
        except sqlite3.Error as exc:
            return DurableAdmissionFailure("enqueue_uncommitted", exc)
        return (
            RejectedAdmission("input_before_session_activation")
            if refused
            else DuplicateAdmission()
        )

    def _permission_refusal(
        self,
        request: DurableAdmissionRequest,
    ) -> DuplicateAdmission | RejectedAdmission | DurableAdmissionFailure | None:
        try:
            refused = self.state.reject_changed_codex_input(
                chat_id=request.message.chat_id,
                message_id=request.message.message_id,
                thread_id=request.message.thread_id,
                topic_id=request.topic.topic_id,
                session_id=request.session.session_id,
                session_generation=request.session.generation,
            )
        except Exception as exc:
            # A changed snapshot or failed refusal transaction has no durable
            # disposition. Ingress must retain the update for safe redelivery.
            return DurableAdmissionFailure("enqueue_uncommitted", exc)
        if refused is None:
            return None
        return (
            DuplicateAdmission()
            if refused == "duplicate"
            else RejectedAdmission("codex_permission_selection_changed")
        )

    @staticmethod
    def _album_group_key(message: TopicMessage) -> str | None:
        if message.media_group_id is None:
            return None
        raw_group = f"{message.chat_id}:{message.thread_id}:{message.media_group_id}".encode(
            "utf-8"
        )
        return "telegram-album:" + hashlib.sha256(raw_group).hexdigest()


def controller_provider_admission(
    service: Any, message: TopicMessage, session: SessionRecord
) -> DurableProviderAdmission:
    """The Controller's durable admission for one Telegram input (ingress and buttons)."""
    config = service.config
    external = session.agent_id in config.external_worker_agent_ids
    return DurableProviderAdmission(
        config=config,
        state=service.state,
        telegram=service.telegram,
        state_path=config.state_path,
        observer_agent_id=service.agent.agent_id,
        telegram_ingress_identity=service._telegram_group_ingress(message),
        retain_refusal=partial(retain_refusal, service),
        message_batch_quiet_ms=config.message_batch_quiet_ms,
        message_batch_max_ms=config.message_batch_max_ms,
        queue_capacity=QueueCapacityConfig(
            config.max_parallel_roots,
            config.external_worker_agent_ids if external else (),
            {
                agent: config.worker_count_for_agent(agent)
                for agent in config.external_worker_agent_ids
            }
            if external
            else {},
        ),
        prepare_task_notices=(
            config.hub_bot is not None
            and config.dispatch_mode == "queue"
            and config.queue_runtime == "external"
            and config.outbox_runtime == "external"
        ),
    )
