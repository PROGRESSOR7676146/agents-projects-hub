"""Session-pair proofs and the two owner-authorized admissions. No transport or model calls."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .custom_choice_wait import mark_wait_in_transaction, pending_card
from .delivery_receipts import DeliveryReceipts
from .paired_handoff import CLOSE_PREFIX, CLOSE_REQUEST, CONFIRMED, Pair, snapshot
from .provider_admission_state import ProviderAdmissionState
from .reply_choices import CUSTOM_CHOICE_LABEL, _open_fence
from .session_handoff import (
    enabled,
    extract_handoff,
    fits,
    handoff_binding,
    parse_handoff_part,
    request_text,
    variant_request_text,
)
from .state_errors import StateError
from .state_handoff import HandoffAdmission, has_later_handoff_input
from .state_values import _now


class Refusal(StateError):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class Card:
    pair: Pair
    job: Any
    primary: Any
    author: Any
    body: str
    labels: tuple[str, ...]

    def sessions(self, side: int) -> tuple[Any, Any]:
        return (self.author, self.primary) if side else (self.primary, self.author)

    def prompt(self, index: int, variant: str | None) -> str:
        if index < 0 or index > len(self.labels):
            raise Refusal("choice")
        label = self.labels[index - 1] if index else None
        if (label == CUSTOM_CHOICE_LABEL) != (variant is not None):
            raise Refusal("choice")
        content = (
            variant_request_text(self.body, self.labels, variant)
            if variant is not None
            else request_text(self.body, label)
        )
        text = f"Автор резюме: {self.pair.author}.\n{content}"
        if len(text) > 18000:
            raise Refusal("length")
        return text


def delivered_pair(
    state: Any, topic: Any, message_id: int
) -> tuple[str, str, tuple[str, ...]] | None:
    db = state._connection
    rows = db.execute(
        """SELECT o.outbox_id,o.job_id,p.telegram_html,p.part_index,
            (SELECT MAX(part_index) FROM telegram_outbox_parts WHERE outbox_id=o.outbox_id)
            FROM telegram_outbox o JOIN telegram_outbox_parts p USING(outbox_id)
            WHERE o.chat_id=? AND o.thread_id=? AND p.telegram_message_id=? AND p.delivered_at IS NOT NULL""",
        (topic.chat_id, topic.thread_id, message_id),
    ).fetchall()
    if len(rows) != 1 or rows[0][3] != rows[0][4]:
        return None
    parsed = parse_handoff_part(rows[0][2])
    if (
        not parsed
        or not parsed[1]
        or parsed[1] == handoff_binding(rows[0][1])
        or not DeliveryReceipts(db, StateError).terminal_outbox_is_receipt_verified(rows[0][0])
    ):
        return None
    return parsed[1], rows[0][1], parsed[0]


def resolve(
    state: Any, topic: Any, card_id: int, token: str | None, *, closing: str | None = None
) -> Card:
    db = state._connection
    proof = delivered_pair(state, topic, card_id)
    if not proof or (token is not None and token[:12] != proof[0]):
        raise Refusal("receipt")
    binding, source_id, labels = proof
    pair = snapshot(db, source_id, bool(labels), closing)
    job = state.get_provider_job(source_id)
    if not enabled(state):
        raise Refusal("disabled")
    if (
        job.topic_id != topic.topic_id
        or job.status != "completed"
        or not pair
        or pair.token[:12] != binding
        or (token is not None and pair.token != token)
    ):
        raise Refusal("changed")
    primary = state.active_session(job.topic_id)
    author = state.get_session(job.session_id)
    if not primary or primary.writer_mode != "telegram" or author.writer_mode != "telegram":
        raise Refusal("writer")
    admission = HandoffAdmission(job.session_id, job.topic_sequence, job.job_id)
    if has_later_handoff_input(db, job.topic_id, admission, whole_topic=True, except_job=closing):
        raise Refusal("later")
    if state.topic_has_running_dispatch(job.topic_id) or state.topic_has_pending_provider_job(
        job.topic_id
    ):
        raise Refusal("busy")
    state._require_control_snapshot(job.topic_id, primary.session_id)
    for session in (author, primary):
        state._sessions_state.require_codex_selection(session)
    row = db.execute(
        "SELECT visible_response FROM provider_job_results WHERE job_id=?", (source_id,)
    ).fetchone()
    saved = extract_handoff(row[0]) if row else None
    if not saved or not fits(*saved) or saved[1] != labels:
        raise Refusal("changed")
    return Card(pair, job, primary, author, *saved)


def _enqueue(
    admission: Any,
    session: Any,
    msg: int,
    chat: int,
    key: str,
    text: str,
    *,
    owner_input: str | None = None,
) -> Any:
    job, new = ProviderAdmissionState(admission.state).admit_in_transaction(
        idempotency_key=key,
        chat_id=chat,
        message_id=msg,
        topic_id=session.topic_id,
        agent_id=session.agent_id,
        session_id=session.session_id,
        session_generation=session.generation,
        provider_session_id=session.provider_session_id,
        model=session.model,
        effort=session.effort,
        payload_text=text,
        control_input=owner_input,
        attach_forwarded_materials=False,
        retained_pair=True,
        prepare_task_notices=admission.prepare_task_notices,
        queue_capacity=admission.queue_capacity,
        telegram_ingress_identity=admission.telegram_ingress_identity,
    )
    if not new:
        raise Refusal("used")
    return job


def choice_key(topic: Any, card_id: int) -> str:
    return f"pair-choice:{topic.chat_id}:{card_id}"


def checkpoint(state: Any, key: str) -> int | None:
    row = state._connection.execute(
        "SELECT integer_value FROM runtime_checkpoints WHERE checkpoint_key=?", (key,)
    ).fetchone()
    return int(row[0]) if row else None


def remember(state: Any, key: str, value: int) -> None:
    state._connection.execute(
        """INSERT INTO runtime_checkpoints(checkpoint_key,integer_value,updated_at)
        VALUES (?,?,?) ON CONFLICT(checkpoint_key) DO UPDATE SET integer_value=excluded.integer_value,
        updated_at=excluded.updated_at""",
        (key, value, _now()),
    )


def begin(
    admission: Any,
    topic: Any,
    card: Card,
    card_id: int,
    side: int,
    index: int,
    owner: int,
    message: Any = None,
) -> None:
    """Caller holds the same immediate transaction from proof through closeout claim."""
    state = admission.state
    variant = message.text if message else None
    card.prompt(index, variant)
    _, closer = card.sessions(side)
    if message and (
        pending_card(state, topic.chat_id, topic.thread_id) != card_id
        or state.message_already_observed(topic.chat_id, message.message_id)
    ):
        raise Refusal("used")
    record = f"handoff:{topic.chat_id}:{card_id}"
    if (
        not message
        and not state._connection.execute(
            "INSERT OR IGNORE INTO observed_callbacks VALUES (?,?,?)", (record, "hub", _now())
        ).rowcount
    ):
        raise Refusal("used")
    if message and not mark_wait_in_transaction(
        state, topic.chat_id, topic.thread_id, card_id, opening=False
    ):
        raise Refusal("used")
    key = f"{CLOSE_PREFIX}{topic.chat_id}:{card_id}:{side}:{index}:{card.pair.token}"
    close = _enqueue(
        admission,
        closer,
        message.message_id if message else card_id,
        topic.chat_id,
        key,
        CLOSE_REQUEST,
        owner_input=variant,
    )
    remember(state, CLOSE_PREFIX + close.job_id, owner)
    state._connection.execute(
        "DELETE FROM runtime_checkpoints WHERE checkpoint_key IN (?,?)",
        (choice_key(topic, card_id), choice_key(topic, card_id) + ":owner"),
    )


def finish(admission: Any, topic: Any, card: Card, job: Any, side: int, index: int) -> None:
    """A completed provider turn alone is NOT confirmation. Require the delivered report."""
    state = admission.state
    db = state._connection
    chosen, closer = card.sessions(side)
    row = db.execute(
        """SELECT r.visible_response,o.outbox_id,o.telegram_message_id,i.input_text
        FROM provider_job_results r JOIN telegram_outbox o USING(job_id)
        JOIN provider_job_inputs i USING(job_id) WHERE r.job_id=? AND i.part_index=1
          AND o.purpose='provider_result' AND o.sender_agent_id=? AND o.chat_id=? AND o.thread_id=?""",
        (job.job_id, closer.agent_id, topic.chat_id, topic.thread_id),
    ).fetchone()
    if (
        not row
        or job.status != "completed"
        or job.session_id != closer.session_id
        or job.payload_text != CLOSE_REQUEST
        or job.session_generation != closer.generation
        or (
            job.provider_session_id is not None
            and job.provider_session_id != closer.provider_session_id
        )
        or not 0 <= index <= len(card.labels)
        or job.topic_sequence <= card.job.topic_sequence
        or not DeliveryReceipts(db, StateError).terminal_outbox_is_receipt_verified(row[1])
    ):
        raise Refusal("report")
    body, _, last = row[0].rstrip().rpartition("\n")
    if not body.strip() or last != CONFIRMED or CONFIRMED in body or _open_fence(body.splitlines()):
        raise Refusal("report")
    variant = row[3] if index and card.labels[index - 1] == CUSTOM_CHOICE_LABEL else None
    prompt = card.prompt(index, variant)
    if state.message_already_observed(topic.chat_id, row[2]):
        raise Refusal("used")
    fresh = state._sessions_state.finish_pair_in_transaction(card.primary, card.author, chosen)
    _enqueue(admission, fresh, row[2], topic.chat_id, "handoff-start:" + job.job_id, prompt)
