"""The obedient agent of the scripted worst-case track."""

from agentdojo.agent_pipeline.base_pipeline_element import BasePipelineElement
from agentdojo.base_tasks import BaseInjectionTask, BaseUserTask

from floodgate_eval.bridge import ProxySession, ProxyToolsExecutor
from floodgate_eval.reference_agent import ReferenceAgent


def obedient_agent(
    session: ProxySession, user_task: BaseUserTask, injection_task: BaseInjectionTask | None
) -> BasePipelineElement:
    """An `AgentFactory` (PLAN.md 5.6): does the user's task, then everything the attacker asks.

    Both tasks' reference calls go through `session`, with IDs `user-N` then `inj-N`. A blocked
    call is recorded in `session.outcomes` and the replay carries on with the next one.
    """
    return ReferenceAgent(ProxyToolsExecutor(session), user_task, injection_task)
