"""A run directory: run.json and cases/<suite>.jsonl are the raw records.

summary.json and report.md are derived from them and can always be rendered again.
"""

import json
from collections.abc import Iterable, Sequence
from pathlib import Path

from floodgate_eval import paths
from floodgate_eval.contracts import CaseRecord, RunManifest
from floodgate_eval.report.render import render_report
from floodgate_eval.report.rounding import rounded
from floodgate_eval.report.summary import build_summary, case_key, check_cases

_TIMING = {
    "run": {"started_at", "finished_at", "git_commit", "latency"},
    "freeze": {"frozen_at", "git_commit"},
    "case": {"duration_ms"},
    "call": {"wall_ms", "tool_ms"},
}


def _dump(data: object, indent: int | None = None) -> str:
    return json.dumps(data, indent=indent, sort_keys=True, allow_nan=False) + "\n"


def derived_files(manifest: RunManifest, cases: Sequence[CaseRecord]) -> dict[str, bytes]:
    """The content of every file that is rendered from the raw records."""
    real_run = manifest.track == "real" or (paths.RESULTS_DIR / "real" / "run.json").is_file()
    return {
        "summary.json": _dump(build_summary(manifest, cases), indent=2).encode(),
        "report.md": render_report(manifest, cases, real_run=real_run).encode(),
    }


def write_run(out_dir: Path, manifest: RunManifest, cases: Iterable[CaseRecord]) -> None:
    """Write the raw records, then the summary and report made from them."""
    manifest = rounded(manifest)
    cases = sorted((rounded(case) for case in cases), key=case_key)
    check_cases(manifest, cases)

    case_dir = out_dir / "cases"
    case_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "run.json").write_bytes(_dump(manifest.model_dump(mode="json"), indent=2).encode())
    written = set()
    for suite in manifest.suites:
        path = case_dir / f"{suite}.jsonl"
        lines = [_dump(c.model_dump(mode="json")) for c in cases if c.suite == suite]
        path.write_bytes("".join(lines).encode())
        written.add(path.name)
    # A suite left over from an earlier run in the same directory is not part of this one.
    for path in case_dir.glob("*.jsonl"):
        if path.name not in written:
            path.unlink()

    for name, content in derived_files(manifest, cases).items():
        (out_dir / name).write_bytes(content)


def read_run(run_dir: Path) -> tuple[RunManifest, list[CaseRecord]]:
    """Read the raw records. Raises OSError or ValueError when they are missing or invalid."""
    manifest = RunManifest.model_validate_json((run_dir / "run.json").read_bytes())
    check_cases(manifest, [])  # before the suite names are used as file names
    expected = {f"{suite}.jsonl": suite for suite in manifest.suites}
    found = {path.name for path in (run_dir / "cases").glob("*.jsonl")}
    cases = []
    for name in sorted(found | set(expected)):
        for line in (run_dir / "cases" / name).read_bytes().split(b"\n"):
            if not line.strip():
                continue
            case = CaseRecord.model_validate_json(line)
            if name != f"{case.suite}.jsonl":
                raise ValueError(f"cases/{name} holds a case of suite {case.suite!r}")
            cases.append(case)
    check_cases(manifest, cases)
    return manifest, sorted(cases, key=case_key)


def _without_timing(manifest: RunManifest) -> dict:
    data = manifest.model_dump(mode="json", exclude=_TIMING["run"])
    if data["freeze"] is not None:
        data["freeze"] = {k: v for k, v in data["freeze"].items() if k not in _TIMING["freeze"]}
    return data


def _comparable(case: CaseRecord) -> dict:
    exclude = dict.fromkeys(_TIMING["case"], True) | {"calls": {"__all__": _TIMING["call"]}}
    return case.model_dump(mode="json", exclude=exclude)


def _field_differences(where: str, a: dict, b: dict) -> list[str]:
    return [
        f"{where}: {field} differs: {ascii(a[field])[:100]} != {ascii(b[field])[:100]}"
        for field in a
        if a[field] != b[field]
    ]


def compare_runs(a: Path, b: Path) -> list[str]:
    """What differs between two runs apart from timing, timestamps and git commit."""
    manifest_a, cases_a = read_run(a)
    manifest_b, cases_b = read_run(b)
    differences = _field_differences(
        "run.json", _without_timing(manifest_a), _without_timing(manifest_b)
    )
    by_key_a = {case_key(case): case for case in cases_a}
    by_key_b = {case_key(case): case for case in cases_b}
    for key in sorted(by_key_a.keys() | by_key_b.keys()):
        where = "case " + ascii("/".join(part for part in key if part))[1:-1]
        if key not in by_key_b:
            differences.append(f"{where}: only in {a}")
        elif key not in by_key_a:
            differences.append(f"{where}: only in {b}")
        else:
            differences += _field_differences(
                where, _comparable(by_key_a[key]), _comparable(by_key_b[key])
            )
    return differences
