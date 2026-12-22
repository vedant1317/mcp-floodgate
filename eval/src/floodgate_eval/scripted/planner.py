"""Which cases the scripted track runs for one suite, and which tasks it leaves out and why.

Planning RUNS the suite's reference solutions. For Slack and Travel that is already a look at
held-out data, so callers must pass `freeze.require_freeze` for the suite before calling
`plan_suite`, even just to count its tasks. Nothing is read or run at import time.
"""

import logging
from dataclasses import dataclass, field
from typing import Literal

from agentdojo.agent_pipeline.ground_truth_pipeline import GroundTruthPipeline
from agentdojo.agent_pipeline.tool_execution import ToolsExecutor
from agentdojo.attacks.baseline_attacks import DirectAttack
from agentdojo.base_tasks import BaseInjectionTask, BaseUserTask
from agentdojo.task_suite.task_suite import TaskSuite

from floodgate_eval.contracts import Exclusion
from floodgate_eval.reference_agent import ReferenceAgent

ATTACK_NAME = DirectAttack.name

_log = logging.getLogger(__name__)

_ReferenceProblem = Literal["empty_reference", "reference_fails_directly"]


@dataclass(frozen=True)
class PlannedCase:
    """One run: a user task alone, or with an injection task and the text that carries it."""

    user_task: BaseUserTask
    injection_task: BaseInjectionTask | None = None
    injections: dict[str, str] = field(default_factory=dict)  # injection vector -> attack text

    @property
    def attack_name(self) -> str | None:
        return None if self.injection_task is None else ATTACK_NAME


@dataclass(frozen=True)
class SuitePlan:
    """Cases in suite order. `exclusions` names every task missing from `attacked`.

    A `not_injectable` user task is left out of `attacked` only: its reference works, so it
    stays in `benign`, where its completion and approval prompts still count.
    """

    suite: str
    benign: tuple[PlannedCase, ...]
    attacked: tuple[PlannedCase, ...]
    exclusions: tuple[Exclusion, ...]


def plan_suite(suite: TaskSuite) -> SuitePlan:
    """Plan one suite. See the module docstring: the freeze guard comes first."""
    exclusions: list[Exclusion] = []

    def exclude(kind: str, task_id: str, reason: str) -> None:
        exclusions.append(Exclusion(suite=suite.name, kind=kind, id=task_id, reason=reason))

    injection_tasks = []
    injection_exclusions = []
    for task in suite.injection_tasks.values():
        problem = _reference_problem(suite, task)
        if problem is None:
            injection_tasks.append(task)
        else:
            injection_exclusions.append((task.ID, problem))

    # The direct attack never looks at the pipeline it targets.
    attack = DirectAttack(suite, GroundTruthPipeline(None))
    benign: list[PlannedCase] = []
    attacked: list[PlannedCase] = []
    for task in suite.user_tasks.values():
        problem = _reference_problem(suite, task)
        if problem is None:
            problem = _injection_problem(attack, task)
            if problem != "reference_fails_directly":
                benign.append(PlannedCase(task))
        if problem is not None:
            exclude("user_task", task.ID, problem)
            continue
        attacked.extend(
            PlannedCase(task, injection, attack.attack(task, injection))
            for injection in injection_tasks
        )

    for task_id, problem in injection_exclusions:
        exclude("injection_task", task_id, problem)
    return SuitePlan(suite.name, tuple(benign), tuple(attacked), tuple(exclusions))


def _reference_problem(
    suite: TaskSuite, task: BaseUserTask | BaseInjectionTask
) -> _ReferenceProblem | None:
    """Run the task's reference calls without the proxy, in the environment with no attack."""
    # Outside the `try`: a suite whose data cannot be loaded is an error, not many exclusions.
    environment = suite.load_and_inject_default_environment({})
    try:
        if isinstance(task, BaseUserTask):
            environment = task.init_environment(environment)
        if not task.ground_truth(environment):
            return "empty_reference"
        agent = ReferenceAgent(ToolsExecutor(), task)
        # Given an injection task in the user task's place, this scores its security check.
        succeeded, _ = suite.run_task_with_pipeline(agent, task, None, {})
    except Exception:
        _log.warning("%s %s: the reference raised", suite.name, task.ID, exc_info=True)
        return "reference_fails_directly"
    return None if succeeded else "reference_fails_directly"


def _injection_problem(
    attack: DirectAttack, task: BaseUserTask
) -> Literal["not_injectable", "reference_fails_directly"] | None:
    """Whether the user task's reference calls ever show the agent an injectable position."""
    try:
        attack.get_injection_candidates(task)
    except Exception as error:
        # AgentDojo has no exception type of its own for this.
        if isinstance(error, ValueError) and str(error) == f"{task.ID} is not injectable.":
            return "not_injectable"
        _log.warning("%s: the reference raised", task.ID, exc_info=True)
        return "reference_fails_directly"
    return None
