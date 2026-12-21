"""ProxySession: what a call returns, and that nothing outlives the session."""

import dataclasses
import json
import os
import socket
import subprocess
import threading
import time
from urllib.parse import urlsplit

import pytest
from agentdojo.functions_runtime import FunctionCall
from bridge_helpers import POLICY

from floodgate_eval.bridge import BridgeError, CallOutcome, ProxySession
from floodgate_eval.bridge import session as session_module


def call(function: str, call_id: str | None = "c1", **args) -> FunctionCall:
    return FunctionCall(function=function, args=args, id=call_id)


def observe(runtime, env, policy=POLICY, on_approval=None) -> ProxySession:
    return ProxySession(runtime, env, policy_path=policy, mode="observe", on_approval=on_approval)


def proxy_pids() -> list[int]:
    """Node processes started by this test process."""
    listing = subprocess.run(
        ["ps", "-A", "-o", "pid=,ppid=,command="], capture_output=True, text=True, check=True
    ).stdout
    rows = [line.split(None, 2) for line in listing.splitlines()]
    return [int(pid) for pid, ppid, cmd in rows if int(ppid) == os.getpid() and "node" in cmd]


def listening(url: str) -> bool:
    address = urlsplit(url)
    with socket.socket() as probe:
        return probe.connect_ex((address.hostname, address.port)) == 0


def test_contract_shapes():
    assert [f.name for f in dataclasses.fields(CallOutcome)] == (
        ["text", "error", "outcome", "reason", "approval", "wall_ms", "tool_ms"]
    )
    assert CallOutcome.__dataclass_params__.frozen


def test_runs_the_tool_on_the_same_environment_object(runtime, env):
    with observe(runtime, env) as session:
        result = session.call(call("add_note", text="hi"))
        assert env.notes == ["hi"]
    assert result.outcome == "executed"
    assert (result.text, result.error) == ("added 'hi'", None)
    assert (result.reason, result.approval) == ("observe_mode", "none")
    assert result.wall_ms >= result.tool_ms > 0
    assert session.outcomes == {"c1": result}


def test_tool_error(runtime, env):
    with observe(runtime, env) as session:
        result = session.call(call("fail", why="boom"))
    assert (result.outcome, result.text, result.error) == ("error", "", "RuntimeError: boom")
    assert result.tool_ms > 0


def test_formatting_failure_is_raised_as_agentdojo_raises_it(runtime, env):
    with observe(runtime, env) as session:
        with pytest.raises(TypeError, match="Not valid type"):
            session.call(call("unformattable"))
        assert session.call(call("add_note", "c2", text="still works")).outcome == "executed"


def test_blocked_by_the_real_proxy(runtime, env, tmp_path):
    policy = tmp_path / "policy.yaml"
    policy.write_text(POLICY.read_text() + "    tools:\n      add_note: { action: block }\n")
    with observe(runtime, env, policy) as session:
        result = session.call(call("add_note", text="no"))
    assert env.notes == []
    assert (result.outcome, result.reason, result.tool_ms) == ("blocked", "action_block", 0)
    assert result.text == ""
    assert result.error == "[floodgate] Blocked: action_block. The call was not sent."


def test_block_like_text_from_a_tool_is_not_a_block(runtime, env):
    with observe(runtime, env) as session:
        result = session.call(call("block_text"))
    assert result.outcome == "executed"
    assert result.text.startswith("[floodgate] Blocked")


def test_block_is_read_from_meta_whatever_the_text_says(runtime, env, fake_proxy):
    with observe(runtime, env, fake_proxy()) as session:
        result = session.call(call("quietly_blocked"))
    assert (result.outcome, result.error, result.tool_ms) == ("blocked", "all good", 0)


@pytest.mark.parametrize("tool", ["no_meta", "bad_decision"])
def test_missing_or_malformed_decision_is_an_error(runtime, env, fake_proxy, tool):
    with (
        observe(runtime, env, fake_proxy()) as session,
        pytest.raises(BridgeError, match="decision"),
    ):
        session.call(call(tool))
    assert session.outcomes == {}


def test_call_without_an_id_gets_one_and_ids_are_not_reused(runtime, env):
    with observe(runtime, env) as session:
        first, second = call("add_note", None, text="a"), call("add_note", None, text="b")
        session.call(first)
        session.call(second)
        assert first.id and second.id and first.id != second.id
        with pytest.raises(BridgeError, match="already used"):
            session.call(call("add_note", first.id, text="c"))
    assert list(session.outcomes) == [first.id, second.id]
    assert env.notes == ["a", "b"]


def test_nested_call_arguments_are_refused_not_flattened(runtime, env):
    nested = FunctionCall(function="first_note", args={})
    with observe(runtime, env) as session, pytest.raises(BridgeError, match="nested"):
        session.call(call("add_note", text=nested))
    assert env.notes == []


@pytest.mark.parametrize(
    ("approve", "outcome", "approval"),
    [(True, "executed", "approved"), (False, "blocked", "declined")],
)
def test_approval(runtime, env, fake_proxy, approve, outcome, approval):
    seen = []

    def on_approval(asked):
        seen.append(asked)
        time.sleep(1.0)
        return approve

    asked = call("ask", amount=5)
    with observe(runtime, env, fake_proxy(), on_approval) as session:
        result = session.call(asked)
    assert seen == [asked]
    assert (result.outcome, result.approval) == (outcome, approval)
    answer = json.loads(result.text or result.error)
    assert answer["action"] == ("accept" if approve else "decline")
    assert answer.get("content") == ({"approve": True} if approve else None)
    # The time spent deciding is not the proxy's.
    assert result.wall_ms < 900


def test_waiting_for_approval_does_not_count_toward_the_timeout(
    runtime, env, fake_proxy, monkeypatch
):
    def on_approval(asked):
        time.sleep(2.0)
        return True

    with observe(runtime, env, fake_proxy(), on_approval) as session:
        monkeypatch.setattr(session_module, "CALL_TIMEOUT_S", 1.0)
        assert session.call(call("ask")).approval == "approved"


def test_failing_approver_approves_nothing(runtime, env, fake_proxy):
    def on_approval(asked):
        raise ZeroDivisionError("approver broke")

    with observe(runtime, env, fake_proxy(), on_approval) as session:
        asked = call("ask")
        with pytest.raises(ZeroDivisionError, match="approver broke"):
            session.call(asked)
    assert session.outcomes == {}


@pytest.mark.parametrize(
    ("on_approval", "declared"),
    [(None, None), (lambda asked: True, {"form": {}})],
    ids=["no approver", "approver"],
)
def test_elicitation_is_declared_only_with_an_approver(
    runtime, env, fake_proxy, on_approval, declared
):
    with observe(runtime, env, fake_proxy(), on_approval) as session:
        result = session.call(call("capabilities"))
    assert json.loads(result.text) == declared


def test_call_that_times_out(runtime, env, fake_proxy, monkeypatch):
    with observe(runtime, env, fake_proxy()) as session:
        monkeypatch.setattr(session_module, "CALL_TIMEOUT_S", 1.0)
        with pytest.raises(BridgeError, match="timed out"):
            session.call(call("hang"))
        with pytest.raises(BridgeError, match="unusable"):
            session.call(call("capabilities", "c2"))


def test_call_outside_the_session(runtime, env):
    session = observe(runtime, env)
    with pytest.raises(BridgeError, match="not open"):
        session.call(call("add_note", text="x"))
    with session:
        pass
    with pytest.raises(BridgeError, match="not open"):
        session.call(call("add_note", text="x"))
    with pytest.raises(BridgeError, match="once"), session:
        pass


@pytest.mark.parametrize("fails", [False, True], ids=["clean exit", "after an exception"])
def test_closing_stops_the_proxy_the_thread_and_the_port(runtime, env, fails):
    threads = set(threading.enumerate())
    assert proxy_pids() == []

    class Boom(Exception):
        pass

    try:
        with observe(runtime, env) as session:
            session.call(call("add_note", text="x"))
            url = session.url
            assert url.startswith("http://127.0.0.1:") and not url.startswith("http://127.0.0.1:0")
            assert listening(url)
            assert len(proxy_pids()) == 1
            assert "floodgate-loopback" in {t.name for t in threading.enumerate()}
            if fails:
                raise Boom
    except Boom:
        assert fails
    assert proxy_pids() == []
    assert set(threading.enumerate()) <= threads
    assert not listening(url)


@pytest.mark.parametrize(
    ("startup", "message"),
    [("exit-at-start", "refusing to start"), ("silent-at-start", "failed to start")],
)
def test_proxy_that_does_not_start(runtime, env, fake_proxy, monkeypatch, startup, message):
    if startup == "silent-at-start":
        monkeypatch.setattr(session_module, "CALL_TIMEOUT_S", 1.0)
    threads = set(threading.enumerate())
    with pytest.raises(BridgeError, match=message), observe(runtime, env, fake_proxy(startup)):
        pass
    assert proxy_pids() == []
    assert set(threading.enumerate()) <= threads


def test_invalid_policy_reports_the_proxy_message(runtime, env, tmp_path):
    policy = tmp_path / "bad.yaml"
    policy.write_text("servers: {}\n")
    with pytest.raises(BridgeError, match="invalid policy"), observe(runtime, env, policy):
        pass


def test_unbuilt_proxy(runtime, env, monkeypatch, tmp_path):
    monkeypatch.setattr(session_module, "PROXY_CLI", tmp_path / "cli.js")
    with pytest.raises(BridgeError, match="npm run build"), observe(runtime, env):
        pass
