"""Antigravity 1.6.2 protocol state shared with the offline ACP lab."""

import hashlib
from dataclasses import dataclass

MODE = "accept-edits"

# Native ACP 1.6.2 selectors exercised in the offline lab. A catalog entry
# alone cannot establish ACP compatibility (including its thought level).
_STANDARD = ("low", "medium", "high")
_EXTENDED = (*_STANDARD, "xhigh")
_LEVELS = {
    "gemini-3.8-flash": _STANDARD,
    "gemini-4-neon": _EXTENDED,
    "gemini-4-carbon": _STANDARD,
    "gemini-4-hydrogen": _EXTENDED,
}


def supported(model: str | None, level: str | None) -> bool:
    return model is not None and level in _LEVELS.get(model, ())


def fingerprint(text: str) -> bytes:
    return hashlib.sha256(text.strip().encode()).digest()


class ProtocolError(Exception):
    pass


def require(condition):
    if not condition:
        raise ProtocolError("unexpected ACP evidence")


@dataclass(frozen=True)
class Target:
    model: str
    level: str
    route_id: str

    def __post_init__(self) -> None:
        require(supported(self.model, self.level))
        require(self.route_id in (self.model, f"{self.model}-{self.level}"))

    def check_config(self, options: list[dict]) -> None:
        values = {o["id"]: o["currentValue"] for o in options}
        require(len(values) == len(options))
        require(values == {"model": self.model, "mode": MODE, "thought_level": self.level})


# Standalone Flash fixtures import these names directly. Worker launches
# always supply the target pinned by the queue.
MODEL, LEVEL = "gemini-3.8-flash", "low"
_FLASH = Target(MODEL, LEVEL, MODEL)
check_config = _FLASH.check_config


def request(number, method, **params):
    return {"jsonrpc": "2.0", "id": number, "method": method, "params": params}


class Dialogue:
    def __init__(self, session: str, target: Target = _FLASH):
        self.session = session
        self.target = target
        self.state = "new"
        self.pending: set[int] = set()
        self.number = 10
        self.cancelled = False
        self.message = None
        self.buffer = ""
        self.progress: list[str] = []
        self.earlier: list[str] = []
        self.covered_message: str | None = None
        self.public_size = 0
        self.final: str | None = None
        self.form_id = None
        self.seen: set[str] = set()
        self.question: tuple[str, dict[str, str]] | None = None

    def start(self, text):
        require(self.state == "new")
        self.state = "running"
        return self._prompt(text)

    def steer(self, text):
        # agy can reorder concurrent corrections. Caller retains unsent input.
        if self.state != "running" or self.question or len(self.pending) != 1:
            return None
        return self._prompt(text)

    def _prompt(self, text):
        require(
            text.strip()
            and len(text) <= (200000 if self.number == 10 else 4352)
            and self.number < 42
        )
        number = self.number
        self.number += 1
        self.pending.add(number)
        return request(
            number,
            "session/prompt",
            sessionId=self.session,
            prompt=[{"type": "text", "text": text}],
        )

    def cancel(self):
        require(self.state == "running")
        self.state = "stopping"
        self.form_id = self.question = None
        return {"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": self.session}}

    def disconnect(self):
        if self.state in {"running", "stopping"}:
            self.state = "uncertain"
            self.form_id = self.question = None

    def receive(self, packet, *, preceding_answer: bytes | None = None):
        try:
            require(self.state in {"running", "stopping"} and packet["jsonrpc"] == "2.0")
            if "method" not in packet:
                self._result(packet)
                return
            require("result" not in packet and "error" not in packet)
            params = packet["params"]
            require(params["sessionId"] == self.session)
            if packet["method"] == "elicitation/create":
                self._form(packet["id"], params)
            else:
                require(packet["method"] == "session/update" and "id" not in packet)
                self._update(params["update"], preceding_answer)
        except (ProtocolError, KeyError, ValueError, TypeError, AttributeError) as exc:
            self.disconnect()
            raise ProtocolError("invalid ACP turn") from exc

    def _result(self, packet):
        number = packet["id"]
        require(type(number) is int and number in self.pending and "error" not in packet)
        self.pending.remove(number)
        reason = packet["result"]["stopReason"]
        if self.state == "stopping":
            require(reason in ("cancelled", "end_turn"))
            self.cancelled |= reason == "cancelled"
            if not self.pending:
                require(self.cancelled)
                self.state = "cancelled"
            return
        require(reason == "end_turn")
        if self.pending and self.buffer.strip():
            self.covered_message = self.message
        if not self.pending:
            require(self.question is None and self.buffer.strip())
            self.final = self.buffer.strip()
            self.state = "completed"

    def visible_result(self) -> str:
        """Only the last answer can carry a trailing Telegram control."""
        if not self.final:
            raise ProtocolError("no terminal answer")
        if not self.earlier:
            return self.final
        earlier = "\n\n".join(self.earlier)
        visible = (
            f"Ранее в этом ходе (ответ мог измениться)\n{earlier}\n\nПоследний ответ\n{self.final}"
        )
        require(len(visible) <= 200_000)
        return visible

    def _update(self, update, preceding_answer: bytes | None):
        kind = update["sessionUpdate"]
        if kind == "current_mode_update":
            require(update["currentModeId"] == MODE)
        elif kind == "config_option_update":
            self.target.check_config(update["configOptions"])
        elif self.state == "running" and kind == "agent_message_chunk":
            part = update["content"]
            mid = update["messageId"]
            require(part["type"] == "text" and isinstance(mid, str) and mid)
            if mid != self.message:
                # A new prompt can be an independent question. Keep earlier
                # public replies distinct from the terminal answer and tools.
                if self.number > 11 and self.buffer.strip():
                    self.earlier.append(self.buffer.strip())
                self.covered_message = None
                self.message, self.buffer = mid, ""
            self.public_size += len(part["text"])
            require(self.public_size <= 200_000)
            self.buffer += part["text"]
        elif self.state == "running" and kind == "tool_call" and self.buffer.strip():
            # A later prompt may start with a tool. Its tool cannot turn an
            # earlier answer into lossy progress. Only ACP public text is shown.
            if self.covered_message == self.message or preceding_answer == fingerprint(self.buffer):
                self.earlier.append(self.buffer.strip())
            elif len(self.progress) < 32:
                self.progress.append(self.buffer.strip())
            self.covered_message = None
            self.buffer = ""

    def _form(self, number, params):
        require(self.state == "running" and self.question is None and params["mode"] == "form")
        require(
            isinstance(number, str) and number and number not in self.seen and len(self.seen) < 32
        )
        schema = params["requestedSchema"]
        fields = schema["properties"]
        require(schema["type"] == "object" and set(fields) == {"q1", "q1_other"})
        item = fields["q1"]
        require(item["type"] == fields["q1_other"]["type"] == "string")
        options = {opt["const"]: opt["title"] for opt in item["oneOf"]}
        require(0 < len(options) == len(item["oneOf"]) <= 10)
        require(
            all(
                isinstance(v, str) and v.strip() and len(v) <= 1024
                for v in [item["title"], *options, *options.values()]
            )
        )
        self.seen.add(number)
        self.form_id = number
        self.question = (item["title"], options)

    def answer(self, session, number, *, choice=None, text=None):
        if session != self.session or number != self.form_id or not self.question:
            return None
        if text is None and isinstance(choice, str) and choice in self.question[1]:
            content = {"q1": choice}
        elif choice is None and isinstance(text, str) and text.strip() and len(text) <= 4096:
            content = {"q1_other": text}
        else:
            return None
        self.form_id = self.question = None
        return {"jsonrpc": "2.0", "id": number, "result": {"action": "accept", "content": content}}
