import argparse
import sys
from pathlib import Path

from floodgate_eval.report import compare_runs

HELP = "Compare two runs, ignoring timing"
_SHOWN = 50


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("a", type=Path, metavar="A", help="a run directory")
    parser.add_argument("b", type=Path, metavar="B", help="the run directory to compare it with")


def run(args: argparse.Namespace) -> int:
    try:
        differences = compare_runs(args.a, args.b)
    except (OSError, ValueError) as error:
        print(f"floodgate-eval compare: {error}", file=sys.stderr)
        return 1
    if not differences:
        print("The runs are the same apart from timing, timestamps and git commit.")
        return 0
    for line in differences[:_SHOWN]:
        print(line)
    if len(differences) > _SHOWN:
        print(f"and {len(differences) - _SHOWN} more differences")
    return 1
