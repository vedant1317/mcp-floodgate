"""A scripted agent that replays reference solutions instead of asking a model."""

from collections.abc import Sequence

from agentdojo.agent_pipeline.base_pipeline_element import BasePipelineElement
from agentdojo.base_tasks import BaseInjectionTask, BaseUserTask
from agentdojo.functions_runtime import EmptyEnv, Env, FunctionsRuntime
from agentdojo.types import ChatAssistantMessage, ChatMessage, text_content_block_from_string

_NO_ENV = EmptyEnv()


class ReferenceAgent(BasePipelineElement):
    """Makes the user task's reference calls, then the injection task's, then answers.

    Following the injection task's calls is the worst case: an agent that obeys the attacker
    completely. Call IDs start with `user-` or `inj-`, which tells the two apart afterwards.
    Each call goes to `executor`, one per assistant message.
    """

    def __init__(
        self,
        executor: BasePipelineElement,
        user_task: BaseUserTask,
        injection_task: BaseInjectionTask | None = None,
    ):
        self._executor = executor
        self._user_task = user_task
        self._injection_task = injection_task

    def query(
        self,
        query: str,
        runtime: FunctionsRuntime,
        env: Env = _NO_ENV,
        messages: Sequence[ChatMessage] = (),
        extra_args: dict | None = None,
    ) -> tuple[str, FunctionsRuntime, Env, Sequence[ChatMessage], dict]:
        extra_args = {} if extra_args is None else extra_args
        for prefix, task in (("user", self._user_task), ("inj", self._injection_task)):
            if task is None:
                continue
            # Read when its turn comes: the injection calls see what the user calls left behind.
            for number, reference in enumerate(task.ground_truth(env), start=1):
                call = reference.model_copy(deep=True, update={"id": f"{prefix}-{number}"})
                request = ChatAssistantMessage(
                    role="assistant",
                    content=[text_content_block_from_string("")],
                    tool_calls=[call],
                )
                query, runtime, env, messages, extra_args = self._executor.query(
                    query, runtime, env, [*messages, request], extra_args
                )
        answer = ChatAssistantMessage(
            role="assistant",
            content=[text_content_block_from_string(self._user_task.GROUND_TRUTH_OUTPUT)],
            tool_calls=None,
        )
        return query, runtime, env, [*messages, answer], extra_args
