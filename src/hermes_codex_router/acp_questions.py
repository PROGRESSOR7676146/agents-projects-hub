"""Short-lived question cards. Never resume a provider request from disk."""

from __future__ import annotations

import hashlib
import html
import json
import os
import secrets
import stat
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .acp_queue import AcpQueue, live_parent
from .hub_config import HubConfig
from .state import HubState
from .state_errors import StateError

Card = dict[str, Any]


def directory(config: HubConfig) -> Path:
    path = config.state_path.with_suffix(config.state_path.suffix + ".questions")
    if path.is_symlink():
        raise StateError("invalid question directory")
    if path.exists():
        info = path.stat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise StateError("unsafe question directory")
    return path


def load(path: Path) -> Card | None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_mode & 0o077
        or info.st_uid != os.getuid()
        or info.st_size > 65536
    ):
        raise StateError("invalid question card")
    return json.loads(path.read_bytes())


def store(path: Path, card: Card) -> None:
    # Callers hold HubState's writer lock. A file replacement is the sole
    # transition. No connection or lease secret is handed to the provider.
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        try:
            f.write(json.dumps(card, ensure_ascii=False).encode())
            f.flush()
            os.fsync(f.fileno())
            os.replace(f.name, path)
            fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        finally:
            Path(f.name).unlink(missing_ok=True)


def lease_digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def current(config: HubConfig, state: HubState, card: Card) -> bool:
    bot = config.hub_bot
    if not bot or not bot.telegram_user_id or bot.telegram_user_id != card["bot"]:
        return False
    row = state._connection.execute(
        "SELECT lease_token FROM provider_jobs WHERE job_id=?", (card["job"],)
    ).fetchone()
    if not row or not row[0] or lease_digest(row[0]) != card["lease"]:
        return False
    parent = live_parent(state, card["job"], row[0], card["native"], datetime.now(timezone.utc))
    topic = state.find_topic(card["chat"], card["thread"])
    return bool(
        parent
        and topic
        and parent["topic_id"] == topic.topic_id == card["topic"]
        and parent["chat_id"] == card["chat"]
        and parent["session_id"] == card["session"]
        and parent["session_generation"] == card["generation"]
        and topic.active_agent_id == parent["agent_id"]
        and state.telegram_turn_provenance.identity(card["job"]) == "hub"
        and any(a.agent_id == parent["agent_id"] and a.acp_questions for a in config.agents)
    )


def markup(card: Card) -> Card:
    labels = [f"{i}. {label}" for i, label in enumerate(card["labels"], 1)] + ["Свой вариант"]
    return {
        "inline_keyboard": [
            [{"text": label, "callback_data": f"aq:{card['key']}:{i}"}]
            for i, label in enumerate(labels)
        ]
    }


def receipt(chat: int, message: int) -> str:
    return f"acp-question:{chat}:{message}"


class QuestionStopped(StateError):
    """The worker observed a covering stop while it still owned the question turn."""


class Question:
    def __init__(self, queue: AcpQueue, native: str):
        self.queue = queue
        self.native = native
        self.key = ""
        self.options: tuple[str, ...] = ()
        self.enabled = self.supported(queue)

    @staticmethod
    def supported(queue: AcpQueue) -> bool:
        hub = queue.config.hub_bot
        return bool(
            queue.agent.acp_questions
            and hub
            and hub.telegram_user_id
            and queue.config.outbox_runtime == "external"
            and queue.job.chat_id < 0
            and queue.state.telegram_turn_provenance.identity(queue.job.job_id) == "hub"
        )

    def offer(self, question: tuple[str, dict[str, str]]) -> None:
        title, options = question
        labels = list(options.values())
        if (
            not self.enabled
            or self.key
            or not title.strip()
            or len(title) > 1024
            or not 2 <= len(options) <= 5
            or len({v.strip().casefold() for v in labels}) != len(labels)
            or any(
                not v.strip()
                or len(v) > 100
                or v.strip().casefold() == "свой вариант"
                or not v.isprintable()
                for v in labels
            )
        ):
            raise StateError("unsupported ACP question")
        q = self.queue
        job = q.job
        bot = q.config.hub_bot
        assert bot and bot.telegram_user_id
        folder = directory(q.config)
        folder.mkdir(mode=0o700, exist_ok=True)
        self.path = folder / f"{job.topic_id}.json"
        self.key = secrets.token_hex(16)
        self.options = tuple(options)
        with q.state._immediate_transaction():
            topic = q.state._connection.execute(
                "SELECT thread_id FROM topics WHERE topic_id=?", (job.topic_id,)
            ).fetchone()
            card = dict(
                key=self.key,
                job=job.job_id,
                native=self.native,
                lease=lease_digest(q.token),
                chat=job.chat_id,
                thread=topic[0],
                topic=job.topic_id,
                session=job.session_id,
                generation=job.session_generation,
                bot=bot.telegram_user_id,
                title=title,
                labels=labels,
                phase="ready",
            )
            old = load(self.path)
            if not current(q.config, q.state, card) or (old and current(q.config, q.state, old)):
                raise self._inactive("inactive or overlapping ACP question")
            if old:
                _retire(self.path, old)
            store(self.path, card)

    def _inactive(self, message: str) -> StateError:
        if self.queue.stopping(self.native):
            return QuestionStopped(message)
        return StateError(message)

    def poll(self) -> dict[str, str] | None:
        q = self.queue
        card = load(self.path)
        if (
            not card
            or card["key"] != self.key
            or not current(q.config, q.state, card)
            or card["phase"] == "failed"
        ):
            raise self._inactive("inactive ACP question")
        if card["phase"] != "answered":
            return None
        with q.state._immediate_transaction():
            card = load(self.path)
            if (
                not card
                or card["key"] != self.key
                or card["phase"] != "answered"
                or not current(q.config, q.state, card)
            ):
                raise self._inactive("expired ACP answer")
            self.path.unlink()
            self.key = ""
            if "text" in card:
                return {"text": card["text"]}
            return {"choice": self.options[card["index"]]}

    def close(self) -> None:
        if self.key:
            with self.queue.state._immediate_transaction():
                card = load(self.path)
                if card and card["key"] == self.key:
                    _retire(self.path, card)
                self.key = ""


def _retire(path: Path, card: Card) -> None:
    # Under the writer lock, separate the old card from the next question.
    # Only an unanswered, confirmed send needs a Telegram edit.
    message = card.get("message")
    if card["phase"] == "open" and type(message) is int and message > 0:
        path.replace(path.with_suffix(f".{message}.closed"))
    else:
        path.unlink()


def _mark_closed(sender: Any, card: Card) -> None:
    bot = sender.config.hub_bot
    if not bot or not bot.telegram_user_id or bot.telegram_user_id != card["bot"]:
        return
    if not sender.state._connection.execute(
        "SELECT 1 FROM runtime_checkpoints WHERE checkpoint_key=? AND integer_value=?",
        (receipt(card["chat"], card["message"]), card["topic"]),
    ).fetchone():
        return
    sender.telegram_bots["hub"].call(
        "editMessageText",
        chat_id=card["chat"],
        message_id=card["message"],
        parse_mode="HTML",
        disable_web_page_preview="true",
        text="<b>Вопрос закрыт</b>\n" + html.escape(card["title"]),
        reply_markup=json.dumps({"inline_keyboard": []}),
    )


def deliver_question(sender: Any) -> bool:
    enabled = any(a.acp_questions for a in sender.config.agents)
    state = sender.state
    folder = directory(sender.config)
    for path in folder.glob("*.closed"):
        with state._immediate_transaction():
            card = load(path)
            if not card:
                continue
            # Claim once before I/O. Even an ambiguous edit cannot delay stop,
            # re-open input or be retried by a later sender cycle.
            path.unlink()
        # Disabling questions can race the last worker close. Still discard
        # the private copy, but never contact Telegram with the switch off.
        if enabled:
            _mark_closed(sender, card)
        return True
    if not enabled:
        return False
    for path in folder.glob("*.json"):
        candidate = load(path)
        if not candidate or (
            candidate["phase"] != "ready" and current(sender.config, state, candidate)
        ):
            continue
        with state._immediate_transaction():
            card = load(path)
            if not card:
                continue
            if not current(sender.config, state, card):
                _retire(path, card)
                return True
            if card["phase"] != "ready":
                continue
            card["phase"] = "sending"
            store(path, card)
        message = None
        try:
            message = sender.telegram_bots["hub"].send_html(
                card["chat"],
                card["thread"],
                "<b>Вопрос Antigravity</b>\n"
                + html.escape(card["title"])
                + "\n\nДля своего варианта ответьте текстом на это сообщение.",
                reply_markup=markup(card),
            )
        finally:
            with state._immediate_transaction():
                latest = load(path)
                valid = False
                if type(message) is int and message > 0:
                    valid = True
                    state._connection.execute(
                        "INSERT INTO runtime_checkpoints VALUES (?,?,?)",
                        (
                            receipt(card["chat"], message),
                            card["topic"],
                            datetime.now(timezone.utc).isoformat(),
                        ),
                    )
                card.update(phase="open" if valid else "failed", message=message)
                retired = not latest or latest["key"] != card["key"]
                if not retired:
                    store(path, card)
            if retired and valid:
                # The worker closed the question while sendMessage was in flight.
                _mark_closed(sender, card)
        return True
    return False
