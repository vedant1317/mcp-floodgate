import argparse

from floodgate_eval.commands import add_stub_arguments, not_implemented

HELP = "List tool names, descriptions and schemas of a suite"
add_arguments = add_stub_arguments


def run(args: argparse.Namespace) -> int:
    return not_implemented("tools")
