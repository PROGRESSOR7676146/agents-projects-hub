from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

from hermes_codex_router.model_evidence import (
    REFUSED_MARK,
    ModelOutcome,
    latest_outcomes,
    menu_mark,
    provider_reason,
    rank_models,
    refused_note,
)
from hermes_codex_router.provider_catalog_cache import CachedProviderModel

AT = datetime(2026, 9, 21, 12, tzinfo=timezone.utc)
CREDITS = (
    "API Error: Request rejected (429) · Usage credits are required for this model. "
    "(reset after 1s)"
)


def model(model_id: str, *, new: bool = False) -> CachedProviderModel:
    return CachedProviderModel(
        model_id,
        model_id.title(),
        ("high",),
        f"key-{model_id}",
        first_seen_at=datetime.now(timezone.utc) if new else None,
    )


class ProviderReasonTests(unittest.TestCase):
    def test_keeps_only_the_provider_sentence(self) -> None:
        self.assertEqual(provider_reason(CREDITS), "Usage credits are required for this model.")
        self.assertEqual(
            provider_reason("model: example-model not found"), "model: example-model not found"
        )

    def test_refuses_text_that_may_carry_identifiers_or_markup(self) -> None:
        for text in (
            None,
            "",
            "Contact owner@example.com",
            "Organization 1234567 is disabled",
            "request req_0123456789abcdef0123 failed",
            "see https://example.com",
            "<b>bold</b>",
            "x" * 201,
            "line\nbreak",
        ):
            with self.subTest(text=text):
                self.assertIsNone(provider_reason(text))


class OutcomeTests(unittest.TestCase):
    def test_newest_definite_outcome_wins_and_transients_prove_nothing(self) -> None:
        rows = [
            ("fable", "failed", "claude_model_unavailable", CREDITS, AT, None),
            ("fable", "failed", "claude_rate_limited", None, AT + timedelta(hours=1), None),
            ("fable", "indeterminate", None, None, AT + timedelta(hours=2), None),
            ("opus", "completed", None, None, AT, "opus"),
            ("opus", "failed", "claude_model_not_found", None, AT + timedelta(hours=1), None),
            ("opus", "completed", None, None, AT + timedelta(hours=2), "opus"),
            # A completed turn on another model than requested is not attributable.
            ("sonnet", "completed", None, None, AT, "sonnet-fallback"),
            ("haiku", "result_ready", None, None, AT, "haiku"),
        ]
        outcomes = latest_outcomes(rows)
        self.assertEqual(
            outcomes["fable"],
            ModelOutcome("refused", AT, "Usage credits are required for this model."),
        )
        self.assertEqual(outcomes["opus"], ModelOutcome("working", AT + timedelta(hours=2)))
        self.assertNotIn("sonnet", outcomes)
        self.assertEqual(outcomes["haiku"].state, "working")

    def test_rank_pins_choices_then_working_unverified_refused(self) -> None:
        models = [model(name) for name in ("fable", "newer", "opus", "sonnet", "haiku")]
        outcomes = {
            "fable": ModelOutcome("refused", AT),
            "opus": ModelOutcome("working", AT),
            "haiku": ModelOutcome("refused", AT),
        }
        ranked = [m.model_id for m in rank_models(models, outcomes, ["sonnet", "haiku", "sonnet"])]
        # The pinned current and default choices stay first even when refused.
        self.assertEqual(ranked, ["sonnet", "haiku", "opus", "newer", "fable"])
        self.assertEqual(
            [m.model_id for m in rank_models(models, {}, [])],
            ["fable", "newer", "opus", "sonnet", "haiku"],
        )

    def test_refusal_mark_replaces_new_mark_and_note_quotes_the_provider(self) -> None:
        refused = ModelOutcome("refused", AT, "Usage credits are required for this model.")
        self.assertEqual(menu_mark(model("fable", new=True), {"fable": refused}), REFUSED_MARK)
        self.assertEqual(menu_mark(model("fable", new=True), {}), "🆕 ")
        self.assertEqual(menu_mark(model("fable"), {"fable": ModelOutcome("working", AT)}), "")
        note = refused_note(
            [("fable", "Claude Fable"), ("opus", "Claude Opus")], {"fable": refused}
        )
        self.assertEqual(
            note,
            "⚠️ Claude Fable — provider refused on 2026-09-21: "
            "Usage credits are required for this model.",
        )


if __name__ == "__main__":
    unittest.main()
