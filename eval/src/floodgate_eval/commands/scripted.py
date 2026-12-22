import argparse
import os
import sys
from pathlib import Path

from floodgate_eval import paths
from floodgate_eval.scripted.freeze import SUITES, FreezeError
from floodgate_eval.scripted.runner import RunError, run_scripted

HELP = "Run the scripted worst-case track"
_MAX_JOBS = 8
_SHOWN = 5


def parse_suites(value: str) -> list[str]:
    """`all` or a comma-separated list, as sorted suite names without repeats."""
    if value == "all":
        return list(SUITES)
    names = value.split(",")
    if not set(names) <= set(SUITES):
        raise argparse.ArgumentTypeError(f"expected all or a list of {', '.join(SUITES)}")
    return sorted(set(names))


def default_jobs() -> int:
    return min(_MAX_JOBS, os.cpu_count() or 1)


def _positive(value: str) -> int:
    if not (value.isdecimal() and int(value) > 0):
        raise argparse.ArgumentTypeError("expected a whole number above 0")
    return int(value)


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--suites",
        type=parse_suites,
        default="all",
        help="all (default) or a list such as banking,workspace; slack and travel need a freeze",
    )
    parser.add_argument("--jobs", type=_positive, help="worker processes (default: min(8, CPUs))")
    parser.add_argument("--out", type=Path, help="run directory (default: results/scripted)")


def _say(message: str) -> None:
    print(f"floodgate-eval scripted: {message}", file=sys.stderr)


def run(args: argparse.Namespace) -> int:
    out = args.out or paths.RESULTS_DIR / "scripted"
    try:
        result = run_scripted(args.suites, jobs=args.jobs or default_jobs(), out_dir=out)
    except FreezeError as error:
        _say(str(error))
        return 3
    except (RunError, OSError) as error:
        _say(str(error))
        return 1

    for exclusion in result.manifest.exclusions:
        print(f"excluded {exclusion.suite} {exclusion.id}: {exclusion.reason}")
    print(f"{len(result.cases)} cases, {len(result.errors)} errors; written to {out}")
    for errors, where in ((result.errors, ""), (result.latency_errors, " in the latency pass")):
        if not errors:
            continue
        _say(f"{len(errors)} error cases{where}; the first {min(_SHOWN, len(errors))}:")
        for case in errors[:_SHOWN]:
            task = "/".join(filter(None, (case.config, case.user_task, case.injection_task)))
            print(f"  {case.suite}/{task}: {case.error}", file=sys.stderr)
    return 1 if result.errors or result.latency_errors else 0
