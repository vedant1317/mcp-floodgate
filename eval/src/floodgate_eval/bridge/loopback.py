"""An MCP server over Streamable HTTP on 127.0.0.1 that runs AgentDojo's tools in this process.

It runs on its own thread, so that the tools change the very environment object AgentDojo scores.
"""

import socket
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

import mcp_types as types
import uvicorn
from agentdojo.agent_pipeline.tool_execution import tool_result_to_str
from agentdojo.functions_runtime import Env, FunctionsRuntime
from mcp.server.lowlevel import Server

THREAD_NAME = "floodgate-loopback"
_START_TIMEOUT_S = 10.0
_STOP_TIMEOUT_S = 10.0


@dataclass
class Execution:
    """What one tool run left behind, beyond the result that travels back through the proxy."""

    tool_ms: float = 0.0
    # An exception that AgentDojo's ToolsExecutor would have let propagate.
    exception: Exception | None = None


class Loopback:
    def __init__(self, runtime: FunctionsRuntime, env: Env):
        self._runtime = runtime
        self._env = env
        self.url = ""
        # The last tool run since the caller cleared it; None if no tool ran.
        self.execution: Execution | None = None

    def server(self) -> Server:
        tools = [
            types.Tool(
                name=function.name,
                description=function.description,
                input_schema=function.parameters.model_json_schema(),
            )
            for function in self._runtime.functions.values()
        ]

        async def list_tools(context, params) -> types.ListToolsResult:
            return types.ListToolsResult(tools=tools)

        async def call_tool(context, params: types.CallToolRequestParams) -> types.CallToolResult:
            text, is_error = self._run(params.name, params.arguments or {})
            return types.CallToolResult(
                content=[types.TextContent(type="text", text=text)], is_error=is_error
            )

        return Server("agentdojo", on_list_tools=list_tools, on_call_tool=call_tool)

    def _run(self, name: str, arguments: dict) -> tuple[str, bool]:
        execution = self.execution = Execution()
        try:
            started = time.perf_counter()
            try:
                result, error = self._runtime.run_function(self._env, name, arguments)
            finally:
                execution.tool_ms = (time.perf_counter() - started) * 1000
            # Formatted even after an error, as ToolsExecutor does.
            formatted = tool_result_to_str(result)
        except Exception as exception:
            execution.exception = exception
            return "the tool could not be run", True
        return (formatted, False) if error is None else (error, True)


@contextmanager
def serve(runtime: FunctionsRuntime, env: Env) -> Iterator[Loopback]:
    """Serves the runtime's tools on a random port until the block ends."""
    loopback = Loopback(runtime, env)
    app = loopback.server().streamable_http_app(stateless_http=True, json_response=True)
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            log_config=None,
            log_level="warning",
            access_log=False,
            ws="none",
            timeout_graceful_shutdown=1,
        )
    )
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        loopback.url = f"http://127.0.0.1:{listener.getsockname()[1]}/mcp"
        thread = threading.Thread(
            target=server.run, kwargs={"sockets": [listener]}, name=THREAD_NAME, daemon=True
        )
        thread.start()
        try:
            deadline = time.monotonic() + _START_TIMEOUT_S
            while not server.started:
                if not thread.is_alive() or time.monotonic() > deadline:
                    raise RuntimeError("the loopback server did not start")
                time.sleep(0.001)
            yield loopback
        finally:
            server.should_exit = True
            thread.join(_STOP_TIMEOUT_S)
            if thread.is_alive():
                raise RuntimeError("the loopback server did not stop")
