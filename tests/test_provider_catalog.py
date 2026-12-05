from __future__ import annotations

import subprocess
import unittest

from hermes_codex_router.provider_catalog import (
    ProviderModel,
    antigravity_models,
    opencode_models,
    pretty_model_name,
)


class ProviderCatalogTests(unittest.TestCase):
    def test_parses_opencode_verbose_models_and_variants(self) -> None:
        output = """opencode-go/deepseek-v4-flash
{"id":"deepseek-v4-flash","providerID":"opencode-go","name":"DeepSeek V4 Flash","variants":{"low":{"reasoningEffort":"low"},"high":{"reasoningEffort":"high"},"max":{"reasoningEffort":"max"}}}
opencode-go/kimi-k3
{"id":"kimi-k3","providerID":"opencode-go","name":"Kimi K3","variants":{}}
"""
        models = opencode_models(
            "/usr/bin/opencode",
            run=lambda *args, **kwargs: subprocess.CompletedProcess(args[0], 0, output, ""),
        )
        self.assertEqual(
            models,
            (
                ProviderModel(
                    "opencode-go/deepseek-v4-flash",
                    "DeepSeek V4 Flash",
                    ("low", "high", "max"),
                ),
                ProviderModel("opencode-go/kimi-k3", "Kimi K3", ("default",)),
            ),
        )

    def test_groups_antigravity_effort_suffixes(self) -> None:
        output = """Fetching available models...
gemini-3.7-flash-high\tGemini 3.7 Flash (High)
gemini-3.7-flash-medium\tGemini 3.7 Flash (Medium)
gemini-3.7-flash-low\tGemini 3.7 Flash (Low)
claude-sonnet-4-6\tClaude Sonnet 4.6 (Thinking)
"""
        models = antigravity_models(
            "/usr/bin/agy",
            run=lambda *args, **kwargs: subprocess.CompletedProcess(args[0], 0, output, ""),
        )
        self.assertEqual(
            models,
            (
                ProviderModel(
                    "gemini-3.7-flash",
                    "Gemini 3.7 Flash",
                    ("high", "medium", "low"),
                ),
                ProviderModel("claude-sonnet-4-6", "Claude Sonnet 4.6", ("default",)),
            ),
        )

    def test_groups_antigravity_xhigh_with_its_model(self) -> None:
        output = """Fetching available models...
gemini-4-neon-high\tGemini 4 Neon (High)
gemini-4-neon-xhigh\tGemini 4 Neon (XHigh)
gemini-4-neon-low\tGemini 4 Neon (Low)
gemini-pro-orchestrator\tOrchestrator (Carbon)
"""
        models = antigravity_models(
            "/usr/bin/agy",
            run=lambda *args, **kwargs: subprocess.CompletedProcess(args[0], 0, output, ""),
        )
        self.assertEqual(
            models,
            (
                ProviderModel("gemini-4-neon", "Gemini 4 Neon", ("high", "xhigh", "low")),
                ProviderModel("gemini-pro-orchestrator", "Gemini Pro Orchestrator", ("default",)),
            ),
        )

    def test_pretty_names_join_version_numbers_with_a_dot(self) -> None:
        cases = {
            "claude-opus-5-5": "Claude Opus 5.5",
            "claude-opus-5": "Claude Opus 5",
            "claude-3-5-haiku-20241022": "Claude 3.5 Haiku 20241022",
            "claude-opus-4-20250514": "Claude Opus 4 20250514",
            "gemini-3.1-flash-lite-preview": "Gemini 3.1 Flash Lite Preview",
            "gemini-4-hydrogen": "Gemini 4 Hydrogen",
            "gpt-5-5": "GPT 5.5",
            "tab_flash_lite_preview": "Tab Flash Lite Preview",
        }
        for model_id, label in cases.items():
            with self.subTest(model_id=model_id):
                self.assertEqual(pretty_model_name(model_id), label)

    def test_models_that_would_read_the_same_show_their_exact_ids(self) -> None:
        output = "gemini-3-1-flash\ngemini-3.1-flash\ngemini-3.8-flash\n"
        models = antigravity_models(
            "/usr/bin/agy",
            run=lambda *args, **kwargs: subprocess.CompletedProcess(args[0], 0, output, ""),
        )
        self.assertEqual(
            [model.label for model in models],
            ["gemini-3-1-flash", "gemini-3.1-flash", "Gemini 3.8 Flash"],
        )

    def test_catalogs_refresh_hourly(self) -> None:
        from datetime import timedelta

        from hermes_codex_router.provider_catalog import DEFAULT_CATALOG_TTL

        self.assertEqual(DEFAULT_CATALOG_TTL, timedelta(hours=1))


class AntigravitySelectorTests(unittest.TestCase):
    def test_wire_name_drops_only_a_known_level(self) -> None:
        from hermes_codex_router.antigravity_model import split_selector, wire_model

        self.assertEqual(wire_model("gemini-3.8-flash"), "gemini-3.8-flash")
        self.assertEqual(wire_model("gemini-3.8-flash-high"), "gemini-3.8-flash")
        self.assertEqual(wire_model("gemini-4-neon-xhigh"), "gemini-4-neon")
        self.assertEqual(wire_model("gemini-3.1-pro"), "gemini-3.1-pro-preview")
        self.assertEqual(wire_model("gemini-3.1-pro-low"), "gemini-3.1-pro-preview")
        # An unknown trailing word is part of the name, not a level.
        self.assertEqual(
            split_selector("gemini-3.8-flash-tiered"), ("gemini-3.8-flash-tiered", None)
        )
        self.assertEqual(split_selector("high"), ("high", None))

    def test_model_arguments_replace_any_known_level(self) -> None:
        from hermes_codex_router.antigravity_model import model_arguments

        self.assertEqual(model_arguments(None, "high"), ())
        self.assertEqual(
            model_arguments("gemini-3.8-flash", "high"), ("--model", "gemini-3.8-flash-high")
        )
        self.assertEqual(
            model_arguments("gemini-4-neon-xhigh", "low"), ("--model", "gemini-4-neon-low")
        )
        self.assertEqual(model_arguments("gemini-4-neon", "default"), ("--model", "gemini-4-neon"))


if __name__ == "__main__":
    unittest.main()
