import argparse
import sys

from floodgate_eval.scripted.freeze import FreezeError, write_freeze

HELP = "Freeze the policies and proxy source"


def add_arguments(parser: argparse.ArgumentParser) -> None:
    """`freeze` takes no arguments."""


def run(args: argparse.Namespace) -> int:
    try:
        file = write_freeze()
    except FreezeError as error:
        print(f"floodgate-eval freeze: {error}", file=sys.stderr)
        return 1
    print(f"wrote {file}; commit it on its own")
    return 0
