"""Consume one native auto-compaction summary as private CLI bookkeeping.

The summary body is opaque. It never supplies a receipt, an instruction, an
answer or an identifier. Evidence comes from the surrounding native events.
"""

from __future__ import annotations

from .claude_continuation import assistant_text
from .claude_input_lifecycle import ClaudeInputLifecycle, is_event_uuid, is_native_timestamp
from .claude_stream import ClaudeStreamError

_SYSTEM = {"type", "subtype", "uuid", "session_id"}
_COUNTS = {"pre_tokens", "post_tokens", "cumulative_dropped_tokens", "duration_ms"}
_HEADER = (
    "This session is being continued from a previous conversation that ran out of context. "
    "The summary below covers the earlier portion of the conversation.\n\n"
    "<system-reminder>\n<tools-used-before-summary>"
)


def _system_shape(event: dict[str, object], fields: set[str]) -> bool:
    expected = _SYSTEM | fields
    return event.keys() == expected or (
        event.keys() == expected | {"written_at"} and is_native_timestamp(event["written_at"])
    )


def _summary(event: dict[str, object]) -> bool:
    message = event.get("message")
    if not isinstance(message, dict) or message.keys() != {"role", "content"}:
        return False
    content = message["content"]
    return (
        event.keys()
        == {
            "type",
            "message",
            "parent_tool_use_id",
            "session_id",
            "uuid",
            "timestamp",
            "isSynthetic",
        }
        and event["type"] == "user"
        and event["isSynthetic"] is True
        and event["parent_tool_use_id"] is None
        and is_native_timestamp(event["timestamp"])
        and message["role"] == "user"
        and isinstance(content, list)
        and len(content) == 1
        and isinstance(content[0], dict)
        and content[0].keys() == {"type", "text"}
        and content[0]["type"] == "text"
        and isinstance(text := content[0]["text"], str)
        and text.startswith(_HEADER)
        and "</tools-used-before-summary>\n</system-reminder>\nSummary:\n" in text
    )


def _boundary(event: dict[str, object], parent: str, resume: bool) -> str | None:
    """Return the required summary UUID on resume or an empty anchor after tools."""
    info = event.get("compact_metadata")
    if (
        not _system_shape(event, {"logical_parent_uuid", "compact_metadata"})
        or event["type"] != "system"
        or event["subtype"] != "compact_boundary"
        or event["logical_parent_uuid"] != parent
        or not isinstance(info, dict)
        or info.get("trigger") != "auto"
        or any(type(info.get(k)) is not int or info[k] < 0 for k in _COUNTS)
        or not 0 < info["post_tokens"] < info["pre_tokens"]
        or info["cumulative_dropped_tokens"] < info["pre_tokens"] - info["post_tokens"]
    ):
        return None
    fields = _COUNTS | {"trigger"}
    if not resume:
        return "" if info.keys() == fields else None
    if info.keys() != fields | {"preserved_segment", "preserved_messages"}:
        return None
    segment = info["preserved_segment"]
    anchor = segment.get("anchor_uuid") if isinstance(segment, dict) else None
    if (
        not isinstance(anchor, str)
        or not is_event_uuid(anchor)
        or segment != {"head_uuid": parent, "tail_uuid": parent, "anchor_uuid": anchor}
        or info["preserved_messages"]
        != {"uuids": [parent], "all_uuids": [parent], "anchor_uuid": anchor}
    ):
        return None
    return anchor


class ClaudeCompaction:
    def __init__(self, lifecycle: ClaudeInputLifecycle):
        self.lifecycle = lifecycle
        self._seen = {lifecycle.initial_uuid}
        self._requests: set[str] = set()
        self._tools: set[str] = set()
        self._bound = False
        self._early_assistant = False
        self._awaiting_binding = False
        self._tool_result: str | None = None
        self._parent = ""
        self._anchor: str | None = None
        self._stage = ""
        self.active = False
        self._reply: str | None = None

    @property
    def in_progress(self) -> bool:
        return bool(self._stage) or self.active

    def observe(self, event: dict[str, object], *, eligible: bool, acknowledged: bool) -> bool:
        """Recognize status → success → optional verified replay → boundary → summary."""
        kind, identity = event.get("type"), event.get("uuid")
        parent = self.lifecycle.initial_uuid
        same = event.get("session_id") == self.lifecycle.session_id
        main = same and "parent_tool_use_id" in event and event["parent_tool_use_id"] is None
        bound = event.get("user_message_uuid") == parent and event.get("user_message_uuids") == [
            parent
        ]
        fresh = isinstance(identity, str) and is_event_uuid(identity) and identity not in self._seen
        if fresh:
            self._seen.add(str(identity))
        if self.active:
            self._after(event, fresh=fresh, main=main, bound=bound)
            return False
        previous, self._tool_result = self._tool_result, None
        stage, self._stage = self._stage, ""
        if kind == "assistant" and not acknowledged and event.get("parent_tool_use_id") is None:
            self._early_assistant = True
        if (
            not eligible
            or self._early_assistant
            or not same
            or self.lifecycle.history.get(parent) != ["queued", "started"]
        ):
            return False
        if stage == "replay" and main and event.get("isReplay") is True and identity == parent:
            # The caller checks the entire replay and persists it before the boundary.
            self._stage = "boundary"
            return False
        if not fresh:
            return False
        if (
            stage == "summary"
            and acknowledged
            and _summary(event)
            and self._anchor in ("", identity)
        ):
            self.active = True
            self._awaiting_binding = self._parent == parent
            return True
        if stage == "boundary" and acknowledged:
            self._anchor = _boundary(event, self._parent, self._parent == parent)
            if self._anchor is not None:
                self._stage = "summary"
            return False
        if kind == "system" and event.get("subtype") == "status":
            if (
                _system_shape(event, {"status", "compact_output_chars"})
                and event["status"] == "compacting"
                and type(event["compact_output_chars"]) is int
                and event["compact_output_chars"] == 0
                and (previous or (not acknowledged and not self._requests))
            ):
                self._parent = previous or parent
                self._stage = "compacting"
            elif (
                stage == "compacting"
                and _system_shape(event, {"status", "compact_result"})
                and event["status"] is None
                and event["compact_result"] == "success"
            ):
                self._stage = "replay" if self._parent == parent else "boundary"
            return False
        if main and acknowledged:
            self._track_tool(event, bound)
        return False

    def _track_tool(self, event: dict[str, object], bound: bool) -> None:
        message = event.get("message")
        if not isinstance(message, dict) or message.get("role") != event.get("type"):
            return
        blocks = message.get("content")
        if not isinstance(blocks, list) or not blocks:
            return
        if event["type"] == "assistant":
            request = message.get("id")
            if not isinstance(request, str) or not request:
                return
            if not self._requests:
                self._bound = bound
            self._requests.add(request)
            if self._bound:
                for block in blocks:
                    if (
                        isinstance(block, dict)
                        and block.get("type") == "tool_use"
                        and isinstance(tool := block.get("id"), str)
                        and tool
                    ):
                        self._tools.add(tool)
        elif event["type"] == "user" and all(
            isinstance(b, dict)
            and b.get("type") == "tool_result"
            and isinstance(b.get("tool_use_id"), str)
            and b["tool_use_id"] in self._tools
            for b in blocks
        ):
            self._tools.difference_update(b["tool_use_id"] for b in blocks)
            self._tool_result = str(event["uuid"])

    def _after(self, event: dict[str, object], *, fresh: bool, main: bool, bound: bool) -> None:
        kind = event["type"]
        if not fresh and (kind in ("assistant", "result", "command_lifecycle") or "uuid" in event):
            raise ClaudeStreamError("claude compaction event identity is unverified")
        if kind == "assistant" and event.get("parent_tool_use_id") is None:
            answer = assistant_text(event)
            unbound = "user_message_uuid" not in event and "user_message_uuids" not in event
            if not main or not (bound if self._awaiting_binding else unbound):
                raise ClaudeStreamError("claude compaction response is unverified")
            self._awaiting_binding = False
            self._reply = answer[1] if answer and answer[0] not in self._requests else None
        if kind == "result" and (
            self.lifecycle.history.get(self.lifecycle.initial_uuid) != ["queued", "started"]
            or event.get("session_id") != self.lifecycle.session_id
            or not bound
            or self._reply is None
            or event.get("result") != self._reply
            or event.get("terminal_reason") != "completed"
            or event.get("stop_reason") != "end_turn"
            or event.get("is_error") is not False
            or type(turns := event.get("num_turns")) is not int
            or turns < (2 if self._parent == self.lifecycle.initial_uuid else 3)
        ):
            raise ClaudeStreamError("claude compaction result is unverified")

    def finish(self) -> None:
        if self.active and self.lifecycle.history.get(self.lifecycle.initial_uuid) != [
            "queued",
            "started",
            "completed",
        ]:
            raise ClaudeStreamError("claude compaction lifecycle is unverified")
