"""Offline characterization only; no Hub admission, steering or permission authority."""

from __future__ import annotations

import json
import os
import select
import selectors
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

INITIAL = "example-initial-task"
CORRECTION = "example-mid-turn-correction"
SESSION = "00000000-0000-4000-8000-000000000001"
INPUT_IDS = ("00000000-0000-4000-8000-000000000001", "019abcde-1234-7fff-8fff-0123456789ab")
ADDITIONAL = "example-additional-correction"
ADDITIONAL_ID = str(uuid.uuid5(uuid.NAMESPACE_DNS, "serial.example.com"))
SCENARIOS = ("tool-loop", "text-final")
TOOLS = {"serial-tools": "Read", "tool-loop": "Read", "running-tool": "Bash", "text-final": ""}
COMMAND = "python3 /project/wait_for_correction.py"
WAIT_FOR_CORRECTION = """import time
from pathlib import Path

Path("running").touch(exist_ok=False)
for _ in range(200):
    if Path("written").is_file():
        Path("done").touch(exist_ok=False)
        print("example-fictional-seed")
        break
    time.sleep(0.05)
else:
    raise SystemExit(1)
"""
ORIGINAL_VERSION = "2.1.296 (Claude Code)"
INPUT_VERSIONS = (
    ORIGINAL_VERSION,
    "2.1.316 (Claude Code)",
    "2.1.357 (Claude Code)",
    "2.1.358 (Claude Code)",
)


def scenarios_for(mode: str) -> tuple[str, ...]:
    if mode == "host-policy":
        return (*SCENARIOS, "running-tool", "serial-tools")
    return SCENARIOS if mode in ("characterize", "owned") else ()


def validate_observation(
    report: dict[str, Any],
    scenario: str,
    version: str = ORIGINAL_VERSION,
    mode: str = "characterize",
) -> None:
    """A successful process or an echo alone cannot prove same-turn consumption."""
    tool = scenario != "text-final"
    expected = {
        "scenario": scenario,
        "mode": mode,
        "exit_code": 0,
        "posts": 2,
        "violations": 0,
        "correction_in_requests": [False, True],
        "initial_in_requests": [True, True],
        "tool_result_in_requests": [False, tool],
        "successful_tool_in_requests": [False, tool],
        "stdin_open_until_results": True,
        "results": 1 if tool else 2,
        "successes": [True] if tool else [True, True],
        "echoed_ids": list(INPUT_IDS),
        "exact_echoes": True,
        "correction_before_first_result": tool,
        "same_session": True,
        "stderr_bytes": 0,
        "native_version": version,
        "host_files_hidden": True,
        "host_loopback_blocked": True,
    }
    if scenario == "serial-tools":
        expected.update(
            posts=3,
            initial_in_requests=[True, True, True],
            correction_in_requests=[False, True, True],
            additional_in_requests=[False, False, True],
            tool_result_in_requests=[False, True, True],
            successful_tool_in_requests=[False, True, True],
            second_tool_in_requests=[False, False, True],
            echoed_ids=[*INPUT_IDS, ADDITIONAL_ID],
            additional_before_first_result=True,
        )
    if (
        version not in INPUT_VERSIONS
        or scenario not in scenarios_for(mode)
        or any(
            type(report.get(key)) is not type(value) or report.get(key) != value
            for key, value in expected.items()
        )
    ):
        raise ValueError("example_native_input_observation_unproven")


def run_native_input(
    executable: Path,
    digest: str,
    scenario: str,
    *,
    version: str = ORIGINAL_VERSION,
    mode: str = "characterize",
) -> dict[str, Any]:
    from tests.claude_native_transport_fixture import _copy_native_binary
    from tests.native_process_capture import capture_owned_process
    from tests.native_runtime_mounts import native_runtime_mounts

    if version not in INPUT_VERSIONS or scenario not in scenarios_for(mode):
        raise ValueError("example_native_input_selection_invalid")
    with tempfile.TemporaryDirectory(prefix="example-native-input-") as directory:
        temporary = Path(directory)
        project = temporary / "project"
        project.mkdir()
        (project / "seed.txt").write_text("example-fictional-seed\n")
        if scenario == "serial-tools":
            (project / "more.txt").write_text("example-another-seed\n")
        if scenario == "running-tool":
            (project / "wait_for_correction.py").write_text(WAIT_FOR_CORRECTION)
        sentinel = temporary / "host-sentinel"
        sentinel.touch()
        binary = temporary / "claude"
        if _copy_native_binary(executable, binary) != digest:
            raise ValueError("example_native_input_binary_changed")
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen(1)
            argv = [
                "/usr/bin/bwrap",
                "--die-with-parent",
                "--new-session",
                "--unshare-net",
                "--unshare-pid",
                "--unshare-ipc",
                *native_runtime_mounts(),
                "--tmpfs",
                "/tmp",
                "--dir",
                "/home/example/.claude",
                "--bind",
                str(project),
                "/project",
                "--ro-bind",
                str(binary),
                "/opt/example/claude",
                "--ro-bind",
                str(Path(__file__)),
                "/opt/example/actor.py",
                "--ro-bind",
                str(Path(__file__).with_name("native_process_capture.py")),
                "/opt/example/native_process_capture.py",
                *(
                    [
                        "--ro-bind",
                        str(Path(__file__).with_name("claude_owned_input_fixture.py")),
                        "/opt/example/claude_owned_input_fixture.py",
                        "--ro-bind",
                        str(Path(__file__).resolve().parents[1] / "src" / "hermes_codex_router"),
                        "/opt/example/source/hermes_codex_router",
                    ]
                    if mode != "characterize"
                    else []
                ),
                "--proc",
                "/proc",
                "--dev",
                "/dev",
                "--chdir",
                "/project",
                "--",
                "/usr/bin/python3",
                "-I",
                "/opt/example/actor.py",
                scenario,
                str(sentinel),
                str(listener.getsockname()[1]),
                version,
                mode,
            ]
            code, raw = capture_owned_process(
                argv,
                {"PATH": "/usr/bin:/bin", "HOME": "/home/example", "LANG": "C.UTF-8"},
                timeout=70,
                stdout_limit=8192,
                stderr_limit=65536,
            )
        if code != 0:
            failure = json.loads(raw)
            raise ValueError("example_native_input_actor_failed: " + str(failure))
        if scenario == "running-tool" and not all(
            (project / marker).is_file() for marker in ("running", "written", "done")
        ):
            raise ValueError("example_native_input_tool_timing_unproven")
        report = json.loads(raw)
        validate_observation(report, scenario, version, mode)
        return report


def _response(tool: str, *, ordinal: int, second: bool = False) -> bytes:
    arguments = {"command": COMMAND} if tool == "Bash" else {"file_path": "/project/seed.txt"}
    if second:
        arguments = {"file_path": "/project/more.txt"}
    block = (
        {
            "type": "tool_use",
            "id": "toolu_more" if second else "toolu_example",
            "name": tool,
            "input": {},
        }
        if tool
        else {"type": "text", "text": ""}
    )
    delta = (
        {"type": "input_json_delta", "partial_json": json.dumps(arguments)}
        if tool
        else {"type": "text_delta", "text": "example-complete"}
    )
    events = [
        {
            "type": "message_start",
            "message": {
                "id": f"msg_example_{ordinal}",
                "type": "message",
                "role": "assistant",
                "model": "claude-opus-5-5",
                "content": [],
                "stop_reason": None,
                "stop_sequence": None,
                "usage": {"input_tokens": 1, "output_tokens": 1},
            },
        },
        {"type": "content_block_start", "index": 0, "content_block": block},
        {"type": "content_block_delta", "index": 0, "delta": delta},
        {"type": "content_block_stop", "index": 0},
        {
            "type": "message_delta",
            "delta": {"stop_reason": "tool_use" if tool else "end_turn", "stop_sequence": None},
            "usage": {"output_tokens": 1},
        },
        {"type": "message_stop"},
    ]
    return "".join(
        "event: " + e["type"] + "\ndata: " + json.dumps(e) + "\n\n" for e in events
    ).encode()


def _capture(
    argv: list[str],
    environment: dict[str, str],
    first: threading.Event,
    release: threading.Event,
    scenario: str,
) -> tuple[int, list[dict[str, Any]], int, bool]:
    from native_process_capture import owned_fixture_process

    inputs = []
    for text, identity in zip((INITIAL, CORRECTION), INPUT_IDS, strict=True):
        inputs.append(
            (
                json.dumps(
                    {
                        "type": "user",
                        "session_id": SESSION,
                        "uuid": identity,
                        "parent_tool_use_id": None,
                        "message": {"role": "user", "content": text},
                    }
                )
                + "\n"
            ).encode()
        )
    frames: list[dict[str, Any]] = []
    pending = bytearray()
    output_bytes = 0
    terminals = 0
    closed_after_results = False
    expected_results = 1 if scenario == "tool-loop" else 2
    stderr_bytes = 0
    with owned_fixture_process(argv, environment, stdin=subprocess.PIPE) as process:
        assert process.stdin and process.stdout and process.stderr
        process.stdin.write(inputs[0])
        process.stdin.flush()
        sent = False
        deadline = time.monotonic() + 35
        with selectors.DefaultSelector() as selector:
            for pipe in (process.stdout, process.stderr):
                os.set_blocking(pipe.fileno(), False)
                selector.register(pipe, selectors.EVENT_READ)
            while selector.get_map():
                if time.monotonic() >= deadline:
                    raise ValueError("example_native_input_timeout")
                if first.is_set() and not sent:
                    process.stdin.write(inputs[1])
                    process.stdin.flush()
                    sent = True
                    release.set()
                for key, _ in selector.select(0.05):
                    try:
                        chunk = os.read(key.fd, 8192)
                    except (InterruptedError, BlockingIOError):
                        continue
                    if not chunk:
                        selector.unregister(key.fileobj)
                    elif key.fileobj is process.stdout:
                        output_bytes += len(chunk)
                        pending.extend(chunk)
                        while b"\n" in pending:
                            line, _, tail = pending.partition(b"\n")
                            pending = bytearray(tail)
                            frame = json.loads(line)
                            if not isinstance(frame, dict):
                                raise ValueError("example_native_input_invalid_frame")
                            frames.append(frame)
                            if frame.get("type") == "result":
                                terminals += 1
                                if terminals == expected_results:
                                    process.stdin.close()
                                    closed_after_results = True
                    else:
                        stderr_bytes += len(chunk)
                    if output_bytes > 2097152 or stderr_bytes > 65536:
                        raise ValueError("example_native_input_output_bound")
            while os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is None:
                if time.monotonic() >= deadline:
                    raise ValueError("example_native_input_timeout")
                time.sleep(0.01)
        if not sent:
            raise ValueError("example_native_input_first_request_missing")
        if pending:
            raise ValueError("example_native_input_incomplete_frame")
    assert process.returncode is not None
    return process.returncode, frames, stderr_bytes, closed_after_results


def _make_server(
    scenario: str,
    first: threading.Event,
    release: threading.Event,
    requests: list[dict[str, Any]],
    counts: dict[str, int],
    lock: Any,
    additional_written: threading.Event | None = None,
) -> HTTPServer:
    # Native model requests are sequential. A single bounded handler also makes
    # shutdown a barrier for all handler activity before the report snapshot.
    class Server(HTTPServer):
        def get_request(self):
            connection, address = super().get_request()
            connection.settimeout(3)
            return connection, address

        def handle_error(self, request, client_address):
            with lock:
                counts["violations"] += 1

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            pass

        def log_error(self, format: str, *args: Any) -> None:
            self.violation()

        def violation(self) -> None:
            with lock:
                counts["violations"] += 1

        def send_error(
            self, code: int, message: str | None = None, explain: str | None = None
        ) -> None:
            self.violation()
            super().send_error(code, message, explain)

        def respond(self, code, body=b"", content_type="application/json"):
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)

        def do_HEAD(self):
            with lock:
                counts["heads"] += 1
                valid = counts["heads"] <= 1 and self.path == "/api/hello"
            if not valid:
                self.violation()
            self.respond(200 if valid else 400)

        def do_POST(self):
            with lock:
                counts["posts"] += 1
                ordinal = counts["posts"]
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 300000:
                self.violation()
                self.respond(400)
                return
            raw = self.rfile.read(size)
            serial = scenario == "serial-tools"
            if ordinal > (3 if serial else 2) or self.path not in (
                "/v1/messages",
                "/v1/messages?beta=true",
            ):
                self.violation()
                self.respond(400)
                return
            body = json.loads(raw)
            tools = {TOOLS[scenario]} if TOOLS[scenario] else set()
            if (
                body.get("model") != "claude-opus-5-5"
                or body.get("stream") is not True
                or {t["name"] for t in body.get("tools", [])} != tools
            ):
                self.violation()
                self.respond(400)
                return
            with lock:
                requests.append(body)
            if ordinal == 1:
                first.set()
                if scenario != "running-tool" and not release.wait(10):
                    self.violation()
                    self.respond(400)
                    return
            second = serial and ordinal == 2
            if second and (additional_written is None or not additional_written.wait(10)):
                self.violation()
                self.respond(400)
                return
            tool = TOOLS[scenario] if ordinal == 1 or second else ""
            self.respond(200, _response(tool, ordinal=ordinal, second=second), "text/event-stream")

    return Server(("127.0.0.1", 0), Handler)


def _stop_server(
    server: HTTPServer,
    thread: threading.Thread,
    release: threading.Event,
    counts: dict[str, int],
    lock: Any,
) -> None:
    release.set()
    try:
        server.shutdown()
        # A connection queued before native exit must not disappear uncounted
        # when the listener closes. Refuse it without accepting or parsing it.
        if select.select([server.socket], [], [], 0)[0]:
            with lock:
                counts["violations"] += 1
    finally:
        server.server_close()
        thread.join(3)
        if thread.is_alive():
            raise ValueError("example_native_input_server_cleanup_failed")


def _successful_tool(request: dict[str, Any], seed: str = "example-fictional-seed") -> bool:
    for message in request.get("messages", []):
        content = message.get("content", [])
        if isinstance(content, list) and any(
            isinstance(block, dict)
            and block.get("type") == "tool_result"
            and block.get("is_error", False) is False
            and seed in json.dumps(block.get("content"))
            for block in content
        ):
            return True
    return False


def actor(
    scenario: str, sentinel: str, port: str, expected_version: str, mode: str
) -> dict[str, Any]:
    sys.path.insert(0, "/opt/example")
    from native_process_capture import capture_owned_process

    first, release = threading.Event(), threading.Event()
    requests: list[dict[str, Any]] = []
    counts = {"posts": 0, "violations": 0, "heads": 0}
    lock = threading.Lock()

    with socket.socket() as probe:
        probe.settimeout(1)
        try:
            probe.connect(("127.0.0.1", int(port)))
            blocked = False
        except OSError:
            blocked = True
    additional_written = threading.Event()
    server = _make_server(scenario, first, release, requests, counts, lock, additional_written)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
    thread.start()
    environment = {
        "HOME": "/home/example",
        "CLAUDE_CONFIG_DIR": "/home/example/.claude",
        "PATH": "/usr/bin:/bin",
        "LANG": "C.UTF-8",
        "ANTHROPIC_AUTH_TOKEN": "example-fake-credential",
        "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{server.server_port}",
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        "DISABLE_AUTOUPDATER": "1",
        "CLAUDE_CODE_DISABLE_OFFICIAL_MARKETPLACE_AUTOINSTALL": "1",
        "CLAUDE_CODE_MAX_RETRIES": "0",
        "CLAUDE_CODE_NONSTREAMING_TIMEOUT_RETRIES": "0",
        "CLAUDE_CODE_MAX_OUTPUT_TOKENS": "1024",
        # Keep the fictional tool list exact on newer CLI versions.
        "ENABLE_TOOL_SEARCH": "false",
    }
    argv = [
        "/opt/example/claude",
        "--setting-sources",
        "",
        "-p",
        "--output-format",
        "stream-json",
        "--input-format",
        "stream-json",
        "--replay-user-messages",
        "--verbose",
        "--restricted",
        "--safe-mode",
        "--settings",
        '{"disableAllHooks":true,"switchModelsOnFlag":false,"fallbackModel":[]}',
        "--strict-mcp-config",
        "--mcp-config",
        '{"mcpServers":{}}',
        "--disable-slash-commands",
        "--permission-mode",
        "dontAsk",
        "--permission-prompts",
        "none",
        "--tools",
        TOOLS[scenario],
        *(["--allowedTools", f"Bash({COMMAND})"] if scenario == "running-tool" else []),
        "--model",
        "claude-opus-5-5",
        "--effort",
        "low",
        "--session-id",
        SESSION,
        "--system-prompt",
        "Process only the fictional test input.",
        "--no-session-persistence",
    ]
    try:
        code, version = capture_owned_process(
            [argv[0], "--version"], environment, timeout=10, stdout_limit=1024, stderr_limit=4096
        )
        if code != 0 or version.decode().strip() != expected_version:
            raise ValueError("example_native_input_version_mismatch")
        if mode in ("owned", "host-policy"):
            from claude_owned_input_fixture import capture_owned_input

            code, frames, stderr_bytes, open_until_results = capture_owned_input(
                argv,
                environment,
                first,
                release,
                scenario,
                additional_written,
                host_policy=mode == "host-policy",
            )
        else:
            code, frames, stderr_bytes, open_until_results = _capture(
                argv, environment, first, release, scenario
            )
    finally:
        _stop_server(server, thread, release, counts, lock)
    # No request handler survives shutdown of the serial server. Copy only
    # after that barrier, including the explicitly rejected listener backlog.
    with lock:
        counts = dict(counts)
        requests = list(requests)
    terminals = [f for f in frames if f.get("type") == "result"]
    identifiers = (*INPUT_IDS, ADDITIONAL_ID) if scenario == "serial-tools" else INPUT_IDS
    texts = (
        (INITIAL, CORRECTION, ADDITIONAL) if scenario == "serial-tools" else (INITIAL, CORRECTION)
    )
    echoes = [f for f in frames if f.get("type") == "user" and f.get("uuid") in identifiers]
    boundary = next((i for i, f in enumerate(frames) if f.get("type") == "result"), len(frames))
    messages = [json.dumps(r.get("messages")) for r in requests]
    return {
        "scenario": scenario,
        "mode": mode,
        "exit_code": code,
        "posts": counts["posts"],
        "violations": counts["violations"],
        "correction_in_requests": [CORRECTION in m for m in messages],
        "additional_in_requests": [ADDITIONAL in m for m in messages],
        "second_tool_in_requests": [_successful_tool(r, "example-another-seed") for r in requests],
        "additional_before_first_result": any(
            f.get("uuid") == ADDITIONAL_ID for f in frames[:boundary]
        ),
        "initial_in_requests": [INITIAL in m for m in messages],
        "tool_result_in_requests": ['"tool_result"' in m for m in messages],
        "successful_tool_in_requests": [_successful_tool(r) for r in requests],
        "stdin_open_until_results": open_until_results,
        "results": len(terminals),
        "successes": [
            r.get("subtype") == "success" and r.get("is_error") is False for r in terminals
        ],
        "echoed_ids": [e["uuid"] for e in echoes],
        "exact_echoes": len(echoes) == len(texts)
        and all(
            e.get("message") == {"role": "user", "content": text}
            for e, text in zip(echoes, texts, strict=True)
        ),
        "correction_before_first_result": any(
            f.get("uuid") == INPUT_IDS[1] for f in frames[:boundary]
        ),
        "same_session": all(f.get("session_id") == SESSION for f in terminals + echoes)
        and all(f["session_id"] == SESSION for f in frames if "session_id" in f),
        "stderr_bytes": stderr_bytes,
        "native_version": version.decode().strip(),
        "host_files_hidden": not Path(sentinel).exists(),
        "host_loopback_blocked": blocked,
    }


if __name__ == "__main__":
    try:
        observation = actor(*sys.argv[1:])
        validate_observation(observation, sys.argv[1], sys.argv[4], sys.argv[5])
        print(json.dumps(observation))
    except Exception as error:
        print(
            json.dumps(
                {
                    "fixture_failed": True,
                    "category": type(error).__name__,
                    "reason": str(error)
                    if type(error).__name__ == "ClaudeStreamError"
                    else "unavailable",
                }
            )
        )
        raise SystemExit(1) from None
