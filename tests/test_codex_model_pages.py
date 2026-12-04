"""ADR 0122: Codex discovery reads every page and keeps models without efforts."""

from __future__ import annotations

import tempfile
import unittest
from collections import deque
from pathlib import Path

from hermes_codex_router.codex_appserver import CodexAppServerClient, RpcError
from hermes_codex_router.model_selection import available_models, require_model_effort


class _Transport:
    def __init__(self, pages: list[dict]) -> None:
        self.pages = deque(pages)
        self.sent: list[dict] = []

    def send(self, message: dict) -> None:
        self.sent.append(message)

    def receive(self, *, timeout: float | None = None) -> dict:
        if not self.pages:
            raise EOFError("exhausted")
        page = self.pages.popleft()
        return {"id": self.sent[-1]["id"], "result": page}

    def close(self) -> None:
        pass


def _model(model_id: str, *efforts: str) -> dict:
    return {
        "id": model_id,
        "supportedReasoningEfforts": [{"reasoningEffort": effort} for effort in efforts],
    }


class CodexModelPagesTests(unittest.TestCase):
    def test_every_page_is_read_with_its_cursor(self) -> None:
        transport = _Transport(
            [
                {"data": [_model("gpt-example-1", "low")], "nextCursor": "page-2"},
                {"data": [_model("gpt-example-2", "high")], "nextCursor": None},
            ]
        )
        models = CodexAppServerClient(transport, initialized=True).list_models()
        self.assertEqual([model["id"] for model in models], ["gpt-example-1", "gpt-example-2"])
        self.assertNotIn("cursor", transport.sent[0]["params"])
        self.assertEqual(transport.sent[1]["params"]["cursor"], "page-2")
        self.assertFalse(transport.sent[1]["params"]["includeHidden"])

    def test_a_repeated_or_invalid_cursor_fails_without_a_partial_list(self) -> None:
        for second in ({"data": [], "nextCursor": "page-2"}, {"data": [], "nextCursor": 7}):
            transport = _Transport([{"data": [], "nextCursor": "page-2"}, second])
            with self.assertRaises(RpcError):
                CodexAppServerClient(transport, initialized=True).list_models()

    def test_malformed_rows_and_oversized_pages_fail_without_a_partial_list(self) -> None:
        transport = _Transport([{"data": [_model("gpt-example-1", "low"), "junk"]}])
        with self.assertRaisesRegex(RpcError, "invalid data"):
            CodexAppServerClient(transport, initialized=True).list_models()
        transport = _Transport([{"data": [{"id": f"m{index}"} for index in range(1001)]}])
        with self.assertRaisesRegex(RpcError, "too many models"):
            CodexAppServerClient(transport, initialized=True).list_models()

    def test_endless_pages_are_bounded(self) -> None:
        transport = _Transport([{"data": [], "nextCursor": f"page-{index}"} for index in range(40)])
        with self.assertRaisesRegex(RpcError, "too many pages"):
            CodexAppServerClient(transport, initialized=True).list_models()

    def test_a_model_without_efforts_is_offered_with_the_default(self) -> None:
        listed = [
            _model("gpt-example-1", "low", "high"),
            {"id": "gpt-example-plain"},
            {"id": "gpt-example-empty", "supportedReasoningEfforts": []},
            {"id": "gpt-example-broken", "supportedReasoningEfforts": [{"x": 1}]},
        ]
        self.assertEqual(
            available_models(listed),
            {
                "gpt-example-1": ("low", "high"),
                "gpt-example-plain": ("default",),
                "gpt-example-empty": ("default",),
            },
        )
        self.assertEqual(
            require_model_effort(listed, "gpt-example-plain", "default"),
            ("gpt-example-plain", "default"),
        )

    def test_default_effort_is_omitted_when_a_turn_starts(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            transport = _Transport([{"turn": {"id": "turn-1"}}])
            client = CodexAppServerClient(transport, initialized=True)
            turn_id = client.start_turn(
                thread_id="thread-1",
                cwd=Path(directory),
                text="hi",
                model="gpt-example-plain",
                effort="default",
            )
            self.assertEqual(turn_id, "turn-1")
            self.assertIsNone(transport.sent[0]["params"]["effort"])


if __name__ == "__main__":
    unittest.main()
