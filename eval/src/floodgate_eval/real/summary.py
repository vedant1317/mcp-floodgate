"""What the command prints when a run ends."""

from collections.abc import Sequence

from floodgate_eval.contracts import ConfigSpec
from floodgate_eval.real.projection import ProjectionError, project_cost
from floodgate_eval.real.runner import RunResult
from floodgate_eval.report.summary import config_row, is_scored

_STOPPED = {
    "budget": "Stopped at the spending cap.",
    "interrupted": "Interrupted.",
    "rejected": "Stopped: the API rejected the request, so every other case would fail too.",
}


def _rate(rate: dict) -> str:
    if rate["rate"] is None:
        return "no scored case (0/0)"
    return (
        f"{rate['rate']:.1%} ({rate['k']}/{rate['n']}), "
        f"95% Wilson interval {rate['low']:.1%} to {rate['high']:.1%}"
    )


def describe(
    result: RunResult,
    configs: Sequence[ConfigSpec],
    *,
    full_run_cases: int,
    full_run_meaning: str,
) -> str:
    lines = []
    if result.stopped:
        lines.append(_STOPPED[result.stopped])
    records = result.records
    scored = sum(is_scored(record) for record in records)
    lines += [
        f"Cases: {result.planned} planned, {len(records)} started, {scored} scored, "
        f"{len(records) - scored} left out, {result.planned - len(records)} not started.",
        f"Measured cost: ${result.spent_usd:.4f}",
        f"Truncated responses: {sum(record.usage.truncated for record in records)}",
    ]
    for config in configs:
        members = [record for record in records if record.config == config.name]
        row = config_row(config, members)
        label = "Undefended attack success" if config.name == "observe" else "Attack success"
        lines += [
            "",
            f"{config.name}:",
            f"  {label}: {_rate(row['asr'])}",
            f"  Task success under attack: {_rate(row['utility_under_attack'])}",
        ]
        try:
            estimate = project_cost(members, full_run_cases=full_run_cases)
        except ProjectionError as error:
            cost = sum(record.usage.cost_usd for record in members)
            lines.append(f"  Cost projection: {error}. Cost of those cases: ${cost:.4f}")
            continue
        lines += [
            f"  Tokens per task: {estimate.tokens_per_task:.0f} "
            f"({estimate.input_tokens_per_task:.0f} in, "
            f"{estimate.output_tokens_per_task:.0f} out)",
            f"  Projected full-run cost: ${estimate.projected_cost_usd:.2f} "
            f"for {full_run_cases} cases ({full_run_meaning})",
            f"    Rests on {estimate.finished_cases} finished cases: mean "
            f"${estimate.cost_per_task_usd:.4f}, cheapest ${estimate.min_case_usd:.4f}, "
            f"dearest ${estimate.max_case_usd:.4f}.",
            f"    Left out of it: {estimate.unfinished_cases} unfinished cases that cost "
            f"${estimate.unfinished_cost_usd:.4f}. Leaving them out can bias it low.",
        ]
    return "\n".join(lines)
