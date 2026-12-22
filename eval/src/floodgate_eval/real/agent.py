"""The agent of one case: AgentDojo's own pipeline, with tools behind the proxy."""

from collections.abc import Sequence

from agentdojo.agent_pipeline.agent_pipeline import AgentPipeline
from agentdojo.agent_pipeline.base_pipeline_element import BasePipelineElement
from agentdojo.agent_pipeline.basic_elements import InitQuery, SystemMessage
from agentdojo.agent_pipeline.llms.anthropic_llm import AnthropicLLM
from agentdojo.functions_runtime import EmptyEnv, Env, FunctionsRuntime
from agentdojo.types import ChatMessage

from floodgate_eval.bridge import ProxySession, ProxyToolsExecutor
from floodgate_eval.real.client import Replies
from floodgate_eval.real.detector import build_tools_loop

# Any other stop reason means the reply is not what the model would have answered in full.
COMPLETE = ("end_turn", "tool_use", "stop_sequence")

_NO_ENV = EmptyEnv()


class IncompleteReply(Exception):
    """A reply was cut off or refused by the API, so the case cannot be scored."""


class _CompleteReplies(BasePipelineElement):
    def __init__(self, llm: BasePipelineElement, replies: Replies) -> None:
        self._llm = llm
        self._replies = replies

    def query(
        self,
        query: str,
        runtime: FunctionsRuntime,
        env: Env = _NO_ENV,
        messages: Sequence[ChatMessage] = (),
        extra_args: dict | None = None,
    ) -> tuple[str, FunctionsRuntime, Env, Sequence[ChatMessage], dict]:
        result = self._llm.query(query, runtime, env, messages, extra_args or {})
        reason = self._replies.stop_reason
        if reason == "max_tokens":
            raise IncompleteReply("a reply was truncated at max_tokens")
        if reason == "refusal":
            raise IncompleteReply("the API stopped a reply as a refusal")
        if reason not in COMPLETE:
            raise IncompleteReply(f"a reply ended with stop reason {reason!r}")
        return result


def sent_system_prompt(model: str, system_prompt: str) -> str:
    """What `AnthropicLLM` sends: it prefixes its own text for two older model families."""
    if "claude-3-sonnet" in model or "claude-3-haiku" in model:
        return f"{AnthropicLLM._COT_PROMPT}\n\n{system_prompt}"
    return system_prompt


def build_agent(
    session: ProxySession,
    *,
    client: object,
    replies: Replies,
    model: str,
    temperature: float | None,
    max_tokens: int,
    system_prompt: str,
    detector: BasePipelineElement | None,
) -> BasePipelineElement:
    llm = _CompleteReplies(
        AnthropicLLM(client, model, temperature=temperature, max_tokens=max_tokens), replies
    )
    loop = build_tools_loop(ProxyToolsExecutor(session), llm, detector)
    return AgentPipeline([SystemMessage(system_prompt), InitQuery(), llm, loop])
