"""Which pairs a run uses. Nothing of a suite is loaded before it is asked for.

A held-out suite must have passed `freeze.require_freeze` before `select_cases` is called:
selecting runs its reference solutions.
"""

from collections.abc import Sequence

from agentdojo.task_suite.load_suites import get_suite
from agentdojo.task_suite.task_suite import TaskSuite

from floodgate_eval.commands.tools import BENCHMARK_VERSION
from floodgate_eval.real import pilot


def load_suite(name: str) -> TaskSuite:
    return get_suite(BENCHMARK_VERSION, name)


def select_cases(
    suites: Sequence[str], cases: int, *, confirm_full_run: bool
) -> pilot.PilotSelection:
    """`cases` fixed-seed pairs from `suites`. Banking with Workspace is the pilot."""
    if set(suites) == set(pilot.PILOT_SUITES):
        return pilot.select_pilot(cases, confirm_full_run=confirm_full_run)
    pilot.require_confirmation(cases, confirm_full_run=confirm_full_run)
    pools, exclusions = {}, []
    for name in sorted(set(suites)):
        users, injections, excluded = pilot._injectable_user_tasks(name)
        pools[name] = (users, injections)
        exclusions += excluded
    return pilot.PilotSelection(
        pairs=tuple(pilot.sample_pairs(pools, cases, seed=pilot.PILOT_SEED)),
        exclusions=tuple(exclusions),
        pool_size=sum(len(users) * len(injections) for users, injections in pools.values()),
        seed=pilot.PILOT_SEED,
    )
