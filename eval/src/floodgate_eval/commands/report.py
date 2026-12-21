import argparse

from floodgate_eval.commands import add_stub_arguments, not_implemented

HELP = "Render or check the report of a run"
add_arguments = add_stub_arguments


def run(args: argparse.Namespace) -> int:
    return not_implemented("report")
