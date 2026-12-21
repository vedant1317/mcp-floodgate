import argparse
import sys
from pathlib import Path

from floodgate_eval.report import read_run
from floodgate_eval.report.files import derived_files

HELP = "Render or check the report of a run"


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--dir", required=True, type=Path, help="the run directory")
    parser.add_argument(
        "--check",
        action="store_true",
        help="write nothing; exit 1 if summary.json or report.md differ from the raw records",
    )


def run(args: argparse.Namespace) -> int:
    try:
        files = derived_files(*read_run(args.dir))
        if not args.check:
            for name, content in files.items():
                (args.dir / name).write_bytes(content)
            return 0
        different = [
            name
            for name, content in files.items()
            if not (args.dir / name).is_file() or (args.dir / name).read_bytes() != content
        ]
    except (OSError, ValueError) as error:
        print(f"floodgate-eval report: {error}", file=sys.stderr)
        return 1
    for name in different:
        print(f"floodgate-eval report: {args.dir / name} differs or is missing", file=sys.stderr)
    return 1 if different else 0
