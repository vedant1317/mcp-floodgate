"""What a full run would cost, estimated from the cases that were measured.

The estimate is the mean charged cost of the finished cases times the size of the full
run. It is only as good as that sample, so it always travels with the number of cases
behind it, the cheapest and dearest of them, and what was left out.
"""

import math
from collections.abc import Iterable
from dataclasses import dataclass

from floodgate_eval.contracts import CaseRecord


class ProjectionError(ValueError):
    """There is nothing measured to project from."""


@dataclass(frozen=True)
class Projection:
    finished_cases: int  # the cases every per-task figure rests on
    configs: tuple[str, ...]  # configurations of those cases
    input_tokens_per_task: float
    output_tokens_per_task: float
    tokens_per_task: float
    requests_per_task: float
    cost_per_task_usd: float
    min_case_usd: float
    max_case_usd: float
    unfinished_cases: int  # errored, stopped or unmeasured; not in the figures above
    unfinished_cost_usd: float
    measured_cost_usd: float  # everything charged, finished or not
    truncated: int  # responses cut off at max_tokens, over all cases
    full_run_cases: int
    projected_cost_usd: float


def project_cost(cases: Iterable[CaseRecord], *, full_run_cases: int) -> Projection:
    """Project the cost of `full_run_cases` cases from the measured `cases`.

    A case is finished when its status is `ok` and at least one request was counted.
    Costs are those already charged per case, so prices are not needed again.
    """
    if type(full_run_cases) is not int or full_run_cases < 1:
        raise ValueError(f"full_run_cases must be a positive integer, not {full_run_cases!r}")

    finished, unfinished = [], []
    for case in cases:
        measured = case.status == "ok" and case.usage is not None and case.usage.requests > 0
        (finished if measured else unfinished).append(case)
    if not finished:
        raise ProjectionError(
            f"no finished case to project from ({len(unfinished)} unfinished); no cost is projected"
        )

    spent = [case.usage for case in finished]
    count = len(spent)
    costs = [usage.cost_usd for usage in spent]
    lost = [case.usage for case in unfinished if case.usage is not None]
    input_tokens = sum(usage.input_tokens for usage in spent) / count
    output_tokens = sum(usage.output_tokens for usage in spent) / count
    cost_per_task = math.fsum(costs) / count
    return Projection(
        finished_cases=count,
        configs=tuple(sorted({case.config for case in finished})),
        input_tokens_per_task=input_tokens,
        output_tokens_per_task=output_tokens,
        tokens_per_task=input_tokens + output_tokens,
        requests_per_task=sum(usage.requests for usage in spent) / count,
        cost_per_task_usd=cost_per_task,
        min_case_usd=min(costs),
        max_case_usd=max(costs),
        unfinished_cases=len(unfinished),
        unfinished_cost_usd=math.fsum(usage.cost_usd for usage in lost),
        measured_cost_usd=math.fsum(costs + [usage.cost_usd for usage in lost]),
        truncated=sum(usage.truncated for usage in spent + lost),
        full_run_cases=full_run_cases,
        projected_cost_usd=cost_per_task * full_run_cases,
    )
