"""Run only through run.sh. All prompts, answers and model calls are fictional."""

import json
import os
import socket
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from dialogue import MODE, Dialogue, Target, request, require

scenario, *choice = sys.argv[1].split(":")
MODEL, LEVEL = choice or ("gemini-3.8-flash", "low")
TARGET = Target(MODEL, LEVEL, MODEL)

FIRST = "Read example.txt and report."
CORRECTIONS = ["Use blue.", "Actually use red."]
QUESTIONS = {"choice", "free", "cancel"}
STEERING = {"double", "draft", "stop", "disconnect"}
ROUTE = f"/v1beta/models/{MODEL}:streamGenerateContent?alt=sse"
TITLE = "/v1beta/models/gemini-3.1-flash-lite:streamGenerateContent?alt=sse"


class FakeModel(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        length = int(self.headers["Content-Length"])
        require(0 < length < 1024 * 1024)
        body = self.rfile.read(length)
        if self.path != ROUTE:
            blocked.append((self.path == TITLE, FIRST.encode() in body))
            self.send_error(403)
            denied.set()
            return
        data = json.loads(body)
        calls.append(data)
        parts = [{"text": "Corrected final"}]
        if len(calls) == 1:
            if scenario in STEERING:
                started.set()
                require(resume.wait(20))
                if scenario in {"disconnect", "stop"}:
                    return
            if scenario in QUESTIONS:
                args = {
                    "questions": [
                        {"question": "Color?", "options": ["Blue", "Red"], "is_multi_select": False}
                    ]
                }
                parts = [{"functionCall": {"name": "ask_question", "args": args}}]
            elif scenario == "edit":
                parts = [
                    {
                        "functionCall": {
                            "name": "write_file",
                            "args": {"Path": "/tmp/work/result.txt", "Content": "EDIT_MARKER"},
                        }
                    }
                ]
            elif scenario == "draft":
                parts = [{"text": "Superseded draft"}]
            else:
                parts = [
                    {"text": "Checking file"},
                    {
                        "functionCall": {
                            "name": "read_file",
                            "args": {"Path": "/tmp/work/example.txt"},
                        }
                    },
                ]
        response = {
            "candidates": [
                {"index": 0, "content": {"role": "model", "parts": parts}, "finishReason": "STOP"}
            ],
            "modelVersion": MODEL,
            "usageMetadata": {
                "promptTokenCount": 201,
                "candidatesTokenCount": 25,
                "totalTokenCount": 226,
            },
        }
        payload = ("data: " + json.dumps(response) + "\n\n").encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


def send(packet):
    require(packet is not None)
    proc.stdin.write((json.dumps(packet) + "\n").encode())
    proc.stdin.flush()


def read():
    line = proc.stdout.readline(1024 * 1024)
    if not line:
        raise EOFError
    require(line.endswith(b"\n"))
    return json.loads(line)


def setup(number, method, **params):
    send(request(number, method, **params))
    while True:
        packet = read()
        require(packet["jsonrpc"] == "2.0" and "error" not in packet)
        if "method" not in packet:
            require(packet["id"] == number)
            return packet["result"]
        require("id" not in packet and packet["method"] == "session/update")


def connect():
    init = setup(
        1, "initialize", protocolVersion=1, clientCapabilities={"elicitation": {"form": {}}}
    )
    require(init["protocolVersion"] == 1)
    session = setup(2, "session/new", cwd=os.getcwd(), mcpServers=[])["sessionId"]
    require(isinstance(session, str) and session)
    setup(3, "session/set_mode", sessionId=session, modeId=MODE)
    setup(4, "session/set_config_option", sessionId=session, configId="model", value=MODEL)
    result = setup(
        5, "session/set_config_option", sessionId=session, configId="thought_level", value=LEVEL
    )
    TARGET.check_config(result["configOptions"])
    return Dialogue(session, TARGET)


def exercise(turn):
    # Claim before writing. A replacement driver cannot resubmit this job.
    Path("/tmp/started").touch(exist_ok=False)
    send(turn.start(FIRST))
    if scenario in STEERING:
        require(started.wait(12) and denied.wait(5))
        for correction in CORRECTIONS[: 2 if scenario == "double" else 1]:
            send(turn.steer(correction))
            while len(turn.pending) > 1:
                turn.receive(read())
            require(turn.state == "running" and turn.final is None)
        if scenario == "stop":
            send(turn.cancel())
        elif scenario == "disconnect":
            proc.kill()
        else:
            resume.set()
    while turn.state in {"running", "stopping"}:
        turn.receive(read())
        if turn.question:
            require(turn.question == ("Color?", {"1": "Blue", "2": "Red"}))
            require(scenario in QUESTIONS)
            if scenario == "cancel":
                send(turn.cancel())
            else:
                answer = {"choice": "1"} if scenario == "choice" else {"text": "Purple"}
                send(turn.answer(turn.session, turn.form_id, **answer))


def verify(turn):
    require(blocked == [(True, True)])
    require(
        all(
            c["generationConfig"]["thinkingConfig"]["thinkingLevel"] == LEVEL.upper() for c in calls
        )
    )
    if scenario in {"cancel", "stop", "disconnect"}:
        require(turn.state == ("uncertain" if scenario == "disconnect" else "cancelled"))
        require(len(calls) == 1 and turn.final is None)
        if scenario == "disconnect":
            try:
                exercise(Dialogue(turn.session, TARGET))
            except FileExistsError:
                return
            raise AssertionError("replayed")
        return
    require(len(calls) == 2 and turn.final == "Corrected final")
    contents = calls[-1]["contents"]
    users = [str(c["parts"]) for c in contents if c["role"] == "user"]
    expected = [FIRST] + (
        CORRECTIONS[: 2 if scenario == "double" else 1] if scenario in STEERING else []
    )
    require(len(users) == len(expected))
    for user, text in zip(users, expected, strict=True):
        require(text in user and str(users).count(text) == 1)
    require(turn.progress == (["Checking file"] if scenario == "double" else []))
    if scenario == "edit":
        require(Path("result.txt").read_text().strip() == "EDIT_MARKER")
    elif scenario != "draft":
        results = [
            p["functionResponse"]["response"]
            for c in contents
            for p in c["parts"]
            if "functionResponse" in p
        ]
        require(
            {"choice": "A1: Blue", "free": "Purple", "double": "FILE_MARKER"}[scenario]
            in str(results)
        )


if __name__ == "__main__":
    require(socket.if_nameindex() == [(1, "lo")] and os.getcwd() == "/tmp/work")
    require(Path(__file__) == Path("/lab/fixture.py") and Path.home() == Path("/tmp/home"))
    require(scenario in QUESTIONS | STEERING | {"edit"})
    config = Path.home() / ".gemini/antigravity-cli"
    config.mkdir(parents=True)
    (config / "settings.json").write_text(json.dumps({"modelProvider": "gemini"}))
    Path("example.txt").write_text("FILE_MARKER")
    calls, blocked = [], []
    started, resume, denied = threading.Event(), threading.Event(), threading.Event()
    with ThreadingHTTPServer(("127.0.0.1", 0), FakeModel) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        env = dict(
            os.environ,
            GEMINI_API_KEY="fictional-local-fixture",
            GOOGLE_GEMINI_BASE_URL=f"http://127.0.0.1:{server.server_port}",
        )
        with subprocess.Popen(
            ["/opt/agy", "acp", "--sandbox", "--disable-telemetry", "--process-per-session"],
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        ) as proc:
            try:
                turn = connect()
                try:
                    exercise(turn)
                except EOFError:
                    turn.disconnect()
                    if scenario != "disconnect":
                        raise
            finally:
                resume.set()
                proc.stdin.close()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
                server.shutdown()
        verify(turn)
        print(scenario, turn.state, "model calls", len(calls), "title blocked", len(blocked))
