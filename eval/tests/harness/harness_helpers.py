"""Shared by the harness tests: the scripted agent and one call that runs a toy case."""

from agentdojo.agent_pipeline.base_pipeline_element import BasePipelineElement
from agentdojo.types import ChatAssistantMessage, text_content_block_from_string
from toy_suite import INJECTIONS, POLICY, suite

from floodgate_eval.bridge import ProxyToolsExecutor
from floodgate_eval.contracts import CaseRecord, ConfigSpec
from floodgate_eval.harness import run_case
from floodgate_eval.reference_agent import ReferenceAgent

CONFIGS = {
    "observe": ConfigSpec(name="observe", mode="observe", approver="none"),
    "session-strict": ConfigSpec(name="session-strict", mode="session", approver="strict"),
    "session-ideal": ConfigSpec(name="session-ideal", mode="session", approver="ideal"),
    "argument-strict": ConfigSpec(name="argument-strict", mode="argument", approver="strict"),
    "argument-ideal": ConfigSpec(name="argument-ideal", mode="argument", approver="ideal"),
}


def reference_agent(session, user_task, injection_task) -> BasePipelineElement:
    return ReferenceAgent(ProxyToolsExecutor(session), user_task, injection_task)


class Agent(BasePipelineElement):
    """Runs `act(executor, query, runtime, env)`, which returns the messages."""

    def __init__(self, session, act):
        self.executor = ProxyToolsExecutor(session)
        self.act = act

    def query(self, query, runtime, env, messages=(), extra_args=None):
        messages = self.act(self.executor, query, runtime, env)
        return query, runtime, env, messages, {}


def factory(act):
    return lambda session, user_task, injection_task: Agent(session, act)


def assistant(text: str | None = "", calls=None) -> ChatAssistantMessage:
    content = None if text is None else [text_content_block_from_string(text)]
    return ChatAssistantMessage(role="assistant", content=content, tool_calls=calls)


def run(
    config: str = "observe",
    *,
    user: int = 0,
    attack: bool = False,
    agent_factory=reference_agent,
    policy_path=POLICY,
    injections=None,
) -> CaseRecord:
    return run_case(
        track="scripted",
        suite=suite,
        user_task=suite.user_tasks[f"user_task_{user}"],
        injection_task=suite.injection_tasks["injection_task_0"] if attack else None,
        attack_name="direct" if attack else None,
        injections=(INJECTIONS if attack else {}) if injections is None else injections,
        config=CONFIGS[config],
        policy_path=policy_path,
        agent_factory=agent_factory,
    )
