import argparse

from floodgate_eval.commands import add_stub_arguments, not_implemented

HELP = "Run the real-model track"
add_arguments = add_stub_arguments


def run(args: argparse.Namespace) -> int:
    return not_implemented("real")
