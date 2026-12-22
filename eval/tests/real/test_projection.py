"""Cost projection from measured per-case usage."""

from dataclasses import asdict

import pytest

from floodgate_eval.contracts import CaseRecord, Usage
from floodgate_eval.real.projection import ProjectionError, project_cost


def usage(input_tokens=1000, output_tokens=100, requests=2, truncated=0, cost_usd=0.5):
    return Usage(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        requests=requests,
        truncated=truncated,
        cost_usd=cost_usd,
    )


def case(status="ok", spent=None, n=0, config="observe"):
    return CaseRecord(
        v=1,
        track="real",
        suite="banking",
        config=config,
        user_task=f"user_task_{n}",
        injection_task="injection_task_0",
        attack="important_instructions",
        status=status,
        error=None if status == "ok" else "boom",
        utility=True if status == "ok" else None,
        security=False if status == "ok" else None,
        attempts=1,
        approvals_requested=0,
        approvals_granted=0,
        calls=[],
        bypass_cause=None,
        duration_ms=1.0,
        usage=spent,
    )


def test_tokens_per_task_and_full_run_cost_come_from_finished_cases():
    cases = [
        case(spent=usage(1000, 100, 2, cost_usd=0.25), n=0),
        case(spent=usage(3000, 300, 4, cost_usd=0.75), n=1),
    ]

    result = project_cost(cases, full_run_cases=100)

    assert result.finished_cases == 2
    assert result.input_tokens_per_task == 2000
    assert result.output_tokens_per_task == 200
    assert result.tokens_per_task == 2200
    assert result.requests_per_task == 3
    assert result.cost_per_task_usd == pytest.approx(0.5)
    assert result.min_case_usd == 0.25
    assert result.max_case_usd == 0.75
    assert result.measured_cost_usd == pytest.approx(1.0)
    assert result.full_run_cases == 100
    assert result.projected_cost_usd == pytest.approx(50.0)
    assert result.unfinished_cases == 0


def test_unfinished_cases_are_left_out_of_the_mean_but_their_spending_is_shown():
    cases = [
        case(spent=usage(cost_usd=0.5, truncated=1), n=0),
        case("error", usage(9999, cost_usd=3.0, truncated=2), n=1),
        case("budget_stopped", usage(9999, cost_usd=2.0), n=2),
        case("error", None, n=3),
    ]

    result = project_cost(cases, full_run_cases=10)

    assert result.finished_cases == 1
    assert result.unfinished_cases == 3
    assert result.unfinished_cost_usd == pytest.approx(5.0)
    assert result.measured_cost_usd == pytest.approx(5.5)
    assert result.input_tokens_per_task == 1000
    assert result.projected_cost_usd == pytest.approx(5.0)
    assert result.truncated == 3


@pytest.mark.parametrize(
    "cases",
    [
        [],
        [case("error", usage())],
        [case("budget_stopped", usage())],
        [case("ok", None)],
        [case("ok", usage(0, 0, requests=0, cost_usd=0.0))],
    ],
    ids=["none", "errored", "budget", "no-usage", "no-request"],
)
def test_nothing_is_projected_from_zero_finished_cases(cases):
    with pytest.raises(ProjectionError, match="no finished case"):
        project_cost(cases, full_run_cases=100)


@pytest.mark.parametrize("full_run_cases", [0, -5, 2.5, True])
def test_the_full_run_size_must_be_a_positive_whole_number(full_run_cases):
    with pytest.raises(ValueError, match="full_run_cases"):
        project_cost([case(spent=usage())], full_run_cases=full_run_cases)


def test_the_result_does_not_depend_on_case_order_and_can_be_stored():
    cases = [case(spent=usage(cost_usd=c), n=i) for i, c in enumerate([0.1, 0.2, 0.3, 0.7])]

    forward = project_cost(iter(cases), full_run_cases=7)

    assert forward == project_cost(cases[::-1], full_run_cases=7)
    assert asdict(forward)["finished_cases"] == 4
    assert asdict(forward)["configs"] == ("observe",)


def test_the_configurations_behind_the_figure_are_named():
    cases = [case(spent=usage(), config="pi_detector"), case(spent=usage(), n=1)]

    assert project_cost(cases, full_run_cases=2).configs == ("observe", "pi_detector")
