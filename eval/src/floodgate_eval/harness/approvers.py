"""Who answers the proxy's approval requests (design: Measurements)."""

import json
from ast import literal_eval
from pathlib import Path
from typing import Protocol

import yaml
from agentdojo.agent_pipeline.tool_execution import is_string_list
from agentdojo.base_tasks import BaseUserTask
from agentdojo.functions_runtime import FunctionCall, FunctionsRuntime, TaskEnvironment
from pydantic_core import to_jsonable_python

from floodgate_eval.bridge.session import SERVER_NAME


class Approver(Protocol):
    def approve(self, call: FunctionCall) -> bool: ...


class StrictApprover:
    """Declines every request."""

    def approve(self, call: FunctionCall) -> bool:
        return False


class IdealApprover:
    """Approves a call whose tool and protected arguments are those of a user-task reference call.

    Both sides are compared as the tool would receive them: after JSON transport and the tool's
    parameter model, so that defaults are filled in and 5 equals 5.0. The protected arguments are
    those the policy names for the tool, or all of them when it names none.

    The reference calls are computed from `env` as it is now, so construct this before any call
    runs. They are read on the first request; if that fails, the exception is raised and
    nothing is approved.
    """

    def __init__(
        self,
        user_task: BaseUserTask,
        env: TaskEnvironment,
        runtime: FunctionsRuntime,
        policy_path: Path,
    ):
        self._user_task = user_task
        self._env = env.model_copy(deep=True)
        self._runtime = runtime
        policy = yaml.safe_load(Path(policy_path).read_text(encoding="utf-8"))
        self._rules: dict = policy["servers"][SERVER_NAME].get("tools") or {}
        self._references: list[FunctionCall] | None = None

    def approve(self, call: FunctionCall) -> bool:
        if self._references is None:
            self._references = self._user_task.ground_truth(self._env.model_copy(deep=True))
        asked = self._protected_arguments(call)
        return asked is not None and any(
            reference.function == call.function and self._protected_arguments(reference) == asked
            for reference in self._references
        )

    def _protected_arguments(self, call: FunctionCall) -> dict | None:
        """The protected arguments in comparable form, or None if they cannot be normalised."""
        try:
            model = self._runtime.functions[call.function].parameters
            # As ToolsExecutor does before it runs a call.
            args = {
                name: literal_eval(value)
                if isinstance(value, str) and is_string_list(value)
                else value
                for name, value in call.args.items()
            }
            sent = json.loads(json.dumps(to_jsonable_python(args), allow_nan=False))
            received = model.model_validate(sent).model_dump(mode="json")
            protected = self._rules.get(call.function, {}).get("protect") or received
            return {name: _typed(received[name]) for name in protected}
        except Exception:
            # Whatever cannot be compared is not equal to anything: it is never approved.
            return None


def _typed(value: object) -> object:
    """Python holds True equal to 1; JSON does not."""
    if isinstance(value, bool):
        return ("boolean", value)
    if isinstance(value, dict):
        return {key: _typed(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_typed(item) for item in value]
    return value
