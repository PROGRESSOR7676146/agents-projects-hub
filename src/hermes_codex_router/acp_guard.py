"""Per-turn Gemini loopback relay. No default route, redirects, access log or retries."""

from __future__ import annotations

import asyncio
import json
import secrets
from contextlib import asynccontextmanager
from typing import AsyncIterator, Callable

from aiohttp import ClientSession, ClientTimeout, web

from .acp_dialogue import MODEL, require

PATH = f"/v1beta/models/{MODEL}:streamGenerateContent?alt=sse"


class ModelGuard:
    def __init__(self, receipt: Callable[[], None]):
        self.key = secrets.token_hex(32)
        self.receipt = receipt
        self.first = ""
        self.pending = ""
        self.failed = False
        self.busy = False
        self.responses = 0
        self.enabled = True

    def frame(self, text: str) -> str:
        require(not self.pending and text.strip())
        body = f"[Hub input {secrets.token_hex(16)}]\n{text}"
        if not self.first:
            self.first = body
        else:
            self.pending = body
        return body

    @staticmethod
    def _contains(data: dict, body: str) -> bool:
        prefix = "<USER_REQUEST>\n" + body + "\n</USER_REQUEST>"
        return (
            sum(
                part.get("text", "").startswith(prefix)
                for item in data["contents"]
                if item["role"] == "user"
                for part in item["parts"]
            )
            == 1
        )

    @asynccontextmanager
    async def serve(self, base: str, token: str, seconds: float) -> AsyncIterator[str]:
        async with ClientSession(timeout=ClientTimeout(total=seconds), trust_env=False) as client:

            async def relay(req: web.Request) -> web.StreamResponse:
                if (
                    not self.enabled
                    or not self.first
                    or self.failed
                    or self.busy
                    or req.raw_path != PATH
                    or req.method != "POST"
                    or req.headers.get("X-Goog-Api-Key") != self.key
                    or req.headers.get("Content-Encoding")
                    or req.content_type != "application/json"
                ):
                    raise web.HTTPForbidden()
                self.busy = True
                try:
                    raw = await req.read()
                    data = json.loads(raw)
                    require(self._contains(data, self.first))
                    require(data["generationConfig"]["thinkingConfig"]["thinkingLevel"] == "LOW")
                    matched = self.pending and self._contains(data, self.pending)
                    require(self.enabled)
                    async with client.post(
                        base + PATH,
                        data=raw,
                        allow_redirects=False,
                        headers={"X-Goog-Api-Key": token, "Content-Type": "application/json"},
                    ) as upstream:
                        require(
                            upstream.status == 200 and upstream.content_type == "text/event-stream"
                        )
                        if matched:
                            self.receipt()
                            self.pending = ""
                        out = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
                        await out.prepare(req)
                        total = 0
                        async for block in upstream.content.iter_chunked(65536):
                            total += len(block)
                            require(total <= 16 * 1024 * 1024)
                            await out.write(block)
                        require(total > 0)
                        self.responses += 1
                        await out.write_eof()
                        return out
                except asyncio.CancelledError:
                    self.failed = True
                    raise
                except Exception:
                    self.failed = True
                    raise web.HTTPBadGateway() from None
                finally:
                    self.busy = False

            app = web.Application(client_max_size=8 * 1024 * 1024)
            app.router.add_route("*", "/{rest:.*}", relay)
            runner = web.AppRunner(
                app, access_log=None, shutdown_timeout=0.5, handler_cancellation=True
            )
            await runner.setup()
            try:
                await web.TCPSite(runner, "127.0.0.1", 0).start()
                yield f"http://127.0.0.1:{runner.addresses[0][1]}"
            finally:
                self.enabled = False
                await runner.cleanup()
