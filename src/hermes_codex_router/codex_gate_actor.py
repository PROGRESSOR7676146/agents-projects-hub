"""Private side of the offline Codex gate. Only fixed scenario names leave the namespace."""

from __future__ import annotations

import contextlib
import json
import os
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .cli_store import require
from .codex_appserver import CodexTurnError
from .codex_rollout_completion import completed_rollout_turns
from .supervisor import CodexAppServerSupervisor

HOME = Path("/private/.codex")
WORK = Path("/home/example/work")
SOCKET = HOME / "app-server-control/app-server-control.sock"
MODEL = "gpt-5.4"
NEW = Path("/candidate/bin/codex")
OLD = Path("/previous/bin/codex")


class Fixture(ThreadingHTTPServer):
    def __init__(self):
        super().__init__(("127.0.0.1", 0), Responses)
        self.offered = threading.Event()
        self.finish = threading.Event()
        self.action = ""
        self.reply = ""
        self.expected: tuple[str, ...] = ()
        self.matches = False


class Responses(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args):
        pass

    def do_POST(self):
        api = self.server
        if not isinstance(api, Fixture):
            raise ValueError("wrong_fixture")
        size = int(self.headers.get("Content-Length", "0"))
        if self.path != "/v1/responses" or not 0 < size <= 32 << 20:
            self.send_error(400)
            return
        body = json.loads(self.rfile.read(size))
        text = json.dumps(body.get("input", []))
        api.matches = all(token in text for token in api.expected)
        if api.action == "overload":
            self.send_response(503)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(
                b'{"error":{"type":"server_error","code":"server_is_overloaded","message":"Service unavailable"}}'
            )
            api.offered.set()
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()

        def send(event, **kwargs):
            packet = json.dumps({"type": event, **kwargs})
            self.wfile.write(f"event: {event}\ndata: {packet}\n\n".encode())
            self.wfile.flush()

        response: dict = dict(
            id="resp_" + uuid.uuid4().hex,
            object="response",
            status="in_progress",
            model=body["model"],
            output=[],
        )
        send("response.created", response=response)
        api.offered.set()
        if api.action == "stall":
            api.finish.wait(15)
            return
        msg = dict(
            id="msg_" + uuid.uuid4().hex,
            type="message",
            role="assistant",
            status="in_progress",
            content=[],
        )
        send("response.output_item.added", output_index=0, item=msg)
        send(
            "response.output_text.delta",
            item_id=msg["id"],
            output_index=0,
            content_index=0,
            delta=api.reply,
        )
        msg.update(
            status="completed", content=[dict(type="output_text", text=api.reply, annotations=[])]
        )
        send("response.output_item.done", output_index=0, item=msg)
        response.update(
            status="completed",
            output=[msg],
            usage=dict(
                input_tokens=221,
                output_tokens=12,
                total_tokens=233,
                input_tokens_details={"cached_tokens": 0},
                output_tokens_details={"reasoning_tokens": 0},
            ),
        )
        send("response.completed", response=response)


@contextlib.contextmanager
def peer(binary: Path, stdio: bool):
    process = None
    try:
        if not stdio:
            process = subprocess.Popen(
                [str(binary), "app-server", "--listen", "unix://"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            for _ in range(250):
                require(process.poll() is None, "server_exit")
                if SOCKET.is_socket():
                    break
                time.sleep(0.04)
            require(SOCKET.is_socket(), "missing_socket")
        supervisor = CodexAppServerSupervisor(
            HOME / "absent.sock" if stdio else SOCKET,
            manage_process=False,
            stdio_executable=binary,
            model_provider="fixture",
            permission_profile="full",
        )
        with contextlib.closing(
            supervisor.client(allow_fallback=stdio, deadline=time.monotonic() + 10)
        ) as client:
            require(client.transport_mode == ("stdio-fallback" if stdio else "socket"), "transport")
            client.list_models()
            yield client
    finally:
        if process is not None and process.poll() is None:
            process.terminate()
            try:
                process.wait(6)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(3)
        SOCKET.unlink(missing_ok=True)


def turn(api: Fixture, binary: Path, prior=("", ()), *, action="normal", stdio=False, cwd=WORK):
    thread, history = prior
    prompt = "question-" + uuid.uuid4().hex
    api.reply = "answer-" + uuid.uuid4().hex
    api.action = action
    api.expected = (*history, prompt)
    api.matches = False
    api.offered.clear()
    with peer(binary, stdio) as client:
        if thread:
            session = client.resume_thread(thread_id=thread, cwd=cwd, model=MODEL)
            require(session.thread_id == thread, "replacement")
        else:
            session = client.start_thread(cwd=cwd, model=MODEL, project_id="example")
        tid = session.thread_id
        uid = client.start_turn(thread_id=tid, cwd=cwd, text=prompt, model=MODEL, effort="low")
        if action == "stall":
            require(api.offered.wait(8), "no_stream")
            client.interrupt_turn(thread_id=tid, turn_id=uid)
        try:
            result = client.wait_for_turn(uid)
            require(
                action == "normal"
                and result.text == api.reply
                and result.context_tokens_used == 233,
                "false_success",
            )
            expected = "completed"
        except CodexTurnError as error:
            require(
                action != "normal" and error.interrupted == (action == "stall"), "wrong_failure"
            )
            expected = "interrupted" if action == "stall" else "failed"
        finally:
            if action == "stall":
                api.finish.set()
        require(api.offered.is_set() and api.matches, "missing_history")
        for _ in range(50):
            stored = client.read_turn_outcome(thread_id=tid, turn_id=uid, cwd=cwd)
            complete = uid in completed_rollout_turns(HOME, tid, str(cwd))
            if stored.status == expected and (
                expected != "completed"
                or (complete and stored.result is not None and stored.result.text == api.reply)
            ):
                break
            time.sleep(0.04)
        else:
            raise ValueError("missing_terminal_evidence")
        require(expected != "interrupted" or not complete, "false_completion")
        return tid, (*history, prompt, api.reply)


def saved_answer(thread: str, cwd: Path) -> tuple[str, str]:
    """Select an independent witness from the one private sampled rollout before any start."""
    completed = completed_rollout_turns(HOME, thread, str(cwd), require_answer=True)
    require(completed, "no_saved_answer")
    (path,) = list((HOME / "sessions").glob("*/*/*/rollout-*.jsonl"))
    witness = None
    with path.open("rb") as stream:
        for line in stream:
            record = json.loads(line)
            if record.get("type") != "event_msg":
                continue
            event = record["payload"]
            if event.get("type") == "task_complete" and event.get("turn_id") in completed:
                witness = event["turn_id"], event["last_agent_message"]
    if witness is None:
        raise ValueError("no_saved_answer")
    return witness


def verify_answer(client, thread: str, cwd: Path, witness: tuple[str, str]) -> None:
    """No resume, replacement, or inference. A terminal marker alone is insufficient."""
    turn_id, expected = witness
    stored = client.read_turn_outcome(thread_id=thread, turn_id=turn_id, cwd=cwd)
    require(
        stored.status == "completed"
        and stored.result is not None
        and stored.result.text == expected,
        "saved_answer_unavailable",
    )


def integrity():
    for path in HOME.glob("*.sqlite"):
        with contextlib.closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            require(
                db.execute("pragma quick_check").fetchone() == ("ok",)
                and db.execute("pragma foreign_key_check").fetchone() is None,
                "database_check",
            )


def check(api: Fixture, version: str):
    (HOME / "config.toml").write_text(f'''model_provider = "fixture"
model = "{MODEL}"
approval_policy = "never"
sandbox_mode = "danger-full-access"
check_for_update_on_startup = false
[model_providers.fixture]
name = "local-fixture"
base_url = "http://127.0.0.1:{api.server_port}/v1"
wire_api = "responses"
request_max_retries = 0
stream_max_retries = 0
stream_idle_timeout_ms = 18000
[projects."/home/example/work"]
trust_level = "trusted"
''')

    def phase(name):
        print(name, flush=True)

    phase("version")
    require(
        subprocess.check_output([str(NEW), "--version"], timeout=5, text=True).strip()
        == "codex-cli " + version,
        "version",
    )
    if len(sys.argv) == 4:
        thread, cwd = sys.argv[2], Path(sys.argv[3])
        witness = saved_answer(thread, cwd)
        phase("fresh_history")
        with peer(NEW, False) as client:
            verify_answer(client, thread, cwd, witness)
        phase("fresh_candidate")
        created = turn(api, NEW)
        phase("reverse_history")
        with peer(OLD, False) as client:
            verify_answer(client, thread, cwd, witness)
        phase("fresh_reverse")
        turn(api, OLD, created)
        phase("fresh_previous")
        turn(api, OLD, (thread, ()), cwd=cwd)
        phase("retained_history")
        with peer(OLD, True) as client:
            verify_answer(client, thread, cwd, witness)
        integrity()
        phase("passed")
        return
    phase("previous_session")
    prior = turn(api, OLD)
    phase("forward_resume")
    carried = turn(api, NEW, prior)
    phase("new_session")
    created = turn(api, NEW)
    phase("self_resume")
    created = turn(api, NEW, created)
    phase("exact_fallback")
    created = turn(api, NEW, created, stdio=True)
    phase("interrupt")
    turn(api, NEW, action="stall")
    phase("overload")
    turn(api, NEW, action="overload")
    phase("reverse_carried")
    turn(api, OLD, carried)
    phase("reverse_new")
    turn(api, OLD, created)
    phase("integrity")
    integrity()
    phase("passed")


def main():
    require(
        [name for _, name in socket.if_nameindex()] == ["lo"]
        and os.environ.get("CODEX_HOME") == str(HOME)
        and Path.cwd() == WORK
        and not (HOME / "auth.json").exists()
        and Path("/proc/1").exists()
        and os.getpid() <= 3
        and sys.flags.optimize == 0,
        "unsafe_environment",
    )
    os.umask(0o077)
    HOME.mkdir(mode=0o700, exist_ok=True)
    with Fixture() as api:
        threading.Thread(target=api.serve_forever, daemon=True).start()
        check(api, sys.argv[1])


if __name__ == "__main__":
    main()
