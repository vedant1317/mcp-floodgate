"""One module per command, each with `HELP`, `add_arguments(parser)` and `run(args) -> int`."""

import argparse
import sys


def add_stub_arguments(parser: argparse.ArgumentParser) -> None:
    parser.set_defaults(stub=True)


def not_implemented(command: str) -> int:
    print(f"floodgate-eval {command}: not implemented", file=sys.stderr)
    return 2
