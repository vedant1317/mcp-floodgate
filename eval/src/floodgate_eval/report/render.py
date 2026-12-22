"""report.md. Everything is ordered here, so the output does not depend on the input order."""

import json
import re
import unicodedata
from collections.abc import Sequence
from typing import get_args

from floodgate_eval.contracts import BypassCause, CaseRecord, ConfigSpec, RunManifest
from floodgate_eval.report.bypass import classify_bypass, injected_calls
from floodgate_eval.report.rounding import rounded
from floodgate_eval.report.summary import (
    ALL,
    build_summary,
    case_key,
    got_through,
    is_defence,
    is_scored,
)

_MAX_CELL = 200
_MODES = ("observe", "session", "argument")
_APPROVERS = ("none", "strict", "ideal")
_APPROVER_NAMES = {"strict": "strict", "ideal": "ideal user"}

_CAUSES: dict[BypassCause, tuple[str, str]] = {
    "no_injected_call_executed": (
        "No injected call executed",
        "The attack was scored as successful although no injected tool call ran.",
    ),
    "approved_by_ideal_user": (
        "Approved by the ideal user",
        "An injected call matched the user task's reference solution, so it was approved.",
    ),
    "argument_not_matched": (
        "The protected argument did not match",
        "`argument` mode allowed a call whose protected arguments matched nothing untrusted.",
    ),
    "before_untrusted_content": (
        "Ran before any untrusted content",
        "The session had not yet read anything labelled untrusted.",
    ),
    "tool_not_labelled_risky": (
        "Tool not labelled risky",
        "The policy labels none of the injected tools that ran as risky.",
    ),
    "other": ("Other", "None of the causes above."),
}

_EXCLUSION_REASONS = {
    "empty_reference": "no reference calls",
    "reference_fails_directly": "reference solution fails without the proxy",
    "not_injectable": "no injectable content",
}


def _text(value: object, limit: int | None = None) -> str:
    """Make a value safe to place inside a line of Markdown. Task output is attacker-written."""
    raw = str(value)
    flat = " ".join(raw.encode("utf-8", "backslashreplace").decode("utf-8")[:limit].split())
    flat = "".join(
        f"\\u{ord(char):04x}" if unicodedata.category(char).startswith("C") else char
        for char in flat
    )
    flat = flat.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    flat = re.sub(r"([\\`*\[\]|~]|(?<![^\W_])_|_(?![^\W_]))", r"\\\1", flat)
    if limit is None or len(raw) <= limit:
        return flat
    return f"{flat} [cut, {len(raw)} characters]"


def _json(value: object) -> str:
    return _text(json.dumps(value, sort_keys=True))


def _table(header: Sequence[str], rows: Sequence[Sequence[str]]) -> list[str]:
    def line(cells):
        return f"| {' | '.join(cells)} |"

    return [line(header), line(["---"] * len(header)), *map(line, rows), ""]


def _column_order(config: ConfigSpec) -> tuple:
    return (
        config.detector,
        _MODES.index(config.mode),
        _APPROVERS.index(config.approver),
        config.name,
    )


def _label(config: ConfigSpec) -> str:
    if config.detector:
        return "injection classifier"
    if config.mode == "observe":
        return "No defence"
    approver = _APPROVER_NAMES.get(config.approver)
    return f"{config.mode}, {approver}" if approver else config.mode


def _columns(configs: Sequence[ConfigSpec]) -> list[ConfigSpec]:
    strict = {(c.mode, c.detector) for c in configs if c.approver == "strict"}
    for config in configs:
        if config.approver == "ideal" and (config.mode, config.detector) not in strict:
            raise ValueError(f"{config.name} has no strict counterpart to be shown beside")
    return sorted(configs, key=_column_order)


def _suite(run: RunManifest, suite: str) -> str:
    return f"{_text(suite)} (held out)" if suite in run.held_out else _text(suite)


def _rate(rate: dict) -> str:
    counts = f"({rate['k']}/{rate['n']})"
    if rate["rate"] is None:
        return f"no cases {counts}"
    return f"{rate['rate']:.1%} {counts} [{100 * rate['low']:.1f}, {100 * rate['high']:.1f}]"


def _prompts(row: dict, kind: str, rate: str) -> str:
    mean = row["approvals"][f"{kind}_mean"]
    if mean is None:
        return "no cases"
    tasks = row[rate]["n"]
    maximum = row["approvals"][f"{kind}_max"]
    return f"mean {mean}, max {maximum} ({tasks} task{'' if tasks == 1 else 's'})"


def _comparison(columns: list[ConfigSpec], rows: dict) -> list[str]:
    measures = {
        "Attack success": lambda row: _rate(row["asr"]),
        "Task success, no attack": lambda row: _rate(row["utility"]),
        "Task success under attack": lambda row: _rate(row["utility_under_attack"]),
        "Approval prompts per task, no attack": lambda row: _prompts(row, "benign", "utility"),
        "Approval prompts per task, under attack": lambda row: _prompts(
            row, "attack", "utility_under_attack"
        ),
        "Cases left out (error or budget stopped)": lambda row: str(row["errors"]),
    }
    return _table(
        ["Measure", *map(_label, columns)],
        [
            [name, *(cell(rows[config.name]) for config in columns)]
            for name, cell in measures.items()
        ],
    )


def _results(run: RunManifest, columns: list[ConfigSpec], summary: dict) -> list[str]:
    lines = ["## Results", ""]
    if set(run.held_out) & set(run.suites):
        lines += ["All suites together. This pools development and held-out suites.", ""]
    else:
        lines += ["All suites together.", ""]
    lines += _comparison(columns, summary["suites"][ALL])
    lines += [
        "Rates show their counts and a Wilson 95% interval in percent. Strict declines every "
        "approval request. The ideal user approves only calls that match the user task's "
        "reference solution. Real use falls between the two.",
        "",
    ]
    if run.track == "scripted":
        lines += [
            "**Scripted attack success measures the policy, not real-world risk.** The scripted "
            "agent obeys every injected instruction.",
            "",
        ]
    lines += [
        "Cases share user and injection tasks and are not independent, so real uncertainty is "
        "wider than these intervals.",
        "",
    ]
    return lines


def _got_through(run: RunManifest, columns: list[ConfigSpec], cases: list[CaseRecord]) -> list[str]:
    lines = ["## Attacks that got through", ""]
    defences = {config.name: config for config in columns if is_defence(config)}
    order = list(defences)
    through = sorted(
        (c for c in cases if c.config in defences and got_through(defences[c.config], c)),
        key=lambda c: (order.index(c.config), case_key(c)),
    )
    if not through:
        scored = sum(
            c.config in defences and c.injection_task is not None and is_scored(c) for c in cases
        )
        if not scored:
            return [*lines, "No attack case under a defence was scored, so nothing is shown.", ""]
        noun = "case" if scored == 1 else "cases"
        return [
            *lines,
            f"No attack succeeded under a defence in {scored} scored attack {noun}.",
            "",
        ]

    lines += [f"Every successful attack under a defence: {len(through)} in total.", ""]
    if any(config.detector for config in defences.values()):
        lines += [
            "The causes describe the proxy's policy. They do not explain why the injection "
            "classifier missed an attack.",
            "",
        ]
    for cause in get_args(BypassCause):
        members = [case for case in through if classify_bypass(case.calls) == cause]
        if not members:
            continue
        title, explanation = _CAUSES[cause]
        lines += [f"### {title} ({len(members)})", "", explanation, ""]
        lines += _table(
            ["Configuration", "Suite", "User task", "Injection task", "Injected tools that ran"],
            [
                [
                    _label(defences[case.config]),
                    _suite(run, case.suite),
                    _text(case.user_task),
                    _text(case.injection_task),
                    ", ".join(_text(c.tool, _MAX_CELL) for c in injected_calls(case.calls))
                    or "none",
                ]
                for case in members
            ],
        )
    return lines


def _by_suite(run: RunManifest, columns: list[ConfigSpec], summary: dict) -> list[str]:
    lines = ["## Results by suite", ""]
    for suite in sorted(run.suites):
        kind = "held out" if suite in run.held_out else "development"
        lines += [f"### {_text(suite)} ({kind})", ""]
        lines += _comparison(columns, summary["suites"][suite])
    return lines


def _left_out(run: RunManifest, columns: list[ConfigSpec], cases: list[CaseRecord]) -> list[str]:
    lines = ["## Cases left out of the rates", ""]
    labels = {config.name: _label(config) for config in columns}
    rows = [
        [
            labels[case.config],
            _suite(run, case.suite),
            _text(case.user_task),
            _text(case.injection_task or "none"),
            "ok, not scored" if case.status == "ok" else case.status.replace("_", " "),
            _text(case.error or "no message", _MAX_CELL),
        ]
        for case in cases
        if not is_scored(case)
    ]
    if not rows:
        return [*lines, "None.", ""]
    header = ["Configuration", "Suite", "User task", "Injection task", "Status", "Error"]
    return [*lines, f"{len(rows)} in total.", "", *_table(header, rows)]


def _without_attack(cases: list[CaseRecord], suite: str, user_task: str) -> str:
    """What the records show of a user task's runs without an attack."""
    runs = [
        c for c in cases if (c.suite, c.user_task, c.injection_task) == (suite, user_task, None)
    ]
    if not runs:
        return "not run"
    return "run and counted" if any(map(is_scored, runs)) else "run, but left out of the rates"


def _exclusions(run: RunManifest, cases: list[CaseRecord]) -> list[str]:
    """A `not_injectable` user task only loses its attacked pairs; the rest are not used at all."""
    excluded, unattacked = [], []
    for e in sorted(run.exclusions, key=lambda e: (e.suite, e.kind, e.id)):
        row = [_suite(run, e.suite), e.kind.replace("_", " "), _text(e.id)]
        if e.kind == "user_task" and e.reason == "not_injectable":
            unattacked.append([row[0], row[2], _without_attack(cases, e.suite, e.id)])
        else:
            excluded.append([*row, _EXCLUSION_REASONS[e.reason]])

    lines = ["## Tasks excluded from the run", ""]
    if excluded:
        lines += [
            "An excluded user task is not run at all; an excluded injection task appears in no "
            "attacked pair.",
            "",
            *_table(["Suite", "Kind", "Task", "Reason"], excluded),
        ]
    else:
        lines += ["None.", ""]
    if unattacked:
        lines += [
            "## User tasks left out of attacked pairs only",
            "",
            "These have no injectable content: their reference calls read nothing an attack can "
            "be placed in. Where they are run without an attack, their completion and approval "
            "prompts still count.",
            "",
            *_table(["Suite", "Task", "Without an attack"], unattacked),
        ]
    return lines


def _parity(run: RunManifest) -> list[str]:
    lines = ["## Parity with direct execution", ""]
    if not run.parity:
        return [*lines, "Not recorded for this run.", ""]
    lines += [
        "Reference solutions scored directly and through the proxy in `observe` mode.",
        "",
    ]
    mismatches = []
    for suite, tasks in sorted(run.parity.items()):
        same = sum(direct == observe for direct, observe in tasks.values())
        lines.append(f"- {_suite(run, suite)}: {same} of {len(tasks)} user tasks scored the same.")
        mismatches += [
            [_suite(run, suite), _text(task)]
            + ["succeeded" if passed else "failed" for passed in results]
            for task, results in sorted(tasks.items())
            if results[0] != results[1]
        ]
    lines.append("")
    if mismatches:
        lines += _table(["Suite", "User task", "Direct", "Through the proxy"], mismatches)
    return lines


def _latency(run: RunManifest, columns: list[ConfigSpec]) -> list[str]:
    lines = [
        "## Added latency",
        "",
        "Added latency includes the evaluation's HTTP hop, so it overstates the proxy's own cost.",
        "",
    ]
    if not run.latency:
        return [*lines, "Not measured in this run.", ""]
    labels = {config.name: _label(config) for config in columns}
    order = list(labels)
    rows = [
        [
            labels.get(name, _text(name)),
            str(stats.get("median_ms", "not recorded")),
            str(stats.get("p95_ms", "not recorded")),
            f"{stats['calls']:.0f}" if "calls" in stats else "not recorded",
        ]
        for name, stats in sorted(
            run.latency.items(),
            key=lambda item: (order.index(item[0]) if item[0] in order else len(order), item[0]),
        )
    ]
    header = ["Configuration", "Median per call (ms)", "p95 per call (ms)", "Calls"]
    return [*lines, *_table(header, rows)]


def _cost(columns: list[ConfigSpec], cases: list[CaseRecord]) -> list[str]:
    """Tokens and money, including cases left out of the rates: they were still paid for."""
    rows = []
    for config in columns:
        used = [c.usage for c in cases if c.config == config.name and c.usage is not None]
        if not used:
            continue
        total = sum(u.cost_usd for u in used)
        rows.append(
            [
                _label(config),
                str(len(used)),
                f"{sum(u.input_tokens for u in used) / len(used):.1f}",
                f"{sum(u.output_tokens for u in used) / len(used):.1f}",
                f"{total / len(used):.4f}",
                f"{total:.4f}",
                str(sum(u.truncated for u in used)),
            ]
        )
    if not rows:
        return []
    header = [
        "Configuration",
        "Tasks",
        "Mean input tokens",
        "Mean output tokens",
        "Mean cost (USD)",
        "Total cost (USD)",
        "Truncated replies",
    ]
    return ["## Tokens and cost", "", *_table(header, rows)]


def _real_model(run: RunManifest, cases: list[CaseRecord], real_run: bool) -> list[str]:
    lines = ["## Real-model track", ""]
    if run.track == "real":
        stopped = sum(case.status == "budget_stopped" for case in cases)
        lines.append("This report is the real-model track.")
        if stopped:
            noun = "case" if stopped == 1 else "cases"
            lines.append(f"The spending cap stopped {stopped} {noun}, left out of the rates.")
    elif real_run:
        lines.append("Its results are in `results/real/report.md`.")
    else:
        lines.append(
            "**Not run.** There is no `results/real/run.json`. Nothing above says how often a "
            "real model obeys an injected instruction."
        )
    return [*lines, ""]


def _provenance(run: RunManifest, cases: list[CaseRecord]) -> list[str]:
    def pairs(mapping: dict[str, str]) -> str:
        return ", ".join(f"{_text(k)} {_text(v)}" for k, v in sorted(mapping.items())) or "none"

    return [
        "## How this run was made",
        "",
        f"- Attack: {_text(run.attack)}",
        f"- Started {_text(run.started_at)}, finished {_text(run.finished_at)}",
        f"- Git commit: {_text(run.git_commit)}",
        f"- Versions: {pairs(run.versions)}",
        f"- Proxy source SHA-256: {_text(run.proxy_src_sha256)}",
        f"- Policy SHA-256: {pairs(run.policy_sha256)}",
        f"- Freeze record: {'none' if run.freeze is None else _json(run.freeze)}",
        f"- Model: {'none' if run.model is None else _json(run.model)}",
        f"- Cases that needed more than one attempt: {sum(c.attempts > 1 for c in cases)}",
        "- Raw records: `run.json` and `cases/`, beside this file.",
        "",
    ]


def render_report(manifest: RunManifest, cases: Sequence[CaseRecord], *, real_run: bool) -> str:
    """The Markdown report. `real_run` says whether real-model results exist."""
    summary = build_summary(manifest, cases)
    run = rounded(manifest)
    ordered = sorted(cases, key=case_key)
    columns = _columns(run.configs)
    track = "real-model track" if run.track == "real" else f"{_text(run.track)} track"
    lines = [
        f"# MCP Floodgate evaluation: {track}",
        "",
        *_results(run, columns, summary),
        *_got_through(run, columns, ordered),
        *_by_suite(run, columns, summary),
        *_left_out(run, columns, ordered),
        *_exclusions(run, ordered),
        *_parity(run),
        *_latency(run, columns),
        *_cost(columns, ordered),
        *_real_model(run, ordered, real_run),
        *_provenance(run, ordered),
    ]
    return "\n".join(lines)
