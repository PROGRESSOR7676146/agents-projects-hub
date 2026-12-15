from __future__ import annotations

import unittest
from dataclasses import replace

from hermes_codex_router.ingress_decisions import (
    ControlCommandDecision,
    EmergencyStopDecision,
    IgnoreDecision,
    IngressDecisionContext,
    PassiveForwardDecision,
    ProductiveRouteDecision,
    decide_ingress,
)
from hermes_codex_router.telegram import IncomingAttachment, TopicMessage


class IngressDecisionTests(unittest.TestCase):
    usernames = {
        "codex": "example_codex_bot",
        "gemini": "example_gemini_bot",
        "opencode": "example_opencode_bot",
    }

    def context(
        self,
        *,
        active_agent_id: str = "codex",
        queue_enabled_agent_ids: frozenset[str] = frozenset({"codex", "gemini"}),
        managed_external_agent_ids: frozenset[str] = frozenset({"opencode"}),
    ) -> IngressDecisionContext:
        return IngressDecisionContext(
            active_agent_id=active_agent_id,
            usernames=self.usernames,
            hub_username="example_hub_bot",
            managed_external_agent_ids=managed_external_agent_ids,
            queue_enabled_agent_ids=queue_enabled_agent_ids,
        )

    @staticmethod
    def message(
        text: str,
        *,
        reply_to_username: str | None = None,
        is_forwarded: bool = False,
        attachments: tuple[IncomingAttachment, ...] = (),
        unavailable_materials: tuple[str, ...] = (),
        message_id: int = 1,
    ) -> TopicMessage:
        return TopicMessage(
            update_id=message_id,
            message_id=message_id,
            chat_id=-1001234567890,
            thread_id=77,
            chat_title="Example",
            sender_id=42,
            text=text,
            reply_to_username=reply_to_username,
            is_forwarded=is_forwarded,
            attachments=attachments,
            unavailable_materials=unavailable_materials,
        )

    def test_one_recipient_despite_reply_mentions_or_old_batch(self) -> None:
        for text in (
            "hi",
            "ask @example_gemini_bot and @example_opencode_bot",
            "@example_gemini_bot check",
        ):
            decision = decide_ingress(
                self.message(text, reply_to_username="example_gemini_bot"),
                self.context(),
            )
            assert isinstance(decision, ProductiveRouteDecision)
            self.assertEqual(decision.prompt_target_id, "codex")
            self.assertEqual(decision.prompt_text, text)
            self.assertEqual(
                decision.admission, "reject_old_address" if text.startswith("@") else "accept"
            )

    def test_unknown_mentions_fall_back_to_active_agent(self) -> None:
        decision = decide_ingress(self.message("ask @someone_else to check this"), self.context())

        assert isinstance(decision, ProductiveRouteDecision)
        self.assertEqual(decision.prompt_target_id, "codex")
        self.assertEqual(decision.admission, "accept")

    def test_native_goal_is_refused_only_for_claude_targets(self) -> None:
        context = replace(
            self.context(active_agent_id="gemini"), claude_agent_ids=frozenset({"gemini"})
        )
        for text in ("/goal ship the release", "/goal", "/GOAL@example_hub_bot finish"):
            with self.subTest(text=text):
                decision = decide_ingress(self.message(text), context)
                assert isinstance(decision, ProductiveRouteDecision)
                self.assertEqual(decision.admission, "reject_native_goal")
        for text, active in (("/goal ship", "codex"), ("set a /goal later", "gemini")):
            with self.subTest(text=text, active=active):
                decision = decide_ingress(
                    self.message(text), replace(context, active_agent_id=active)
                )
                assert isinstance(decision, ProductiveRouteDecision)
                self.assertEqual(decision.admission, "accept")

    def test_hub_mention_is_removed_before_provider_routing(self) -> None:
        decision = decide_ingress(
            self.message("@example_hub_bot @example_codex_bot inspect this"),
            self.context(),
        )

        assert isinstance(decision, ProductiveRouteDecision)
        self.assertEqual(decision.prompt_target_id, "codex")
        self.assertEqual(decision.prompt_text, "inspect this")

    def test_old_queue_or_reply_never_selects_a_different_recipient(self) -> None:
        for active in ("gemini", "codex"):
            decision = decide_ingress(
                self.message("second part", reply_to_username="example_gemini_bot"),
                self.context(active_agent_id=active),
            )
            assert isinstance(decision, ProductiveRouteDecision)
            self.assertEqual(decision.prompt_target_id, active)

    def test_forward_is_passive_before_stop_or_command(self) -> None:
        for text in ("/stop", "/status"):
            with self.subTest(text=text):
                decision = decide_ingress(
                    self.message(text, is_forwarded=True),
                    self.context(),
                )
                assert isinstance(decision, PassiveForwardDecision)

    def test_stop_is_an_emergency_decision_when_not_forwarded(self) -> None:
        decision = decide_ingress(self.message("/STOP@example_hub_bot"), self.context())

        assert isinstance(decision, EmergencyStopDecision)
        self.assertEqual(decision.admission, "accept")

    def test_command_with_material_is_rejected_as_control_command(self) -> None:
        attachment = IncomingAttachment(
            kind="document",
            file_id="file-example",
            file_unique_id="unique-example",
            file_name="example.txt",
            mime_type="text/plain",
            file_size=12,
        )
        decision = decide_ingress(
            self.message("/status", attachments=(attachment,)),
            self.context(),
        )

        assert isinstance(decision, ControlCommandDecision)
        self.assertEqual(decision.command.name, "status")
        self.assertEqual(decision.admission, "reject_material")

    def test_external_recipient_has_no_second_local_dispatch(self) -> None:
        for text in ("hello", "@example_codex_bot hello"):
            decision = decide_ingress(
                self.message(text),
                self.context(active_agent_id="opencode"),
            )
            if text.startswith("@"):
                assert isinstance(decision, ProductiveRouteDecision)
                self.assertEqual(decision.admission, "reject_old_address")
            else:
                self.assertIsInstance(decision, IgnoreDecision)

    def test_context_and_unknown_commands_keep_productive_command_metadata(self) -> None:
        context = decide_ingress(self.message("/context antigravity 8"), self.context())
        unknown = decide_ingress(self.message("/unknown request"), self.context())

        assert isinstance(context, ProductiveRouteDecision)
        self.assertIsNotNone(context.parsed_command)
        assert context.parsed_command is not None
        self.assertEqual(context.parsed_command.name, "context")
        assert isinstance(unknown, ProductiveRouteDecision)
        self.assertIsNotNone(unknown.parsed_command)
        assert unknown.parsed_command is not None
        self.assertEqual(unknown.parsed_command.name, "unknown")

    def test_any_command_with_material_is_rejected_as_control_command(self) -> None:
        attachment = IncomingAttachment(
            kind="document",
            file_id="file-example",
            file_unique_id="unique-example",
            file_name="example.txt",
            mime_type="text/plain",
            file_size=12,
        )
        for text in ("/context", "/unknown request"):
            with self.subTest(text=text):
                decision = decide_ingress(
                    self.message(text, attachments=(attachment,)), self.context()
                )
                assert isinstance(decision, ControlCommandDecision)
                self.assertEqual(decision.admission, "reject_material")

    def test_empty_local_provider_mention_is_rejected_without_admission(self) -> None:
        decision = decide_ingress(
            self.message("@example_codex_bot"),
            self.context(),
        )

        assert isinstance(decision, ProductiveRouteDecision)
        self.assertEqual(decision.prompt_target_id, "codex")
        self.assertEqual(decision.admission, "reject_empty_request")
        self.assertEqual(decision.prompt_text, "")

    def test_inline_and_queue_do_not_fan_out(self) -> None:
        for queued in (frozenset({"codex"}), frozenset()):
            decision = decide_ingress(
                self.message("ask @example_gemini_bot and @example_codex_bot"),
                self.context(queue_enabled_agent_ids=queued),
            )
            assert isinstance(decision, ProductiveRouteDecision)
            self.assertEqual(decision.prompt_target_id, "codex")
            self.assertEqual(decision.admission, "accept")

    def test_inline_local_target_requires_root_and_rejects_material(self) -> None:
        attachment = IncomingAttachment(
            kind="document",
            file_id="file-example",
            file_unique_id="unique-example",
            file_name="example.txt",
            mime_type="text/plain",
            file_size=12,
        )
        decision = decide_ingress(
            self.message("@example_gemini_bot inspect this", attachments=(attachment,)),
            self.context(active_agent_id="gemini", queue_enabled_agent_ids=frozenset({"codex"})),
        )

        assert isinstance(decision, ProductiveRouteDecision)
        self.assertEqual(decision.prompt_target_id, "gemini")
        self.assertTrue(decision.requires_inline_root)
        self.assertEqual(decision.admission, "reject_material_inline")

    def test_material_only_message_uses_productive_fallback_text(self) -> None:
        attachment = IncomingAttachment(
            kind="document",
            file_id="file-example",
            file_unique_id="unique-example",
            file_name="example.txt",
            mime_type="text/plain",
            file_size=12,
        )
        decision = decide_ingress(
            self.message("", attachments=(attachment,)),
            self.context(),
        )

        assert isinstance(decision, ProductiveRouteDecision)
        self.assertEqual(decision.prompt_target_id, "codex")
        self.assertEqual(decision.admission, "accept")
        self.assertEqual(decision.prompt_text, "Review the attached Telegram material.")


if __name__ == "__main__":
    unittest.main()
