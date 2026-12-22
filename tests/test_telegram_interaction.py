from __future__ import annotations

import unittest

from hermes_codex_router.telegram_interaction import (
    TLIVE_APPROVAL_ONLY_MARKER,
    claude_system_prompt,
    telegram_contract_checkpoint,
    telegram_contract_version,
    telegram_developer_instructions,
    telegram_turn_prompt,
    telegram_user_turn_prompt,
)


class TelegramInteractionPromptTests(unittest.TestCase):
    def test_v3_rollout_covers_runtimes_with_interim_delivery(self) -> None:
        self.assertEqual(telegram_contract_version("codex"), 3)
        self.assertEqual(telegram_contract_version("claude"), 3)
        self.assertEqual(telegram_contract_version("opencode"), 1)
        self.assertEqual(telegram_contract_version("antigravity"), 3)
        self.assertEqual(telegram_contract_version("hermes"), 1)

    def test_only_claude_preserves_the_prior_checkpoint_for_rollback(self) -> None:
        self.assertIsNone(telegram_contract_checkpoint("claude"))
        for runtime in ("codex", "opencode", "antigravity", "hermes"):
            with self.subTest(runtime=runtime):
                self.assertEqual(
                    telegram_contract_checkpoint(runtime), telegram_contract_version(runtime)
                )

    def test_choice_rule_reaches_full_contract_and_reminder(self) -> None:
        for runtime in ("codex", "claude", "antigravity"):
            for new_session in (True, False):
                prompt = telegram_developer_instructions(runtime=runtime, new_session=new_session)
                with self.subTest(runtime=runtime, new_session=new_session):
                    self.assertIn("«Свой вариант»", prompt)
                    self.assertIn("2–5", prompt)

    def test_codex_asks_for_missing_information_in_a_delivered_turn(self) -> None:
        for new_session in (True, False):
            with self.subTest(new_session=new_session):
                prompt = telegram_developer_instructions(runtime="codex", new_session=new_session)
                self.assertIn("ask in your final reply", prompt)
                self.assertIn("request_user_input", prompt)
                self.assertIn("next turn", prompt)
                self.assertIn("An empty tool result", prompt)
                self.assertIn("Never turn permission requests into chat choices", prompt)
                self.assertIn("[[choices:", prompt)
                claude = telegram_developer_instructions(runtime="claude", new_session=new_session)
                self.assertNotIn("request_user_input", claude)

    def test_new_session_receives_full_contract_and_provider_note(self) -> None:
        prompt = telegram_developer_instructions(runtime="codex", new_session=True)

        self.assertIn("TELEGRAM INTERACTION CONTRACT v3", prompt)
        self.assertIn("Telegram", prompt)
        self.assertIn("commentary", prompt)
        self.assertIn("Do not switch into a provider-specific plan-only mode", prompt)
        self.assertIn("Within the first minute or two of a new request", prompt)
        self.assertIn("what you will and will not do", prompt)
        self.assertIn("at least every ten minutes", prompt)
        self.assertNotIn("when your runtime can publish", prompt)
        self.assertIn("For substantial work with findings", prompt)
        self.assertIn("simple work needs only a short answer", prompt)

    def test_claude_receives_the_same_early_understanding_contract_as_codex(self) -> None:
        full = telegram_developer_instructions(runtime="claude", new_session=True)
        reminder = telegram_developer_instructions(runtime="claude", new_session=False)
        self.assertIn("TELEGRAM INTERACTION CONTRACT v3", full)
        self.assertIn("Within the first minute or two of a new request", full)
        self.assertIn("TELEGRAM TRANSPORT REMINDER v3", reminder)
        self.assertIn("never work silently until the final answer", reminder)
        self.assertIn("before your first tool call", reminder)
        for runtime in ("opencode",):
            prompt = telegram_developer_instructions(runtime=runtime, new_session=True)
            self.assertIn("TELEGRAM INTERACTION CONTRACT v1", prompt)
            self.assertNotIn("Within the first minute", prompt)

    def test_claude_turns_carry_cost_aware_working_practice(self) -> None:
        for new_session in (True, False):
            prompt = telegram_developer_instructions(runtime="claude", new_session=new_session)
            self.assertIn("CLAUDE NOTE", prompt)
            self.assertIn("one task per session", prompt)
            self.assertIn("/new", prompt)
            self.assertIn("rather than repeated polling", prompt)
        self.assertNotIn(
            "CLAUDE NOTE", telegram_developer_instructions(runtime="codex", new_session=True)
        )

    def test_claude_system_prompt_is_always_the_full_contract_and_note(self) -> None:
        prompt = claude_system_prompt()
        self.assertEqual(
            prompt, telegram_developer_instructions(runtime="claude", new_session=True)
        )
        self.assertIn("TELEGRAM INTERACTION CONTRACT v3", prompt)
        self.assertIn("CLAUDE NOTE", prompt)
        self.assertNotIn("CURRENT USER TURN", prompt)

    def test_claude_turn_carries_only_transport_metadata_and_user_text(self) -> None:
        for new_session in (True, False):
            prompt = telegram_turn_prompt(
                "Create a report.",
                runtime="claude",
                new_session=new_session,
                staging_dir="/home/example/project/.hub/staging/job",
                contacts="AGENT MAIL FOR THIS TURN:\nexample",
            )
            with self.subTest(new_session=new_session):
                self.assertEqual(
                    prompt,
                    telegram_user_turn_prompt(
                        "Create a report.",
                        staging_dir="/home/example/project/.hub/staging/job",
                        contacts="AGENT MAIL FOR THIS TURN:\nexample",
                    ),
                )
                self.assertNotIn("TELEGRAM INTERACTION CONTRACT", prompt)
                self.assertNotIn("TELEGRAM TRANSPORT REMINDER", prompt)
                self.assertNotIn("CLAUDE NOTE", prompt)

    def test_existing_session_receives_compact_transport_reminder(self) -> None:
        prompt = telegram_developer_instructions(runtime="opencode", new_session=False)

        self.assertIn("TELEGRAM TRANSPORT REMINDER v1", prompt)
        self.assertNotIn("TELEGRAM INTERACTION CONTRACT v1", prompt)
        self.assertIn("simple work needs only a short answer", prompt)

    def test_codex_turns_require_context_check_and_closeout_before_handoff(self) -> None:
        for new_session in (True, False):
            prompt = telegram_developer_instructions(runtime="codex", new_session=new_session)
            for requirement in (
                "end of every turn",
                "less than 60%",
                "next queued task needs substantial context",
                "owning docs and private handoff",
                "clean up your temporary resources",
                "record minor open issues in BACKLOG.md",
                "[[handoff: A | B]]",
                "owner presses",
            ):
                self.assertIn(requirement, prompt)

    def test_codex_reminder_requires_one_useful_question_before_guessing_a_deliverable(
        self,
    ) -> None:
        prompt = telegram_developer_instructions(runtime="codex", new_session=False)

        self.assertIn("ask one focused question before drafting", prompt)
        self.assertIn("audience, facts, format, or language", prompt)

    def test_report_guidance_is_present_for_new_and_existing_sessions(self) -> None:
        for runtime in ("codex", "opencode", "antigravity", "hermes"):
            for new_session in (False, True):
                with self.subTest(runtime=runtime, new_session=new_session):
                    prompt = telegram_developer_instructions(
                        runtime=runtime, new_session=new_session
                    )
                    self.assertIn("choose the report structure for the actual result", prompt)
                    self.assertIn("tables, diagrams, or images when they clarify", prompt)
                    self.assertIn("real screenshots", prompt)
                    self.assertIn("simple work needs only a short answer", prompt)

    def test_contract_does_not_claim_unavailable_ui_actions(self) -> None:
        prompt = telegram_turn_prompt("Create a report.", runtime="antigravity", new_session=True)

        self.assertIn("Never claim that a file, button, or reaction was sent", prompt)
        self.assertIn("Do not expose hidden reasoning", prompt)

    def test_turn_can_name_one_exact_artifact_staging_directory(self) -> None:
        prompt = telegram_user_turn_prompt(
            "Create a report.",
            staging_dir="/home/example/project/.hub/staging/example-job",
        )
        self.assertIn("/home/example/project/.hub/staging/example-job", prompt)
        self.assertIn("Files elsewhere are not attached", prompt)
        self.assertNotIn("TELEGRAM INTERACTION CONTRACT", prompt)
        self.assertNotIn("TELEGRAM TRANSPORT REMINDER", prompt)

    def test_codex_question_channel_survives_a_cached_thread_contract(self) -> None:
        prompt = telegram_user_turn_prompt("A question", runtime="codex")
        self.assertTrue(prompt.startswith(f"{TLIVE_APPROVAL_ONLY_MARKER}\n\n"))
        self.assertIn("Questions reach Telegram in your final reply", prompt)
        self.assertIn("request_user_input", prompt)
        self.assertTrue(prompt.endswith("CURRENT USER TURN:\nA question"))
        for runtime in ("claude", "opencode"):
            other = telegram_turn_prompt("A question", runtime=runtime, new_session=False)
            self.assertNotIn("request_user_input", other)

    def test_codex_user_turn_marks_tlive_as_approval_only(self) -> None:
        prompt = telegram_user_turn_prompt("Do the work.")

        self.assertTrue(prompt.startswith(f"{TLIVE_APPROVAL_ONLY_MARKER}\n\n"))
        self.assertIn("CURRENT USER TURN:\nDo the work.", prompt)

    def test_fallback_prompt_keeps_contract_for_non_native_runtimes(self) -> None:
        prompt = telegram_turn_prompt("Continue.", runtime="opencode", new_session=False)

        self.assertIn("TELEGRAM TRANSPORT REMINDER v1", prompt)
        self.assertIn("CURRENT USER TURN:\nContinue.", prompt)

    def test_rejects_empty_user_turn(self) -> None:
        with self.assertRaises(ValueError):
            telegram_turn_prompt("   ", runtime="codex", new_session=True)


if __name__ == "__main__":
    unittest.main()
