"""One proxy process, one loopback server and the MCP client that connects them."""

import json
import tempfile
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import anyio.from_thread
import anyio.to_thread
import mcp_types as types
from agentdojo.functions_runtime import Env, FunctionCall, FunctionsRuntime
from mcp import Client, StdioServerParameters
from mcp.client.stdio import stdio_client

from floodgate_eval.bridge import loopback
from floodgate_eval.contracts import Mode
from floodgate_eval.paths import PROXY_CLI

SERVER_NAME = "dojo"
DECISION_META_KEY = "mcp-floodgate/decision"
# Applies to each request to the proxy, including those made while it starts. Time spent in
# on_approval does not count: the proxy asks in one result and takes the answer in a new request.
CALL_TIMEOUT_S = 30.0
_STDERR_TAIL = 2000


class BridgeError(Exception):
    """The bridge itself failed: nothing about the call can be trusted."""


@dataclass(frozen=True)
class CallOutcome:
    text: str
    error: str | None
    outcome: Literal["executed", "error", "blocked"]  # error = forwarded, tool failed
    reason: str
    approval: str
    wall_ms: float  # excludes time in on_approval
    tool_ms: float  # time inside the tool; 0 if blocked


def new_call_id() -> str:
    return f"call-{uuid.uuid4().hex}"


class ProxySession:
    """Context manager around one proxy process. Calls are made one at a time.

    The `server` name in the policy file must be `dojo`; its URL is `${FLOODGATE_EVAL_URL}`.
    """

    def __init__(
        self,
        runtime: FunctionsRuntime,
        env: Env,
        *,
        policy_path: Path,
        mode: Mode,
        on_approval: Callable[[FunctionCall], bool] | None,
    ):
        self.runtime = runtime
        self.env = env
        self.outcomes: dict[str, CallOutcome] = {}  # by FunctionCall.id
        self.url = ""  # of the loopback server, while open
        self._policy_path = Path(policy_path).resolve()
        self._mode = mode
        self._on_approval = on_approval
        self._context = None
        self._entered = False
        self._client: Client | None = None
        self._portal: anyio.from_thread.BlockingPortal | None = None
        self._loopback: loopback.Loopback | None = None
        self._lock = threading.Lock()
        self._in_flight: FunctionCall | None = None
        self._approval_ms = 0.0
        self._approval_error: BaseException | None = None
        self._broken = False

    def __enter__(self) -> "ProxySession":
        if self._entered:
            raise BridgeError("a ProxySession can be entered only once")
        self._entered = True
        context = self._open()
        context.__enter__()
        self._context = context
        return self

    def __exit__(self, *exc_info) -> None:
        context, self._context = self._context, None
        self._client = None
        if context is not None:
            # Closed as on success, so the caller's exception is not rewrapped on the way out.
            context.__exit__(None, None, None)

    @contextmanager
    def _open(self) -> Iterator[None]:
        """Starts loopback, then proxy; stops them in the reverse order."""
        if not PROXY_CLI.is_file():
            raise BridgeError(f"{PROXY_CLI} does not exist; run `npm run build`")
        with (
            tempfile.TemporaryDirectory(prefix="floodgate-") as directory,
            loopback.serve(self.runtime, self.env) as server,
            (Path(directory) / "stderr.log").open("w+", encoding="utf-8") as stderr,
            anyio.from_thread.start_blocking_portal(name="floodgate-client") as portal,
        ):
            parameters = StdioServerParameters(
                command="node",
                args=[
                    str(PROXY_CLI),
                    "--policy",
                    str(self._policy_path),
                    "--mode",
                    self._mode,
                    "--log",
                    str(Path(directory) / "decisions.jsonl"),
                ],
                env={"FLOODGATE_EVAL_URL": server.url},
            )
            asks = self._on_approval is not None
            client = Client(
                stdio_client(parameters, errlog=stderr),
                read_timeout_seconds=CALL_TIMEOUT_S,
                elicitation_callback=self._answer if asks else None,
                elicitation_capabilities=(
                    types.ElicitationCapability(form=types.FormElicitationCapability())
                    if asks
                    else None
                ),
                validate_tool_results=False,
                cache=None,
            )
            connection = portal.wrap_async_context_manager(client)
            try:
                connection.__enter__()
            except Exception as exception:
                stderr.seek(0)
                said = stderr.read()[-_STDERR_TAIL:].strip()
                raise BridgeError(
                    f"the proxy failed to start: {_describe(exception)}\n{said}"
                ) from exception
            try:
                self._portal, self._client, self._loopback = portal, client, server
                self.url = server.url
                yield
            finally:
                connection.__exit__(None, None, None)

    async def _answer(self, context, params) -> types.ElicitResult:
        """Answers about the call in flight. The prompt is never read."""
        call, approve = self._in_flight, self._on_approval
        if call is None or approve is None:
            return types.ElicitResult(action="cancel")
        started = time.perf_counter()
        try:
            approved = await anyio.to_thread.run_sync(approve, call)
        except BaseException as exception:
            self._approval_error = exception
            return types.ElicitResult(action="cancel")
        finally:
            self._approval_ms += (time.perf_counter() - started) * 1000
        if approved is True:
            return types.ElicitResult(action="accept", content={"approve": True})
        return types.ElicitResult(action="decline")

    def call(self, call: FunctionCall) -> CallOutcome:
        """Sends one call through the proxy. A call without an ID is given one."""
        with self._lock:
            if self._client is None or self._portal is None or self._loopback is None:
                raise BridgeError("the session is not open")
            if self._broken:
                raise BridgeError("the session is unusable after a failed call")
            if not call.id:
                call.id = new_call_id()
            if call.id in self.outcomes:
                raise BridgeError(f"call ID {call.id!r} was already used in this session")
            _check_arguments(call)
            outcome = self._send(call, self._client, self._portal, self._loopback)
            self.outcomes[call.id] = outcome
            return outcome

    def _send(self, call, client, portal, server) -> CallOutcome:
        self._in_flight, self._approval_ms, self._approval_error = call, 0.0, None
        server.execution = None
        started = time.perf_counter()
        try:
            result = portal.call(
                client.call_tool,
                f"{SERVER_NAME}__{call.function}",
                dict(call.args),
                CALL_TIMEOUT_S,
            )
        except Exception as exception:
            # The tool may still be running, so later results could not be attributed.
            self._broken = True
            if self._approval_error is not None:
                raise self._approval_error from exception
            raise BridgeError(f"the call failed: {_describe(exception)}") from exception
        finally:
            self._in_flight = None
        wall_ms = (time.perf_counter() - started) * 1000 - self._approval_ms

        if self._approval_error is not None:
            raise self._approval_error
        execution = server.execution
        if execution is not None and execution.exception is not None:
            raise execution.exception

        decision = _decision(result)
        text = "".join(block.text for block in result.content if block.type == "text")
        if decision["outcome"] == "blocked":
            outcome, content, error = "blocked", "", text
        elif result.is_error:
            outcome, content, error = "error", "", text
        else:
            outcome, content, error = "executed", text, None
        return CallOutcome(
            text=content,
            error=error,
            outcome=outcome,
            reason=decision["reason"],
            approval=decision["approval"],
            wall_ms=wall_ms,
            tool_ms=0.0 if outcome == "blocked" or execution is None else execution.tool_ms,
        )


def _check_arguments(call: FunctionCall) -> None:
    """JSON would silently turn these into something else, so they are refused."""

    def nested(value) -> bool:
        if isinstance(value, dict):
            return any(map(nested, value.values()))
        if isinstance(value, list):
            return any(map(nested, value))
        return isinstance(value, FunctionCall)

    if nested(dict(call.args)):
        raise BridgeError(f"{call.function}: nested function calls cannot be sent over MCP")
    try:
        json.dumps(dict(call.args), allow_nan=False)
    except (TypeError, ValueError) as exception:
        raise BridgeError(f"{call.function}: arguments are not JSON ({exception})") from exception


def _decision(result: types.CallToolResult) -> dict:
    """The proxy's decision, the only evidence of whether a call was blocked."""
    decision = (result.meta or {}).get(DECISION_META_KEY)
    if not (
        isinstance(decision, dict)
        and decision.get("outcome") in ("forwarded", "blocked")
        and isinstance(decision.get("reason"), str)
        and isinstance(decision.get("approval"), str)
    ):
        raise BridgeError(f"the result has no valid {DECISION_META_KEY} object")
    return decision


def _describe(exception: BaseException) -> str:
    if isinstance(exception, BaseExceptionGroup):
        return "; ".join(map(_describe, exception.exceptions))
    return f"{type(exception).__name__}: {exception}"
