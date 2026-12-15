from __future__ import annotations

import unittest

from hermes_codex_router.routing import (
    Command,
    is_emergency_stop,
    parse_command,
    parse_context_request,
)


class RoutingTests(unittest.TestCase):
    def test_commands_are_parsed_without_accepting_paths(self) -> None:
        self.assertEqual(parse_command("/new"), Command("new", ()))
        self.assertEqual(parse_command("/agent Gemini"), Command("agent", ("gemini",)))
        self.assertEqual(
            parse_command("/model gpt-5.6-sol high"),
            Command("model", ("gpt-5.6-sol", "high")),
        )
        self.assertIsNone(
            parse_command("please inspect /home/example/projects/Example Project Alpha")
        )

    def test_emergency_stop_matches_only_the_whole_utterance(self) -> None:
        for value in ("/stop", "/STOP@example_hub_bot", " stop! ", "HALT", "СтОп", "стой"):
            self.assertTrue(is_emergency_stop(value), value)
        for value in ("не останавливайся", "stop after tests", "потом стоп", "/status"):
            self.assertFalse(is_emergency_stop(value), value)

    def test_explicit_context_request_is_bounded_and_deterministic(self) -> None:
        self.assertEqual(parse_context_request("/context"), (None, 8))
        self.assertEqual(
            parse_context_request("/context@example_hub_bot Antigravity 20"),
            ("antigravity", 20),
        )
        self.assertIsNone(parse_context_request("/context antigravity 21"))
        self.assertIsNone(parse_context_request("please include context"))


if __name__ == "__main__":
    unittest.main()
