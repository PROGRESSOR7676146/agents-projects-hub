"""Real loopback HTTP, fictional upstream. No external routes."""

import tempfile
import unittest
from pathlib import Path

from aiohttp import ClientSession, web
from aiohttp.test_utils import TestServer

from hermes_codex_router.acp_guard import PATH, ModelGuard
from hermes_codex_router.hub_config import HubConfigError, _parse_agent


class GuardTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.calls = []
        self.receipts = []
        self.status = 200

        async def upstream(request):
            self.calls.append((request.raw_path, request.headers.get("X-Goog-Api-Key")))
            return web.Response(
                body=b"data: {}\n\n",
                status=self.status,
                headers={"Location": "/other"},
                content_type="text/event-stream",
            )

        app = web.Application()
        app.router.add_route("*", "/{tail:.*}", upstream)
        self.server = TestServer(app)
        await self.server.start_server()
        self.addAsyncCleanup(self.server.close)
        self.guard = ModelGuard(lambda: self.receipts.append(1))
        self.first = self.guard.frame("first")
        self.url = await self.enterAsyncContext(
            self.guard.serve(str(self.server.make_url("/")).rstrip("/"), "local-only", 5)
        )
        self.http = await self.enterAsyncContext(ClientSession(trust_env=False))

    async def post(self, *inputs, path=PATH, key=None, level="LOW"):
        data = {
            "contents": [
                {"role": "user", "parts": [{"text": f"<USER_REQUEST>\n{v}\n</USER_REQUEST>"}]}
                for v in inputs
            ],
            "generationConfig": {"thinkingConfig": {"thinkingLevel": level}},
        }
        async with self.http.post(
            self.url + path, headers={"X-Goog-Api-Key": key or self.guard.key}, json=data
        ) as r:
            await r.read()
            return r.status

    async def test_exact_input_and_route(self):
        for path in (PATH.replace("3.8-flash", "3.1-flash-lite"), PATH + "&extra=1"):
            self.assertEqual(await self.post(self.first, path=path), 403)
        self.assertEqual(await self.post(self.first, key="wrong"), 403)
        self.assertFalse(self.calls)
        correction = self.guard.frame("blue")
        self.assertEqual(await self.post(self.first, "blue"), 200)
        self.assertFalse(self.receipts)
        self.assertEqual(await self.post(self.first, correction), 200)
        self.assertEqual(self.receipts, [1])
        self.assertEqual(self.calls, [(PATH, "local-only")] * 2)

    async def test_early_prompt_result_then_answer_then_tool(self):
        from hermes_codex_router.acp_dialogue import Dialogue
        from tests.test_acp_lab import chunk, reply, update

        turn = Dialogue("example")
        turn.start("Question A")
        turn.steer("Read the file")
        turn.receive(reply(10))
        turn.receive(chunk("Public A", "a"))
        correction = self.guard.frame("Read the file")

        def user(text):
            return {"role": "user", "parts": [{"text": f"<USER_REQUEST>\n{text}\n</USER_REQUEST>"}]}

        data = {
            "contents": [
                user(self.first),
                {
                    "role": "model",
                    "parts": [{"text": "hidden", "thought": True}, {"text": "Public A"}],
                },
                user(correction),
            ],
            "generationConfig": {"thinkingConfig": {"thinkingLevel": "LOW"}},
        }
        async with self.http.post(
            self.url + PATH, headers={"X-Goog-Api-Key": self.guard.key}, json=data
        ) as r:
            self.assertEqual(r.status, 200)
            await r.read()
        turn.receive(
            update("tool_call", rawInput="private"), preceding_answer=self.guard.preceding_answer
        )
        turn.receive(chunk("Public B", "b"))
        turn.receive(reply(11))
        self.assertFalse(turn.progress)
        self.assertIn("Public A", turn.visible_result())
        self.assertTrue(turn.visible_result().endswith("Public B"))
        self.assertNotIn("hidden", turn.visible_result())

    async def test_redirect_does_not_ack_or_retry(self):
        self.status = 307
        correction = self.guard.frame("blue")
        self.assertEqual(await self.post(self.first, correction), 502)
        self.assertEqual(await self.post(self.first, correction), 403)
        self.assertFalse(self.receipts)
        self.assertEqual(len(self.calls), 1)

    async def test_wrong_effort(self):
        self.assertEqual(await self.post(self.first, level="HIGH"), 502)
        self.assertFalse(self.calls)

    async def test_other_turn(self):
        self.assertEqual(await self.post("first"), 502)
        self.assertFalse(self.calls)


class ConfigTests(unittest.TestCase):
    def test_opt_in(self):
        with tempfile.TemporaryDirectory() as directory:

            def agent(**options):
                return _parse_agent(
                    0,
                    dict(
                        agent_id="example",
                        display_name="Example",
                        telegram_username="example_test_bot",
                        managed_externally=True,
                        runtime_home=directory,
                        runtime="antigravity",
                    )
                    | options,
                    agent_ids=set(),
                    usernames=set(),
                    validate_telegram_secrets=False,
                    controller_ingress_only=False,
                    provider_ingress_agent_id=None,
                    hub_bot_configured=True,
                )

            self.assertIsNone(agent().acp_route_environment)
            fields = dict(acp_route_environment="/example/route", acp_executable="/example/agy")
            self.assertEqual(agent(**fields).acp_executable, Path("/example/agy"))
            self.assertFalse(agent(**fields).acp_questions)
            self.assertTrue(agent(**fields, acp_questions=True).acp_questions)
            for invalid in (
                dict(acp_questions=True),
                fields | dict(acp_questions="yes"),
                dict(acp_executable="/example/agy"),
                fields | dict(runtime="opencode"),
                fields | dict(catalog_route_environment="/other"),
                fields | dict(acp_executable="relative"),
            ):
                with self.assertRaises(HubConfigError):
                    agent(**invalid)
