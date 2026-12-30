"""Real ACP process, Hub admission and worker. No model, credentials or Telegram."""

import json
import os
import socket
import sys
import threading
import time
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


def dependencies():
    # run.sh exposes only the runtime packages and fixture files.
    sys.path[:0] = ["/lab/src", "/lab", "/lab/deps"]


dependencies()
from hermes_codex_router.acp_dialogue import require  # noqa: E402
from hermes_codex_router.external_runtime import ExternalCliAdapter  # noqa: E402
from hermes_codex_router.served_models import LaunchRoute  # noqa: E402
from tests.fault_matrix_support import FaultMatrixHarness, RecordingBot  # noqa: E402

require(socket.if_nameindex() == [(1, "lo")] and os.getcwd() == "/tmp/work")
require(Path(__file__) == Path("/lab/worker.py") and Path.home() == Path("/tmp/home"))
home = Path.home()
home.chmod(0o700)
config = home / ".gemini/antigravity-cli"
config.mkdir(parents=True)
(config / "settings.json").write_text(json.dumps({"modelProvider": "gemini"}))
base = Path("/tmp/work")
h = FaultMatrixHarness(base)
route = home / "private.env"
scenario, *choice = sys.argv[1].split(":")
MODEL, LEVEL = choice or ("gemini-3.8-flash", "low")
# Independent expectation: Flash is served bare, the other fixture routes
# expose only the exact level ID. Unqualified scenarios retain no catalog.
ROUTE_ID = MODEL if MODEL == "gemini-3.8-flash" else f"{MODEL}-{LEVEL}"
PATH = f"/v1beta/models/{ROUTE_ID}:streamGenerateContent?alt=sse"
asking = scenario in {"worker-question", "worker-custom"}
h.config = replace(
    h.config,
    hub_bot=replace(h.config.hub_bot, telegram_user_id=10001),
    agents=tuple(
        replace(
            a,
            default_model=MODEL,
            default_effort=LEVEL,
            runtime_home=home,
            acp_questions=asking,
            acp_executable=Path("/opt/agy"),
            acp_route_environment=route,
        )
        if a.runtime == "antigravity"
        else a
        for a in h.config.agents
    ),
)
h.select_topic_agent(936, "antigravity")


def enqueue(number, text):
    c = h.controller()
    try:
        require(c.handle_update(h.update(number, 936, text)))
        topic = c.state.find_topic(h.chat_id, 936)
        c.state.flush_message_batch(topic.topic_id)
    finally:
        c.close()


def jobs():
    c = h.controller()
    try:
        return [
            tuple(row)
            for row in c.state._connection.execute(
                "SELECT status,provider_session_id FROM provider_jobs ORDER BY topic_sequence"
            )
        ]
    finally:
        c.close()


calls = []
tool_first = scenario == "worker-tool"
example = base / "example-project" / "example.txt"
example.write_text("FILE_MARKER")


class Gemini(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        require(self.path == PATH and self.headers["X-Goog-Api-Key"] == "fictional")
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        require(data["generationConfig"]["thinkingConfig"]["thinkingLevel"] == LEVEL.upper())
        users = [str(c["parts"]) for c in data["contents"] if c["role"] == "user"]
        calls.append(users)
        n = len(calls)
        response = {
            "candidates": [
                {
                    "index": 0,
                    "content": {"role": "model", "parts": [{"text": f"Response {n}"}]},
                    "finishReason": "STOP",
                }
            ],
            "modelVersion": MODEL,
            "usageMetadata": {
                "promptTokenCount": 201,
                "candidatesTokenCount": 25,
                "totalTokenCount": 226,
            },
        }
        if asking and n == 1:
            args = {
                "questions": [
                    {"question": "Color?", "options": ["Blue", "Red"], "is_multi_select": False}
                ]
            }
            response["candidates"][0]["content"]["parts"] = [
                {"functionCall": {"name": "ask_question", "args": args}}
            ]
        if asking and n == 2:
            expected = "A1: Blue" if scenario == "worker-question" else "Purple"
            require(expected in str(data["contents"][-1]))
        if tool_first and n == 2:
            response["candidates"][0]["content"]["parts"] = [
                {"functionCall": {"name": "read_file", "args": {"Path": str(example)}}}
            ]
        if tool_first and n == 3:
            require("FILE_MARKER" in str(data["contents"]))
        payload = ("data: " + json.dumps(response) + "\n\n").encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.flush()
        if not asking and n == 1:
            enqueue(537, "BLUE_MARKER")
            if not tool_first:
                enqueue(538, "RED_MARKER")
        if not asking and (n == 1 or (n == 2 and not tool_first)):
            until = time.monotonic() + 6
            while jobs()[n][0] != "executing":
                require(time.monotonic() < until)
                time.sleep(0.05)
            time.sleep(0.45)
        if scenario == "worker-loss":
            self.close_connection = True
            return
        self.wfile.write(payload)


class CardBot(RecordingBot):
    def __init__(self):
        super().__init__()
        self.card = None

    def send_html(self, chat_id, thread_id, html, **kwargs):
        if "reply_markup" in kwargs and kwargs["reply_markup"]:
            require(self.card is None and "Color?" in html)
            self.card = kwargs["reply_markup"]
        return 780

    def answer_callback(self, callback_id, text):
        pass

    def call(self, method, **kwargs):
        pass


def answer_question():
    bot = CardBot()
    sender = h.sender(hub=bot)
    try:
        deadline = time.monotonic() + 22
        while not bot.card:
            require(time.monotonic() < deadline)
            sender.run_cycle()
            time.sleep(0.1)
    finally:
        sender.close()
    card = h.update(780, 936, "Color?")["message"]
    card.update({"from": {"id": 10001, "is_bot": True}, "reply_markup": bot.card})
    require(
        [row[0]["text"] for row in bot.card["inline_keyboard"]]
        == ["1. Blue", "2. Red", "Свой вариант"]
    )
    c = h.controller()
    c.telegram = bot
    try:
        custom = scenario == "worker-custom"
        msg = h.update(781, 936, "Purple")
        data = bot.card["inline_keyboard"][2 if custom else 0][0]["callback_data"]
        require(
            c.handle_update(
                {
                    "update_id": 780,
                    "callback_query": {
                        "id": "example",
                        "from": msg["message"]["from"],
                        "message": card,
                        "data": data,
                    },
                }
            )
        )
        if custom:
            msg["message"]["reply_to_message"] = card
            require(c.handle_update(msg))
    finally:
        c.close()


def run():
    adapter = ExternalCliAdapter(
        "antigravity",
        executable="/missing-print",
        route_ids=(lambda: LaunchRoute(frozenset({ROUTE_ID}), True)) if choice else None,
    )
    worker = h.worker("antigravity", adapter)
    try:
        require(worker.run_cycle())
    finally:
        worker.close()
    bot = RecordingBot()
    sender = h.sender(antigravity=bot, hub=bot)
    try:
        while sender.run_cycle():
            pass
    finally:
        sender.close()
    print("calls", len(calls), "statuses", [row[0] for row in jobs()], flush=True)
    return [msg[2] for msg in bot.sent]


with ThreadingHTTPServer(("127.0.0.1", 0), Gemini) as server:
    threading.Thread(target=server.serve_forever, daemon=True).start()
    route.write_text(
        f"ANTHROPIC_BASE_URL=http://127.0.0.1:{server.server_port}\nANTHROPIC_AUTH_TOKEN=fictional\n"
    )
    route.chmod(0o600)
    enqueue(536, "INITIAL_MARKER")
    if asking:
        threading.Thread(target=answer_question, daemon=True).start()
    first = run()
    if asking:
        require(len(calls) == 2 and len(first) == 1 and "Response 2" in first[0])
        require([row[0] for row in jobs()] == ["completed"])
        server.shutdown()
        print("native question reached the same invocation and one final delivery")
        sys.exit(0)
    if tool_first:
        require(len(calls) == 3 and [row[0] for row in jobs()] == ["completed", "completed"])
        require("BLUE_MARKER" in calls[1][-1])
        require(
            len(first) == 1
            and first[0].count("Response 1") == 1
            and first[0].count("Response 3") == 1
        )
        server.shutdown()
        print("tool-first follow-up preserves both answers in one delivery")
        sys.exit(0)
    if scenario == "worker-loss":
        require(
            len(calls) == 1
            and [row[0] for row in jobs()] == ["indeterminate", "indeterminate", "queued"]
        )
        server.shutdown()
        print("worker lost response, no replay and unsent input retained")
        sys.exit(0)
    require(len(calls) == 3 and len(first) == 1 and "Response 3" in first[0])
    for n in range(1, 4):
        require(first[0].count(f"Response {n}") == 1)
    require([row[0] for row in jobs()] == ["completed"] * 3)
    require([len(c) for c in calls] == [1, 2, 3])
    for user, marker in zip(
        calls[-1], ["INITIAL_MARKER", "BLUE_MARKER", "RED_MARKER"], strict=True
    ):
        require(marker in user and str(calls[-1]).count(marker) == 1)
    enqueue(539, "REOPEN_MARKER")
    second = run()
    require(len(calls) == 4 and len(second) == 1 and "Response 4" in second[0])
    require("INITIAL_MARKER" in calls[-1][0] and sum("REOPEN_MARKER" in u for u in calls[-1]) == 1)
    server.shutdown()
    print("worker ordered inputs, final delivery and native resume passed")
