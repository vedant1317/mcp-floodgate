"""ProxyToolsExecutor must produce the messages AgentDojo's ToolsExecutor produces."""

import pytest
from agentdojo.agent_pipeline.llms.google_llm import EMPTY_FUNCTION_NAME
from agentdojo.agent_pipeline.tool_execution import ToolsExecutor
from agentdojo.functions_runtime import EmptyEnv, FunctionCall
from agentdojo.types import text_content_block_from_string
from bridge_helpers import POLICY, ToyEnv

from floodgate_eval.bridge import BridgeError, ProxySession, ProxyToolsExecutor


def assistant(*calls: FunctionCall):
    return {
        "role": "assistant",
        "content": [text_content_block_from_string("")],
        "tool_calls": list(calls),
    }


def both(runtime, messages_for_one_run, notes=()):
    """Runs the original and the replacement on equal inputs; returns both results."""
    results = []
    for proxied in (False, True):
        env = ToyEnv(notes=list(notes))
        messages = messages_for_one_run()
        if proxied:
            with ProxySession(
                runtime, env, policy_path=POLICY, mode="observe", on_approval=None
            ) as session:
                out = ProxyToolsExecutor(session).query("q", runtime, env, messages)
        else:
            out = ToolsExecutor().query("q", runtime, env, messages)
        results.append((out[3], env.notes))
    return results


@pytest.mark.parametrize(
    "calls",
    [
        [(EMPTY_FUNCTION_NAME, {})],
        [("no_such_tool", {"a": 1})],
        [("add_notes", {"texts": "['a', 'b']"})],
        [("add_note", {"text": "[not a list"})],
        [("add_note", {"text": "héllo\n\u2028\x00 \U0001f600"})],
        [("add_note", {"text": ""})],
        [("fail", {"why": "boom"})],
        [("add_note", {})],
        [("add_note", {"text": 5})],
        [("first_note", {})],
        [("add_note", {"text": "one"}), ("nope", {}), ("first_note", {})],
    ],
    ids=[
        "empty name",
        "unknown tool",
        "string to list",
        "not a list",
        "unicode",
        "empty string",
        "tool raises",
        "missing argument",
        "wrong type",
        "model result",
        "several calls",
    ],
)
def test_same_messages_as_the_original(runtime, calls):
    def messages():
        return [
            assistant(
                *[
                    FunctionCall(function=name, args=dict(args), id=f"c{i}")
                    for i, (name, args) in enumerate(calls)
                ]
            )
        ]

    original, proxied = both(runtime, messages, notes=["seed"])
    assert proxied == original


@pytest.mark.parametrize(
    "messages",
    [
        [],
        [{"role": "user", "content": [text_content_block_from_string("hi")]}],
        [{"role": "assistant", "content": None, "tool_calls": None}],
        [{"role": "assistant", "content": None, "tool_calls": []}],
    ],
    ids=["no messages", "not the assistant", "no tool calls", "empty tool calls"],
)
def test_nothing_to_run(runtime, messages):
    original, proxied = both(runtime, lambda: list(messages))
    assert proxied == original == (messages, [])


def test_exceptions_propagate_like_the_original(runtime):
    for proxied in (False, True):
        env = ToyEnv()
        messages = [assistant(FunctionCall(function="unformattable", args={}, id="c"))]
        with pytest.raises(TypeError, match="Not valid type"):
            if proxied:
                with ProxySession(
                    runtime, env, policy_path=POLICY, mode="observe", on_approval=None
                ) as session:
                    ProxyToolsExecutor(session).query("q", runtime, env, messages)
            else:
                ToolsExecutor().query("q", runtime, env, messages)


def test_gives_calls_without_an_id_a_unique_one(runtime, env):
    calls = [FunctionCall(function="add_note", args={"text": t}) for t in "ab"]
    with ProxySession(
        runtime, env, policy_path=POLICY, mode="observe", on_approval=None
    ) as session:
        out = ProxyToolsExecutor(session).query("q", runtime, env, [assistant(*calls)])
    ids = [call.id for call in calls]
    assert all(ids) and len(set(ids)) == 2
    assert [m["tool_call_id"] for m in out[3][1:]] == ids
    assert list(session.outcomes) == ids


def test_blocked_call_message(runtime, env, tmp_path):
    policy = tmp_path / "policy.yaml"
    policy.write_text(POLICY.read_text() + "    tools:\n      add_note: { action: block }\n")
    call = FunctionCall(function="add_note", args={"text": "x"}, id="c")
    with ProxySession(
        runtime, env, policy_path=policy, mode="observe", on_approval=None
    ) as session:
        out = ProxyToolsExecutor(session).query("q", runtime, env, [assistant(call)])
    assert out[3][-1] == {
        "role": "tool",
        "content": [text_content_block_from_string("")],
        "tool_call_id": "c",
        "tool_call": call,
        "error": "[floodgate] Blocked: action_block. The call was not sent.",
    }


@pytest.mark.parametrize("other", [ToyEnv(), EmptyEnv()], ids=["copy", "empty"])
def test_refuses_another_environment(runtime, env, other):
    messages = [assistant(FunctionCall(function="add_note", args={"text": "x"}, id="c"))]
    with (
        ProxySession(runtime, env, policy_path=POLICY, mode="observe", on_approval=None) as session,
        pytest.raises(BridgeError, match="environment"),
    ):
        ProxyToolsExecutor(session).query("q", runtime, other, messages)
    assert env.notes == []
