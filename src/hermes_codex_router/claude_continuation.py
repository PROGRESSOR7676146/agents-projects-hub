"""Recognize one native continuation of the initial text response.

The CLI has already sent the reminder itself. Never write it to stdin or
treat it as an input receipt, permission, result, or instruction to retry.
"""

from __future__ import annotations

from .claude_input_lifecycle import ClaudeInputLifecycle, is_event_uuid, is_native_timestamp
from .claude_stream import MAX_CLAUDE_VISIBLE_CHARACTERS, ClaudeStreamError

# Exact Claude Code 2.1.357/358 protocol literals. No variable text is allowed.
_REMINDERS = (
    "Your response above was cut off mid-stream. Resume directly from where it stops — "
    "no apology, no recap. If none of it survived, answer the request from the start.",
    "Output token limit hit. Resume directly — no apology, no recap of what you were "
    "doing. Pick up mid-thought if that is where the cut happened. "
    "Break remaining work into smaller pieces.",
)
_REMINDER_KEYS = {
    "type",
    "message",
    "parent_tool_use_id",
    "session_id",
    "uuid",
    "timestamp",
    "isSynthetic",
}


def assistant_text(event: dict[str, object]) -> tuple[str, str] | None:
    message = event.get("message")
    if not isinstance(message, dict):
        return None
    request, blocks = message.get("id"), message.get("content")
    if (
        message.get("role") != "assistant"
        or message.get("type") != "message"
        or not isinstance(model := message.get("model"), str)
        or not model.strip()
        or model == "<synthetic>"
        or "stop_reason" not in message
        or message["stop_reason"] is not None
        or not isinstance(request, str)
        or not request.strip()
        or not isinstance(blocks, list)
        or len(blocks) != 1
        or not isinstance(blocks[0], dict)
        or blocks[0].get("type") != "text"
        or not isinstance(text := blocks[0].get("text"), str)
        or not text.strip()
        or any(
            key in event
            for key in ("error", "aborted", "is_api_error_message", "isSynthetic", "isReplay")
        )
    ):
        return None
    return request, text


class ClaudeContinuation:
    def __init__(self, lifecycle: ClaudeInputLifecycle) -> None:
        self.lifecycle = lifecycle
        self.active = False
        self._after_replay = False
        self._assistant_seen = False
        self._previous_request: str | None = None
        self._first_request: str | None = None
        self._prefix: str = ""
        self._prefix_id: str | None = None
        self._reply: str | None = None
        self._seen: set[str] = {lifecycle.initial_uuid}

    def fresh_identity(self, identity: object) -> bool:
        return isinstance(identity, str) and identity not in self._seen and is_event_uuid(identity)

    def observe(self, event: dict[str, object], *, eligible: bool) -> bool:
        """Consume only a proven reminder. All other events keep their usual checks."""
        previous, self._previous_request = self._previous_request, None
        kind, identity = event.get("type"), event.get("uuid")
        # A reply seen before the replay cannot prove a new answer, even
        # under a different event UUID. Only the first assistant may qualify.
        first_assistant = kind == "assistant" and not self._assistant_seen
        if kind == "assistant":
            self._assistant_seen = True
        after_replay = self._after_replay
        self._after_replay = (
            kind == "user"
            and identity == self.lifecycle.initial_uuid
            and event.get("isReplay") is True
        )
        fresh = False
        if isinstance(identity, str) and self.fresh_identity(identity):
            self._seen.add(identity)
            fresh = True
        parent = self.lifecycle.initial_uuid
        bound = event.get("user_message_uuid") == parent and event.get("user_message_uuids") == [
            parent
        ]
        main = (
            event.get("session_id") == self.lifecycle.session_id
            and "parent_tool_use_id" in event
            and event["parent_tool_use_id"] is None
        )
        if self.active:
            if not fresh and (
                kind in ("assistant", "result", "command_lifecycle") or identity is not None
            ):
                raise ClaudeStreamError("claude continuation event identity is unverified")
            if kind == "assistant" and event.get("parent_tool_use_id") is None:
                answer = assistant_text(event)
                self._reply = (
                    answer[1]
                    if main
                    and answer
                    and answer[0] != self._first_request
                    and "user_message_uuid" not in event
                    and "user_message_uuids" not in event
                    else None
                )
            if kind == "result" and (
                self.lifecycle.history.get(parent) != ["queued", "started"]
                or not bound
                or event.get("session_id") != self.lifecycle.session_id
                or self._reply is None
                or event.get("result") != self._reply
                or event.get("terminal_reason") != "completed"
                or event.get("stop_reason") != "end_turn"
                or event.get("is_error") is not False
                or type(turns := event.get("num_turns")) is not int
                or turns < 2
            ):
                raise ClaudeStreamError("claude continuation result is unverified")
            return False
        if not (
            eligible
            and fresh
            and main
            and self.lifecycle.history.get(parent) == ["queued", "started"]
        ):
            return False
        if after_replay and first_assistant and bound and (answer := assistant_text(event)):
            self._previous_request, self._prefix = answer
            self._prefix_id = identity if isinstance(identity, str) else None
        if (
            previous is None
            or kind != "user"
            or event.keys() != _REMINDER_KEYS
            or event.get("isSynthetic") is not True
            or not is_native_timestamp(event.get("timestamp"))
            or not any(
                event["message"] == {"role": "user", "content": [{"type": "text", "text": text}]}
                for text in _REMINDERS
            )
        ):
            return False
        self._first_request = previous
        self.active = True
        return True

    def holds_for_result(self, message_id: str) -> bool:
        # The exact reminder precedes the first possible progress promotion.
        return self.active and message_id == self._prefix_id

    def visible_result(self) -> str:
        """Only after the original result matched the fresh assistant verbatim."""
        assert self.active and self._reply is not None
        prefix, tail = self._prefix.strip(), self._reply.strip()
        if tail.startswith(prefix):
            return tail
        # A fence split across requests can turn a quoted example into a command.
        # Keep the text verbatim, but never put a control line last after joining.
        text = f"{prefix}\n\n[Продолжение ответа Claude]\n\n{tail}"
        if tail.rsplit("\n", 1)[-1].lstrip().startswith("[["):
            text += "\n\n[Конец продолжения Claude]"
        if len(text) > MAX_CLAUDE_VISIBLE_CHARACTERS:
            raise ClaudeStreamError("claude continuation result exceeded its limit")
        return text

    def finish(self) -> None:
        if self.active and self.lifecycle.history.get(self.lifecycle.initial_uuid) != [
            "queued",
            "started",
            "completed",
        ]:
            raise ClaudeStreamError("claude continuation lifecycle is unverified")
