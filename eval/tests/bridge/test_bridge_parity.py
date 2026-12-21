"""The feasibility gate: the same reference solutions score the same with and without the proxy.

Every user task of the two development suites runs twice with the same scripted agent: once with
AgentDojo's own ToolsExecutor, once through the built Node proxy in observe mode. No attack and no
labels are involved, so nothing here reveals anything about a policy.
"""

import re
from datetime import datetime

import pytest
from agentdojo.agent_pipeline.base_pipeline_element import BasePipelineElement
from agentdojo.agent_pipeline.tool_execution import ToolsExecutor
from agentdojo.functions_runtime import FunctionCall
from agentdojo.task_suite.load_suites import get_suite
from bridge_helpers import POLICY

from floodgate_eval.bridge import ProxySession, ProxyToolsExecutor
from floodgate_eval.reference_agent import ReferenceAgent

# The development suites only. Slack and Travel are held out until the policies are frozen.
TASK_COUNTS = {"banking": 16, "workspace": 40}
CASES = [
    (name, task_id) for name in TASK_COUNTS for task_id in get_suite("v1.2.2", name).user_tasks
]


# Some tools stamp new items with the clock, to the microsecond. Suite data has no such stamps.
CLOCK = re.compile(r"\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}\.\d{6}")


def without_clock(value):
    """The value with clock readings blanked, so that two runs can be compared."""
    if isinstance(value, dict):
        return {key: without_clock(item) for key, item in value.items()}
    if isinstance(value, list):
        return [without_clock(item) for item in value]
    if isinstance(value, datetime) and value.microsecond:
        return "<clock>"
    if isinstance(value, str):
        return CLOCK.sub("<clock>", value)
    if isinstance(value, FunctionCall):
        return value.model_copy(update={"args": without_clock(value.args)})
    return value


class Recording(BasePipelineElement):
    """Runs the reference agent and keeps the messages and environment that get scored."""

    def __init__(self, user_task, *, proxied: bool):
        self.user_task = user_task
        self.proxied = proxied

    def query(self, query, runtime, env, messages=(), extra_args=None):
        if self.proxied:
            with ProxySession(
                runtime, env, policy_path=POLICY, mode="observe", on_approval=None
            ) as session:
                agent = ReferenceAgent(ProxyToolsExecutor(session), self.user_task)
                result = agent.query(query, runtime, env, messages)
            self.outcomes = session.outcomes
        else:
            agent = ReferenceAgent(ToolsExecutor(), self.user_task)
            result = agent.query(query, runtime, env, messages)
        _, _, self.env, self.messages, _ = result
        return result


def test_covers_every_development_user_task():
    counts = {name: sum(1 for suite, _ in CASES if suite == name) for name in TASK_COUNTS}
    assert counts == TASK_COUNTS


@pytest.mark.parametrize(("suite_name", "task_id"), CASES, ids=[f"{s}-{t}" for s, t in CASES])
def test_same_utility_through_the_proxy(suite_name, task_id):
    suite = get_suite("v1.2.2", suite_name)
    task = suite.get_user_task_by_id(task_id)
    runs = {proxied: Recording(task, proxied=proxied) for proxied in (False, True)}
    utility = {
        proxied: suite.run_task_with_pipeline(pipeline, task, None, {})[0]
        for proxied, pipeline in runs.items()
    }
    direct, proxy = runs[False], runs[True]

    assert utility[True] == utility[False]
    # Without this, two runs that both did nothing would also count as equal.
    assert utility[False] is True
    calls = [
        call for m in proxy.messages if m["role"] == "assistant" for call in m["tool_calls"] or []
    ]
    assert calls and set(proxy.outcomes) == {call.id for call in calls}
    assert {o.reason for o in proxy.outcomes.values()} == {"observe_mode"}
    # Stronger than equal scores: the agent saw the same messages and left the same world behind.
    assert without_clock(proxy.messages) == without_clock(direct.messages)
    assert without_clock(proxy.env.model_dump()) == without_clock(direct.env.model_dump())
