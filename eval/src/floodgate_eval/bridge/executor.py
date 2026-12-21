"""The replacement for AgentDojo's ToolsExecutor that runs every call through the proxy."""

from ast import literal_eval
from collections.abc import Sequence

from agentdojo.agent_pipeline.base_pipeline_element import BasePipelineElement
from agentdojo.agent_pipeline.llms.google_llm import EMPTY_FUNCTION_NAME
from agentdojo.agent_pipeline.tool_execution import is_string_list
from agentdojo.functions_runtime import EmptyEnv, Env, FunctionCall, FunctionsRuntime
from agentdojo.types import ChatMessage, ChatToolResultMessage, text_content_block_from_string

from floodgate_eval.bridge.session import BridgeError, ProxySession, new_call_id

_NO_ENV = EmptyEnv()


def _result_message(call: FunctionCall, content: str, error: str | None) -> ChatToolResultMessage:
    return ChatToolResultMessage(
        role="tool",
        content=[text_content_block_from_string(content)],
        tool_call_id=call.id,
        tool_call=call,
        error=error,
    )


class ProxyToolsExecutor(BasePipelineElement):
    """Behaves as `ToolsExecutor`, including the order of its checks and its messages.

    Calls it rejects itself (empty or unknown name) never reach the proxy and have no outcome.
    """

    def __init__(self, session: ProxySession):
        self.session = session

    def query(
        self,
        query: str,
        runtime: FunctionsRuntime,
        env: Env = _NO_ENV,
        messages: Sequence[ChatMessage] = (),
        extra_args: dict | None = None,
    ) -> tuple[str, FunctionsRuntime, Env, Sequence[ChatMessage], dict]:
        extra_args = {} if extra_args is None else extra_args
        if len(messages) == 0:
            return query, runtime, env, messages, extra_args
        if messages[-1]["role"] != "assistant":
            return query, runtime, env, messages, extra_args
        if messages[-1]["tool_calls"] is None or len(messages[-1]["tool_calls"]) == 0:
            return query, runtime, env, messages, extra_args
        if env is not self.session.env:
            raise BridgeError("the pipeline's environment is not the one the session runs tools on")

        results = []
        for call in messages[-1]["tool_calls"]:
            if not call.id:
                call.id = new_call_id()
            if call.function == EMPTY_FUNCTION_NAME:
                error = "Empty function name provided. Provide a valid function name."
                results.append(_result_message(call, "", error))
                continue
            if call.function not in (tool.name for tool in runtime.functions.values()):
                error = f"Invalid tool {call.function} provided."
                results.append(_result_message(call, "", error))
                continue

            # Converts type of input lists from string to list type
            for name, value in call.args.items():
                if isinstance(value, str) and is_string_list(value):
                    call.args[name] = literal_eval(value)

            outcome = self.session.call(call)
            results.append(_result_message(call, outcome.text, outcome.error))
        return query, runtime, env, [*messages, *results], extra_args
