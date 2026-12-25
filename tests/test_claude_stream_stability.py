"""Reduced native Claude Code 2.1.332 streams with a fictional upstream."""

from __future__ import annotations

import json
import unittest
import uuid

from hermes_codex_router import claude_corrections
from hermes_codex_router.claude_corrections import (
    ClaudeCorrectionCallbacks,
    ClaudeCorrectionInput,
    ClaudeInputFrame,
)
from hermes_codex_router.claude_host_profile import host_event_policy
from hermes_codex_router.claude_stream import (
    ClaudeStreamError,
    ClaudeStreamReader,
    ClaudeTerminalFailure,
    parse_claude_stream,
)
from tests.claude_image_request_contract import IMAGE_BASE64

SESSION = "00000000-0000-4000-8000-000000000001"
FOREIGN = str(uuid.UUID(int=2, version=4))


def native_event(kind: str, **fields: object) -> dict:
    return {"type": kind, "session_id": SESSION, "uuid": str(uuid.uuid4()), **fields}


def permission_denial(input_uuid: str) -> dict:
    return native_event(
        "result",
        subtype="success",
        is_error=True,
        api_error_status=403,
        api_error_type="permission_error",
        terminal_reason="api_error",
        user_message_uuid=input_uuid,
        user_message_uuids=[input_uuid],
        result="Example organization denied Claude Code access.",
    )


USAGE_CREDITS = (
    "API Error: Request rejected (429) · Usage credits are required for this model. "
    "(reset after 1s)"
)


def usage_credit_message(input_uuid: str) -> dict:
    """The CLI's synthetic assistant record of a refused first request."""
    return native_event(
        "assistant",
        parent_tool_use_id=None,
        is_api_error_message=True,
        api_error_status=429,
        api_error_type="rate_limit_error",
        error="rate_limit",
        user_message_uuid=input_uuid,
        user_message_uuids=[input_uuid],
        message={"model": "<synthetic>", "content": [{"type": "text", "text": USAGE_CREDITS}]},
    )


def usage_credit_refusal(input_uuid: str) -> dict:
    return native_event(
        "result",
        subtype="success",
        is_error=True,
        api_error_status=429,
        api_error_type="rate_limit_error",
        terminal_reason="api_error",
        user_message_uuid=input_uuid,
        user_message_uuids=[input_uuid],
        result=USAGE_CREDITS,
    )


def image_events() -> tuple[dict, dict, dict]:
    tool = "toolu_example_read"
    read = native_event(
        "assistant",
        parent_tool_use_id=None,
        message={
            "role": "assistant",
            "content": [
                {
                    "type": "tool_use",
                    "name": "Read",
                    "id": tool,
                    "input": {"file_path": "example.png"},
                }
            ],
        },
    )
    image = native_event(
        "user",
        parent_tool_use_id=None,
        message={
            "role": "user",
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": tool,
                    "content": [
                        {
                            "type": "image",
                            "source": {
                                "type": "base64",
                                "data": IMAGE_BASE64[0],
                                "media_type": "image/png",
                            },
                        }
                    ],
                }
            ],
        },
        tool_use_result={
            "type": "image",
            "file": {
                "dimensions": {
                    "originalWidth": 3000,
                    "originalHeight": 2000,
                    "displayWidth": 2000,
                    "displayHeight": 1333,
                }
            },
        },
    )
    note = native_event(
        "user",
        parent_tool_use_id=None,
        isSynthetic=True,
        timestamp="2026-01-01T00:00:00Z",
        message={
            "role": "user",
            "content": [
                {
                    "type": "text",
                    "text": "[Image: original 3000x2000, displayed at 2000x1333. "
                    "Multiply coordinates by 1.50 to map to original image.]",
                }
            ],
        },
    )
    return read, image, note


class ClaudeStreamStabilityTests(unittest.TestCase):
    def setUp(self) -> None:
        self.receipts: list[str] = []
        self.channel = ClaudeCorrectionInput(
            "Example prompt",
            SESSION,
            ClaudeCorrectionCallbacks(
                prepare=lambda _: None,
                claim=lambda: None,
                receipt=lambda identifier, _: self.receipts.append(identifier),
                result=lambda _: None,
            ),
        )
        self.identifier = self.channel.initial.uuid
        self.reader = ClaudeStreamReader(
            expected_session_id=SESSION,
            correction_input=self.channel,
            event_policy=host_event_policy,
        )

    def lifecycle(self, state: str, **fields: object) -> dict:
        return native_event(
            "command_lifecycle",
            **{
                "state": state,
                "command_uuid": self.identifier,
                **fields,
            },
        )

    def feed(self, *events: dict) -> None:
        for event in events:
            self.reader.feed((json.dumps(event) + "\n").encode())

    def replay(self) -> dict:
        return {**json.loads(self.channel.initial_data), "isReplay": True}

    def begin(self) -> None:
        self.feed(self.lifecycle("queued"), self.lifecycle("started"), self.replay())

    def finish(self, *, returncode: int = 0) -> str:
        return parse_claude_stream(
            self.reader.finish(),
            expected_session_id=SESSION,
            event_policy=host_event_policy,
            returncode=returncode,
        ).text

    def test_exact_access_denial_accepts_cancel_before_or_after_result(self) -> None:
        for cancel_first in (True, False):
            with self.subTest(cancel_first=cancel_first):
                self.setUp()
                self.begin()
                self.feed(
                    native_event(
                        "assistant",
                        parent_tool_use_id=None,
                        is_api_error_message=True,
                        api_error_status=403,
                        api_error_type="permission_error",
                        error="authentication_failed",
                        user_message_uuid=self.identifier,
                        user_message_uuids=[self.identifier],
                        message={
                            "model": "<synthetic>",
                            "content": [{"type": "text", "text": "Example typed error"}],
                        },
                    )
                )
                ordered = [self.lifecycle("cancelled"), permission_denial(self.identifier)]
                self.feed(*(ordered if cancel_first else reversed(ordered)))
                with self.assertRaises(ClaudeTerminalFailure) as failure:
                    self.finish(returncode=1)
                self.assertEqual(failure.exception.code, "claude_provider_access_denied")
                self.assertIn("HTTP 403", failure.exception.public_message)
                self.assertNotIn("Example", failure.exception.public_message)
                self.assertEqual(self.receipts, [self.identifier])

    def test_any_bound_http_refusal_before_work_is_terminal(self) -> None:
        cases = (
            (429, "rate_limit_error", "rate_limit", USAGE_CREDITS, "claude_model_unavailable"),
            (
                429,
                "rate_limit_error",
                "rate_limit",
                "Request rejected (429)",
                "claude_rate_limited",
            ),
            (404, "not_found_error", "model_not_found", "Example", "claude_model_not_found"),
            (529, "overloaded_error", "overloaded", "Example", "claude_provider_overloaded"),
            (400, None, "invalid_request", "Example", "claude_provider_failure"),
        )
        for status, kind, error, text, code in cases:
            for cancel_first in (True, False):
                with self.subTest(status=status, code=code, cancel_first=cancel_first):
                    self.setUp()
                    self.begin()
                    typed = {} if kind is None else {"api_error_type": kind}
                    synthetic = usage_credit_message(self.identifier)
                    synthetic.pop("api_error_type")
                    synthetic.update(api_error_status=status, error=error, **typed)
                    synthetic["message"]["content"][0]["text"] = text
                    refusal = usage_credit_refusal(self.identifier)
                    refusal.pop("api_error_type")
                    refusal.update(api_error_status=status, result=text, **typed)
                    self.feed(synthetic)
                    ordered = [self.lifecycle("cancelled"), refusal]
                    self.feed(*(ordered if cancel_first else reversed(ordered)))
                    with self.assertRaises(ClaudeTerminalFailure) as failure:
                        self.finish(returncode=1)
                    self.assertEqual(failure.exception.code, code)
                    if code == "claude_model_unavailable":
                        # The provider's own vetted sentence explains a model refusal.
                        reason = failure.exception.provider_reason
                        self.assertIsNotNone(reason)
                        self.assertIn(f"«{reason}»", failure.exception.public_message)
                        self.assertNotIn("API Error", failure.exception.public_message)
                    else:
                        self.assertIsNone(failure.exception.provider_reason)
                        # Unvetted provider text, even for a model refusal, is not quoted.
                        self.assertNotIn("Ответ провайдера", failure.exception.public_message)
                    self.assertEqual(self.receipts, [self.identifier])

    def test_model_refusal_copy_names_the_model_choice(self) -> None:
        self.begin()
        self.feed(usage_credit_message(self.identifier), usage_credit_refusal(self.identifier))
        self.feed(self.lifecycle("cancelled"))
        with self.assertRaises(ClaudeTerminalFailure) as failure:
            self.finish(returncode=1)
        self.assertIn("модель", failure.exception.public_message)
        self.assertIn("/model", failure.exception.public_message)

    def test_activity_after_accepted_cancellation_still_fails_closed(self) -> None:
        for cancel_first in (True, False):
            with self.subTest(cancel_first=cancel_first):
                self.setUp()
                self.begin()
                self.feed(usage_credit_message(self.identifier))
                ordered = [self.lifecycle("cancelled"), usage_credit_refusal(self.identifier)]
                self.feed(*(ordered if cancel_first else reversed(ordered)))
                with self.assertRaises(ClaudeStreamError):
                    self.feed(native_event("assistant", message={"content": []}))
                    self.finish(returncode=1)

    def test_named_usage_limit_outranks_the_model_credit_text(self) -> None:
        events = (
            native_event(
                "rate_limit_event",
                rate_limit_info={"status": "rejected", "rateLimitType": "five_hour"},
            ),
            usage_credit_refusal(self.identifier),
        )
        for limit_rejected in (True, False):
            with self.subTest(limit_rejected=limit_rejected):
                output = "".join(
                    json.dumps(event) + "\n" for event in events[0 if limit_rejected else 1 :]
                )
                with self.assertRaises(ClaudeTerminalFailure) as failure:
                    parse_claude_stream(output, expected_session_id=SESSION, returncode=1)
                self.assertEqual(
                    failure.exception.code,
                    "claude_quota_exhausted" if limit_rejected else "claude_model_unavailable",
                )

    def test_http_refusal_after_model_work_stays_unverified(self) -> None:
        self.begin()
        self.feed(image_events()[0])
        with self.assertRaises(ClaudeStreamError):
            self.feed(
                usage_credit_message(self.identifier),
                usage_credit_refusal(self.identifier),
                self.lifecycle("cancelled"),
            )
            self.finish(returncode=1)

    def test_cancellation_requires_confirmed_single_input_and_exact_denial_without_work(
        self,
    ) -> None:
        for mismatch in (
            "no_result",
            "success",
            "foreign_result",
            "foreign_result_event",
            "result_uuid_reused",
            "foreign_session",
            "foreign_command",
            "foreign_owner",
            "duplicate",
            "missing_receipt",
            "duplicate_uuid",
            "bad_uuid",
            "earlier_work",
            "earlier_hook",
            "wrong_reason",
            "invalid_error_type",
            "pending_correction",
        ):
            with self.subTest(mismatch=mismatch):
                self.setUp()
                queued = self.lifecycle("queued")
                self.feed(queued, self.lifecycle("started"))
                if mismatch != "missing_receipt":
                    self.feed(self.replay())
                if mismatch == "earlier_work":
                    self.feed(image_events()[0])
                if mismatch == "earlier_hook":
                    self.feed(native_event("system", subtype="hook_started"))
                if mismatch == "pending_correction":
                    self.channel.callbacks.claim = lambda: ClaudeInputFrame(
                        FOREIGN, SESSION, "Example correction"
                    )
                    self.assertIsNotNone(self.channel.poll())
                cancel = self.lifecycle(
                    "cancelled",
                    **{
                        "foreign_session": {"session_id": FOREIGN},
                        "foreign_command": {"command_uuid": FOREIGN},
                        "duplicate_uuid": {"uuid": queued["uuid"]},
                        "bad_uuid": {"uuid": "not-a-uuid"},
                    }.get(mismatch, {}),
                )
                result = permission_denial(self.identifier)
                if mismatch == "foreign_result_event":
                    result["uuid"] = self.identifier
                if mismatch == "result_uuid_reused":
                    result["uuid"] = cancel["uuid"]
                if mismatch == "foreign_result":
                    result["user_message_uuid"] = FOREIGN
                if mismatch == "foreign_owner":
                    result["parent_tool_use_id"] = "toolu_foreign"
                if mismatch == "wrong_reason":
                    result["terminal_reason"] = "interrupted"
                if mismatch == "invalid_error_type":
                    result["api_error_type"] = "Not an identifier"
                if mismatch == "success":
                    result.update(is_error=False, api_error_status=None, result="Example success")
                with self.assertRaises(ClaudeStreamError):
                    self.feed(cancel)
                    if mismatch == "duplicate":
                        self.feed(self.lifecycle("cancelled"))
                    if mismatch != "no_result":
                        self.feed(result)
                    self.finish()

    def test_read_image_metadata_does_not_replace_receipt_or_terminal_result(self) -> None:
        self.begin()
        self.feed(*image_events())
        self.assertEqual(self.receipts, [self.identifier])
        self.assertFalse(self.reader.terminal_seen)
        with self.assertRaises(ClaudeStreamError):
            self.reader.finish()

    def test_native_read_image_metadata_allows_exact_terminal_success(self) -> None:
        self.begin()
        self.feed(*image_events())
        self.feed(native_event("result", subtype="success", is_error=False, result="Example final"))
        self.feed(self.lifecycle("completed"))
        self.assertEqual(self.finish(), "Example final")
        self.assertEqual(self.receipts, [self.identifier])

    def test_synthetic_subagent_data_can_never_replace_main_input_or_result(self) -> None:
        self.begin()
        _, _, note = image_events()
        note["parent_tool_use_id"] = "toolu_example_child"
        self.feed(note)
        self.assertEqual(self.receipts, [self.identifier])
        self.assertFalse(self.reader.terminal_seen)
        self.feed(native_event("result", subtype="success", is_error=False, result="Example final"))
        self.assertEqual(self.finish(), "Example final")

    def test_refused_synthetic_event_reports_only_bounded_context(self) -> None:
        """Same shape as the field failure, by four invented event orders.

        They show the shape alone cannot name its source. All stay refused.
        """
        shape = (
            "claude synthetic user event is unverified [event type=user content=list:text "
            "synthetic=true parent=null keys=isSynthetic,message,parent_tool_use_id,"
            "session_id,timestamp,type,uuid input inputs=1 receipts=1 results=0 "
        )
        for case, context in (
            (
                "tool",
                "expected=no match=no note=no blocks=one id=fresh after=user "
                "displaced=no compact=no]",
            ),
            (
                "compact",
                "expected=no match=no note=no blocks=one id=fresh after=compact_boundary "
                "displaced=no compact=yes]",
            ),
            (
                "child",
                "expected=no match=no note=no blocks=one id=fresh after=user "
                "displaced=no compact=yes]",
            ),
            (
                "displaced",
                "expected=no match=no note=yes blocks=one id=fresh after=system "
                "displaced=yes compact=no]",
            ),
        ):
            with self.subTest(case=case):
                self.setUp()
                self.begin()
                read, image, note = image_events()
                if case == "tool":
                    read["message"]["content"][0]["name"] = "ExamplePrivateTool"
                    self.feed(read, image)
                elif case == "compact":
                    self.feed(native_event("system", subtype="compact_boundary"))
                elif case == "child":
                    child = {
                        **note,
                        "uuid": str(uuid.uuid4()),
                        "parent_tool_use_id": "toolu_example_parent",
                    }
                    self.feed(native_event("system", subtype="compact_boundary"), child)
                else:
                    self.feed(read, image, native_event("system", subtype="status"))
                if case != "displaced":
                    note["message"]["content"][0]["text"] = "Example private text"
                with self.assertRaises(ClaudeStreamError) as raised:
                    self.feed(note)
                detail = str(raised.exception)
                self.assertEqual(detail, shape + context)
                for value in ("rivate", SESSION, note["uuid"], self.identifier):
                    self.assertNotIn(value, detail)
                self.assertFalse(self.reader.terminal_seen)

    def test_refusal_never_names_a_tool_with_single_or_serial_corrections(self) -> None:
        """The detail depends on protocol shape and counts, never on the tool used."""
        # Builds without serial corrections accept one and have no limit constant.
        limit = getattr(claude_corrections, "MAX_CORRECTIONS", 1)
        path = "/home/example/private.txt"
        for corrections in (0, 1, 2):
            for name in (
                "Agent",
                "Bash",
                "Read",
                "Skill",
                "Task",
                "ExamplePrivateTool",
                "mcp__example__private_lookup",
            ):
                with self.subTest(corrections=corrections, name=name):
                    self.setUp()
                    self.begin()
                    self.channel.callbacks.claim = lambda: ClaudeInputFrame(
                        str(uuid.uuid4()), SESSION, "Example private correction"
                    )
                    for _ in range(corrections):
                        data = self.channel.poll()
                        if data is not None:
                            self.feed({**json.loads(data), "isReplay": True})
                    inputs = 1 + min(corrections, limit)
                    self.assertEqual(len(self.channel.frames), inputs)
                    read, _, note = image_events()
                    block = read["message"]["content"][0]
                    block.update(name=name, input={"file_path": path})
                    note["message"]["content"][0]["text"] = f"{name} {path}"
                    note[name] = path
                    self.feed(read)
                    with self.assertRaises(ClaudeStreamError) as raised:
                        self.feed(note)
                    detail = str(raised.exception)
                    # One exact text for every tool name: nothing can depend on it.
                    self.assertEqual(
                        detail,
                        "claude synthetic user event is unverified [event type=user "
                        "content=list:text synthetic=true parent=null keys=isSynthetic,message,"
                        "parent_tool_use_id,session_id,timestamp,type,uuid,+1 "
                        f"input inputs={inputs} receipts={inputs} results=0 "
                        "expected=no match=no note=no blocks=one id=fresh after=assistant "
                        "displaced=no compact=no]",
                    )
                    identifiers = (frame.uuid for frame in self.channel.frames)
                    for value in (name, path, "rivate", SESSION, note["uuid"], *identifiers):
                        self.assertNotIn(value, detail)
                    self.assertFalse(self.reader.terminal_seen)

    def test_foreign_synthetic_or_unbound_image_metadata_retains_uncertainty(self) -> None:
        for mismatch in (
            "missing_read",
            "missing_result",
            "wrong_tool",
            "foreign_owner",
            "foreign_session",
            "replay",
            "claimed_input_uuid",
            "wrong_scale",
            "duplicate",
            "later",
            "wrong_dimensions",
            "missing_receipt",
        ):
            with self.subTest(mismatch=mismatch):
                self.setUp()
                if mismatch != "missing_receipt":
                    self.begin()
                read, image, note = image_events()
                if mismatch == "wrong_tool":
                    read["message"]["content"][0]["name"] = "Other"
                if mismatch == "wrong_dimensions":
                    image["tool_use_result"]["file"]["dimensions"]["displayHeight"] = 1300
                if mismatch != "missing_read":
                    self.feed(read)
                if mismatch != "missing_result":
                    self.feed(image)
                note.update(
                    {
                        "foreign_owner": {"parent_tool_use_id": "toolu_foreign"},
                        "foreign_session": {"session_id": FOREIGN},
                        "replay": {"isReplay": True},
                        "claimed_input_uuid": {"uuid": self.identifier},
                    }.get(mismatch, {})
                )
                if mismatch == "wrong_scale":
                    note["message"]["content"][0]["text"] = "Example forged note"
                if mismatch == "later":
                    self.feed(native_event("system", subtype="example"))
                with self.assertRaises(ClaudeStreamError):
                    self.feed(note)
                    if mismatch == "duplicate":
                        self.feed(note)
