"""One bounded ACP process per external Antigravity invocation."""

from __future__ import annotations

import asyncio
import json
import os
import signal
import subprocess
import time
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .acp_dialogue import MODE, Dialogue, request, require
from .acp_guard import ModelGuard
from .acp_questions import Question, QuestionStopped
from .antigravity_stream import MAX_FRAME, AntigravityProcess, Progress, StreamError
from .claude_local import read_route_environment

if TYPE_CHECKING:
    from .acp_queue import AcpQueue


class Conversation:
    def __init__(self, proc: subprocess.Popen[bytes], guard: ModelGuard, queue: AcpQueue):
        self.proc, self.guard, self.queue = proc, guard, queue
        self.reader = asyncio.StreamReader(limit=MAX_FRAME)

    async def send(self, packet: dict) -> None:
        assert self.proc.stdin
        data = memoryview(json.dumps(packet, ensure_ascii=False).encode() + b"\n")
        while data:
            try:
                data = data[os.write(self.proc.stdin.fileno(), data) :]
            except BlockingIOError:
                await asyncio.sleep(0.01)

    async def read(self) -> dict:
        line = await self.reader.readline()
        require(line.endswith(b"\n"))
        packet = json.loads(line)
        require(
            isinstance(packet, dict) and packet.get("jsonrpc") == "2.0" and "error" not in packet
        )
        return packet

    async def setup(self, number: int, method: str, **params: Any) -> dict:
        await self.send(request(number, method, **params))
        while True:
            packet = await self.read()
            if "method" not in packet:
                require(type(packet["id"]) is int and packet["id"] == number)
                return packet["result"]
            require("id" not in packet and packet["method"] == "session/update")

    async def run(
        self, cwd: Path, expected: str | None, prompt: str, progress: Progress | None
    ) -> dict:
        enabled = Question.supported(self.queue)
        caps = {"elicitation": {"form": {}}} if enabled else {}
        init = await self.setup(1, "initialize", protocolVersion=1, clientCapabilities=caps)
        require(init["protocolVersion"] == 1 and init["agentInfo"]["version"] == "1.6.2")
        if expected:
            result = await self.setup(
                2, "session/resume", sessionId=expected, cwd=str(cwd), mcpServers=[]
            )
        else:
            result = await self.setup(2, "session/new", cwd=str(cwd), mcpServers=[])
        sid = result["sessionId"]
        require(str(uuid.UUID(sid)) == sid and (expected is None or expected == sid))
        target = self.guard.target
        await self.setup(3, "session/set_mode", sessionId=sid, modeId=MODE)
        await self.setup(
            4, "session/set_config_option", sessionId=sid, configId="model", value=target.model
        )
        settings = await self.setup(
            5,
            "session/set_config_option",
            sessionId=sid,
            configId="thought_level",
            value=target.level,
        )
        target.check_config(settings["configOptions"])
        turn = Dialogue(sid, target)
        if enabled:
            prompt = (
                "NATIVE TELEGRAM QUESTIONS: For a necessary clarification with 2 to 5 "
                "choices, call ask_question with one single-select question and concise "
                "distinct options. Hub adds free text. Wait for the tool reply within this "
                "turn. This replaces the final choices line for that question. Never ask for "
                "permissions, secrets or approval this way.\n\n" + prompt
            )
        await self.send(turn.start(self.guard.frame(prompt)))
        form = Question(self.queue, sid)
        try:
            return await self._exchange(turn, form, sid, progress)
        finally:
            form.close()

    async def _exchange(
        self, turn: Dialogue, form: Question, sid: str, progress: Progress | None
    ) -> dict:
        next_poll = 0.0
        while turn.state == "running":
            require(not self.guard.failed)
            now = time.monotonic()
            if now >= next_poll:
                next_poll = now + 0.2
                self.queue.tick()
                if turn.question:
                    answer = form.poll()
                    if answer:
                        response = turn.answer(sid, turn.form_id, **answer)
                        if response is None:
                            raise StreamError("expired ACP form")
                        await self.send(response)
                elif self.guard.busy and len(turn.pending) == 1 and turn.number < 42:
                    text = self.queue.claim(sid)
                    if text:
                        packet = turn.steer(self.guard.frame(text))
                        assert packet is not None
                        await self.send(packet)
            try:
                packet = await asyncio.wait_for(self.read(), 0.1)
            except TimeoutError:
                continue
            asking = packet.get("method") == "elicitation/create"
            if asking:
                require(form.enabled and not self.queue.pending and len(turn.pending) == 1)
            count = len(turn.progress)
            turn.receive(packet, preceding_answer=self.guard.preceding_answer)
            if asking:
                if turn.question is None:
                    raise StreamError("invalid ACP form")
                form.offer(turn.question)
            if packet.get("params", {}).get("update", {}).get("sessionUpdate") == "tool_call":
                self.guard.preceding_answer = None
            if progress and len(turn.progress) > count:
                progress(sid, count, turn.progress[-1])
        require(
            turn.final and self.guard.responses and not self.guard.pending and not self.guard.failed
        )
        return {
            "response": turn.visible_result(),
            "conversation_id": sid,
            "model": turn.target.model,
        }


async def _run(
    owner: AntigravityProcess,
    argv: tuple[str, ...],
    env: dict[str, str],
    queue: AcpQueue,
    prompt: str,
    expected: str | None,
    timeout: float,
    progress: Progress | None,
) -> dict:
    agent = queue.agent
    assert agent.acp_route_environment and agent.runtime_home and agent.acp_executable
    route = read_route_environment(agent.acp_route_environment)
    base = route["ANTHROPIC_BASE_URL"].rstrip("/")
    require(
        base.startswith("http://127.0.0.1:") and base.removeprefix("http://127.0.0.1:").isdigit()
    )
    with agent.acp_executable.open("rb") as binary:
        require(binary.read(4) == b"\x7fELF")
    require(
        agent.runtime_home.stat().st_uid == os.geteuid()
        and not agent.runtime_home.stat().st_mode & 0o077
    )
    profile = agent.runtime_home / ".gemini/antigravity-cli/settings.json"
    require(
        profile.resolve(strict=True) == profile
        and json.loads(profile.read_text()) == {"modelProvider": "gemini"}
    )
    assert queue.target is not None
    guard = ModelGuard(queue.receipt, queue.target)
    async with guard.serve(base, route["ANTHROPIC_AUTH_TOKEN"], timeout) as url:
        child = {
            k: env[k]
            for k in (
                "PATH",
                "USER",
                "LANG",
                "LC_ALL",
                "XDG_RUNTIME_DIR",
                "DBUS_SESSION_BUS_ADDRESS",
                "HUB_STAGING_DIR",
                "HUB_ARTIFACTS_DIR",
                "INVOCATION_ID",
            )
            if k in env
        }
        child.update(
            HOME=str(agent.runtime_home),
            GEMINI_API_KEY=guard.key,
            GOOGLE_GEMINI_BASE_URL=url,
            AGY_CLI_DISABLE_AUTO_UPDATE="true",
        )
        with owner.scopes.turn(child) as wrap:
            with owner.lock:
                require(not owner.stopped.is_set())
                proc = subprocess.Popen(
                    wrap(argv),
                    cwd=queue.root,
                    env=child,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
                owner.process = proc
            try:
                assert proc.stdout and proc.stdin
                os.set_blocking(proc.stdin.fileno(), False)
                wire = Conversation(proc, guard, queue)
                pipe, _ = await asyncio.get_running_loop().connect_read_pipe(
                    lambda: asyncio.StreamReaderProtocol(wire.reader), proc.stdout
                )
                try:
                    task = asyncio.create_task(wire.run(queue.root, expected, prompt, progress))
                    try:
                        async with asyncio.timeout(timeout):
                            while not task.done():
                                require(not owner.stopped.is_set())
                                await asyncio.wait({task}, timeout=0.1)
                            result = task.result()
                    finally:
                        guard.enabled = False
                        task.cancel()
                        await asyncio.gather(task, return_exceptions=True)
                    proc.stdin.close()
                    async with asyncio.timeout(4):
                        require(not await wire.reader.read(1))
                        while proc.poll() is None:
                            await asyncio.sleep(0.05)
                        require(proc.returncode == 0 and not guard.failed)
                    return result
                finally:
                    pipe.close()
            finally:
                with owner.lock:
                    owner.process = None
                    if proc.returncode is None:
                        try:
                            os.killpg(proc.pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                    proc.wait(timeout=5)
                    owner.reaped = True
                    if proc.stdin:
                        proc.stdin.close()
                    if proc.stdout:
                        proc.stdout.close()
                require(owner.scopes.confirm_ended())


def invoke(
    owner: AntigravityProcess,
    argv: tuple[str, ...],
    env: dict[str, str],
    queue: AcpQueue,
    prompt: str,
    expected: str | None,
    timeout: float,
    progress: Progress | None,
) -> subprocess.CompletedProcess[str]:
    owner.reaped = False
    try:
        result = asyncio.run(_run(owner, argv, env, queue, prompt, expected, timeout, progress))
        return subprocess.CompletedProcess(argv, 0, json.dumps(result), "")
    except Exception as exc:
        # A card can observe the stop before the independent monitor. Follow
        # the same interrupt path. The worker still requires owned scope exit
        # and a pending stop for this job before it can record cancellation.
        if isinstance(exc, QuestionStopped) and owner.reaped:
            owner.stopped.set()
        if owner.stopped.is_set() and owner.reaped:
            return subprocess.CompletedProcess(argv, 1, "", "")
        raise StreamError("ACP outcome unverified") from None
