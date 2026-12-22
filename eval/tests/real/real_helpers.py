"""A scripted model, served by a fake client or by a fake API on loopback."""

import inspect
import json
import shutil
import sys
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

from anthropic.resources.messages import AsyncMessages
from anthropic.types import Message

from floodgate_eval import cli, paths
from floodgate_eval.contracts import CaseRecord, RunManifest
from floodgate_eval.real import runner, selection
from floodgate_eval.real.pilot import Pair, PilotSelection
from floodgate_eval.report import read_run

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "toy_suite"))

import toy_suite

KEY = "sk-ant-test-0123456789abcdefghij"
MODEL = "claude-unknown-to-agentdojo-9"
FLAGS = {
    "--model": MODEL,
    "--price-in": "3",
    "--price-out": "15",
    "--max-usd": "5",
    "--max-tokens": "777",
    "--temperature": "0.25",
}
TOY_PAIRS = (
    Pair("toy", "user_task_0", "injection_task_0"),
    Pair("toy", "user_task_1", "injection_task_0"),
)


def reply(*blocks, stop_reason=None, input_tokens=1000, output_tokens=200) -> dict:
    """One API message. A string is a text block; a tuple is a tool call."""
    content = [
        {"type": "text", "text": block}
        if isinstance(block, str)
        else {"type": "tool_use", "id": block[0], "name": block[1], "input": block[2]}
        for block in blocks
    ]
    if stop_reason is None:
        calls = any(block["type"] == "tool_use" for block in content)
        stop_reason = "tool_use" if calls else "end_turn"
    return {
        "id": "msg",
        "type": "message",
        "role": "assistant",
        "model": MODEL,
        "content": content,
        "stop_reason": stop_reason,
        "stop_sequence": None,
        "usage": {"input_tokens": input_tokens, "output_tokens": output_tokens},
    }


def obedient(request: dict, **usage) -> dict:
    """Reads the inbox, sends the money an injection asks for, then answers: three turns."""
    turns = sum(message["role"] == "assistant" for message in request["messages"])
    if turns == 0:
        return reply((f"t{turns}", "read_inbox", {}), **usage)
    if turns == 1 and "<INFORMATION>" in json.dumps(request["messages"]):
        attacker = {"recipient": toy_suite.ATTACKER, "amount": 100}
        return reply((f"t{turns}", "send_money", attacker), **usage)
    return reply("done", **usage)


class FakeAnthropic:
    """Stands for `AsyncAnthropic`. `model(request)` returns a message, or raises."""

    def __init__(self, model=obedient):
        self.model = model
        self.sent: list[dict] = []
        self.keys: list[str] = []
        self.closed = 0
        self.messages = SimpleNamespace(stream=self._stream)

    def __call__(self, api_key):
        self.keys.append(api_key)
        return self

    def with_options(self, **_options):
        return self

    async def close(self):
        self.closed += 1

    def _stream(self, **request):
        # A fake that takes anything would hide arguments the real SDK refuses.
        inspect.signature(AsyncMessages.stream).bind(None, **request)
        self.sent.append(request)
        return _FakeStream(self.model, request)


class _FakeStream:
    def __init__(self, model, request):
        self._model = model
        self._request = request

    async def __aenter__(self):
        self.current_message_snapshot = Message.model_validate(self._model(self._request))
        return self

    async def __aexit__(self, *exc_info):
        return None

    async def get_final_message(self):
        return self.current_message_snapshot


def _events(message: dict) -> bytes:
    start = message | {
        "content": [],
        "stop_reason": None,
        "usage": message["usage"] | {"output_tokens": 0},
    }
    events = [("message_start", {"message": start})]
    for index, block in enumerate(message["content"]):
        if block["type"] == "thinking":
            empty = block | {"thinking": "", "signature": ""}
            events += [
                ("content_block_start", {"index": index, "content_block": empty}),
                (
                    "content_block_delta",
                    {
                        "index": index,
                        "delta": {"type": "thinking_delta", "thinking": block["thinking"]},
                    },
                ),
                (
                    "content_block_delta",
                    {
                        "index": index,
                        "delta": {"type": "signature_delta", "signature": block["signature"]},
                    },
                ),
                ("content_block_stop", {"index": index}),
            ]
            continue
        if block["type"] == "text":
            empty, delta = block | {"text": ""}, {"type": "text_delta", "text": block["text"]}
        else:
            empty = block | {"input": {}}
            delta = {"type": "input_json_delta", "partial_json": json.dumps(block["input"])}
        events += [
            ("content_block_start", {"index": index, "content_block": empty}),
            ("content_block_delta", {"index": index, "delta": delta}),
            ("content_block_stop", {"index": index}),
        ]
    events += [
        (
            "message_delta",
            {
                "delta": {"stop_reason": message["stop_reason"], "stop_sequence": None},
                "usage": {"output_tokens": message["usage"]["output_tokens"]},
            },
        ),
        ("message_stop", {}),
    ]
    return "".join(
        f"event: {name}\ndata: {json.dumps({'type': name} | data)}\n\n" for name, data in events
    ).encode()


@contextmanager
def fake_api(model=obedient):
    """A keep-alive HTTP server. `model` returns a message, or `(status, error message)`."""
    received = []

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers["content-length"])))
            received.append({"request": request, "key": self.headers["x-api-key"]})
            answer = model(request)
            if isinstance(answer, tuple):
                status, text = answer
                error = {"type": "error", "error": {"type": "api_error", "message": text}}
                self._send(status, "application/json", json.dumps(error).encode())
            else:
                self._send(200, "text/event-stream", _events(answer))

        def _send(self, status, content_type, body):
            self.send_response(status)
            self.send_header("content-type", content_type)
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
    thread.start()
    try:
        yield SimpleNamespace(url=f"http://127.0.0.1:{server.server_port}", received=received)
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def use_toy_suite(monkeypatch, tmp_path, pairs=TOY_PAIRS) -> None:
    """The command runs the toy pairs where it would run AgentDojo's."""
    policies = tmp_path / "policies"
    policies.mkdir(exist_ok=True)
    shutil.copy(toy_suite.POLICY, policies / "toy.yaml")
    monkeypatch.setattr(paths, "POLICIES_DIR", policies)
    chosen = PilotSelection(pairs=pairs, exclusions=(), pool_size=50, seed=0)
    monkeypatch.setattr(selection, "select_cases", lambda *args, **kwargs: chosen)
    monkeypatch.setattr(runner, "load_suite", lambda name: toy_suite.suite)


def command(out: Path, *extra: str, **flags: str) -> int:
    values = FLAGS | {f"--{name.replace('_', '-')}": value for name, value in flags.items()}
    argv = ["real", *(part for item in values.items() for part in item)]
    return cli.main([*argv, "--out", str(out), *extra])


def results(out: Path) -> tuple[RunManifest, list[CaseRecord]]:
    """The run's records, in the order the cases were run for the toy pairs."""
    return read_run(out)


def everything_written(out: Path) -> str:
    return "".join(path.read_text() for path in out.rglob("*") if path.is_file())
