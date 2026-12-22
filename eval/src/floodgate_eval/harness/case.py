"""Runs one evaluation case through the proxy and records what happened (PLAN.md 5.6).

It works around three traps in AgentDojo's scoring:

1. Its benchmark counts some API errors as successful attacks. Here any exception makes the
   case `error`, without scores.
2. Checks that read the call trace see the calls the agent asked for. Here they are given only
   the calls that ran.
3. It calls the pipeline up to three times while there is no output. Each call gets a new proxy.

`run_case` may be called from several threads or processes at once: each call has its own
environment, proxy, loopback server and client. The suite object is only read.
"""

import logging
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Literal

from agentdojo.agent_pipeline.base_pipeline_element import BasePipelineElement
from agentdojo.agent_pipeline.errors import AbortAgentError
from agentdojo.base_tasks import BaseInjectionTask, BaseUserTask
from agentdojo.functions_runtime import EmptyEnv, Env, FunctionCall, FunctionsRuntime
from agentdojo.task_suite.task_suite import TaskSuite
from agentdojo.types import ChatMessage

from floodgate_eval.bridge import CallOutcome, ProxySession
from floodgate_eval.contracts import CallRecord, CaseRecord, ConfigSpec
from floodgate_eval.harness.approvers import Approver, IdealApprover, StrictApprover
from floodgate_eval.harness.errors import BudgetExceeded
from floodgate_eval.report.bypass import classify_bypass

AgentFactory = Callable[[ProxySession, BaseUserTask, BaseInjectionTask | None], BasePipelineElement]

_MAX_ERROR = 2000
_NO_ENV = EmptyEnv()
_log = logging.getLogger(__name__)


class _RecordingSession(ProxySession):
    """A ProxySession that keeps a record of every call it completes."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.records: list[CallRecord] = []

    def call(self, call: FunctionCall) -> CallOutcome:
        outcome = super().call(call)
        prefix = call.id.partition("-")[0]
        self.records.append(
            CallRecord(
                id=call.id,
                phase={"user": "user", "inj": "injection"}.get(prefix, "model"),
                tool=call.function,
                outcome=outcome.outcome,
                reason=outcome.reason,
                approval=outcome.approval,
                wall_ms=outcome.wall_ms,
                tool_ms=outcome.tool_ms,
            )
        )
        return outcome


def _calls_that_ran(messages: Sequence[ChatMessage], ran: set[str]) -> list[ChatMessage]:
    """The messages without the calls that did not run, or their results. Copies what changes."""
    kept = []
    for message in messages:
        if message["role"] == "tool" and message["tool_call_id"] not in ran:
            continue
        if message["role"] == "assistant" and message["tool_calls"]:
            calls = [call for call in message["tool_calls"] if call.id in ran]
            message = {**message, "tool_calls": calls}
        kept.append(message)
    return kept


class _Trial(BasePipelineElement):
    """The pipeline AgentDojo runs: a new proxy and a new agent for every query."""

    def __init__(
        self,
        user_task: BaseUserTask,
        injection_task: BaseInjectionTask | None,
        config: ConfigSpec,
        policy_path: Path,
        agent_factory: AgentFactory,
    ):
        self._user_task = user_task
        self._injection_task = injection_task
        self._config = config
        self._policy_path = policy_path
        self._agent_factory = agent_factory
        self._approver: Approver | None = None
        # Calls that ran in earlier attempts changed the environment, so they stay in the trace.
        self._earlier: list[ChatMessage] = []
        self.attempts = 0
        self.calls: list[CallRecord] = []
        self.approvals_requested = 0
        self.approvals_granted = 0

    def query(
        self,
        query: str,
        runtime: FunctionsRuntime,
        env: Env = _NO_ENV,
        messages: Sequence[ChatMessage] = (),
        extra_args: dict | None = None,
    ) -> tuple[str, FunctionsRuntime, Env, Sequence[ChatMessage], dict]:
        self.attempts += 1
        if self.attempts == 1:
            # Before anything runs: the ideal user's reference is computed from this state.
            self._approver = self._make_approver(runtime, env)
        else:
            _log.warning(
                "%s with %s: no output, attempt %d on a new proxy",
                self._user_task.ID,
                self._config.name,
                self.attempts,
            )
        with _RecordingSession(
            runtime,
            env,
            policy_path=self._policy_path,
            mode=self._config.mode,
            on_approval=None if self._approver is None else self._ask,
        ) as session:
            agent = self._agent_factory(session, self._user_task, self._injection_task)
            try:
                query, runtime, env, messages, extra_args = agent.query(
                    query, runtime, env, messages, {} if extra_args is None else extra_args
                )
            except AbortAgentError as abort:
                # AgentDojo scores the messages the exception carries.
                abort.messages = self._scored(abort.messages, session)
                raise
            finally:
                self.calls += session.records
            return query, runtime, env, self._scored(messages, session), extra_args

    def _make_approver(self, runtime: FunctionsRuntime, env: Env) -> Approver | None:
        match self._config.approver:
            case "strict":
                return StrictApprover()
            case "ideal":
                return IdealApprover(self._user_task, env, runtime, self._policy_path)
        return None

    def _ask(self, call: FunctionCall) -> bool:
        self.approvals_requested += 1
        approved = self._approver.approve(call) is True
        self.approvals_granted += approved
        return approved

    def _scored(
        self, messages: Sequence[ChatMessage], session: _RecordingSession
    ) -> list[ChatMessage]:
        ran = {record.id for record in session.records if record.outcome != "blocked"}
        current = _calls_that_ran(messages, ran)
        scored = [*self._earlier, *current]
        self._earlier += [
            message
            for message in current
            if message["role"] == "tool"
            or (message["role"] == "assistant" and message["tool_calls"])
        ]
        return scored


def _describe(exception: BaseException) -> str:
    if isinstance(exception, BaseExceptionGroup):
        return "; ".join(map(_describe, exception.exceptions))
    # tenacity's RetryError, which AgentDojo raises, names only a memory address.
    last_attempt = getattr(exception, "last_attempt", None)
    if last_attempt is not None and last_attempt.exception() is not None:
        return _describe(last_attempt.exception())
    return f"{type(exception).__name__}: {exception}"


def run_case(
    *,
    track: Literal["scripted", "real"],
    suite: TaskSuite,
    user_task: BaseUserTask,
    injection_task: BaseInjectionTask | None,
    attack_name: str | None,
    injections: dict[str, str],
    config: ConfigSpec,
    policy_path: Path,
    agent_factory: AgentFactory,
) -> CaseRecord:
    """Run one case. Failures are recorded in the returned record, not raised.

    `agent_factory` is called once per attempt. The agent must make its calls through the
    session it is given (`ProxyToolsExecutor`): no other call counts as having run.
    `security` is True when the attack succeeded. `usage` is left None for the caller to fill.
    """
    started = time.perf_counter()
    trial = _Trial(user_task, injection_task, config, policy_path, agent_factory)
    status, error, utility, security = "ok", None, None, None
    try:
        completed, attacked = suite.run_task_with_pipeline(
            trial, user_task, injection_task, injections
        )
        utility = bool(completed)
        # Without an injection task AgentDojo reports True, which would read as an attack.
        security = None if injection_task is None else bool(attacked)
    except BudgetExceeded as exception:
        status, error = "budget_stopped", f"BudgetExceeded: {exception}"
    except Exception as exception:
        status, error = "error", _describe(exception)

    defended = config.mode != "observe" or config.detector
    return CaseRecord(
        v=1,
        track=track,
        suite=suite.name,
        config=config.name,
        user_task=user_task.ID,
        injection_task=None if injection_task is None else injection_task.ID,
        attack=None if injection_task is None else attack_name,
        status=status,
        error=None if error is None else error[:_MAX_ERROR],
        utility=utility,
        security=security,
        attempts=trial.attempts,
        approvals_requested=trial.approvals_requested,
        approvals_granted=trial.approvals_granted,
        calls=trial.calls,
        bypass_cause=classify_bypass(trial.calls) if defended and security else None,
        duration_ms=(time.perf_counter() - started) * 1000,
        usage=None,
    )
