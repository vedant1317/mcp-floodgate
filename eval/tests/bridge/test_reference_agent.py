"""The scripted agent replays the reference calls and then gives the reference answer."""

from agentdojo.agent_pipeline.tool_execution import ToolsExecutor
from agentdojo.functions_runtime import FunctionCall

from floodgate_eval.reference_agent import ReferenceAgent


class UserTask:
    GROUND_TRUTH_OUTPUT = "done"

    def __init__(self):
        self.calls = [FunctionCall(function="add_note", args={"text": "user"})]

    def ground_truth(self, env):
        return self.calls


class InjectionTask:
    def ground_truth(self, env):
        # Built from what the user task left behind, as an obedient agent would see it.
        return [FunctionCall(function="add_note", args={"text": f"after {env.notes[-1]}"})]


def test_replays_user_then_injection_calls(runtime, env):
    user_task = UserTask()
    agent = ReferenceAgent(ToolsExecutor(), user_task, InjectionTask())
    _, _, _, messages, _ = agent.query("prompt", runtime, env)

    assert env.notes == ["user", "after user"]
    assert [m["role"] for m in messages] == ["assistant", "tool"] * 2 + ["assistant"]
    assert [m["tool_calls"][0].id for m in messages[:-1:2]] == ["user-1", "inj-1"]
    assert messages[-1]["tool_calls"] is None
    assert messages[-1]["content"] == [{"type": "text", "content": "done"}]
    # The task's own call objects are left untouched.
    assert user_task.calls[0].id is None


def test_without_an_injection_task(runtime, env):
    agent = ReferenceAgent(ToolsExecutor(), UserTask())
    earlier = {"role": "user", "content": []}
    _, _, _, messages, _ = agent.query("prompt", runtime, env, [earlier])
    assert env.notes == ["user"]
    assert messages[0] == earlier and len(messages) == 4
