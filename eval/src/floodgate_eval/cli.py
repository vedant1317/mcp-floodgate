"""The `floodgate-eval` command line. Each command lives in its own module under `commands/`."""

import argparse
from collections.abc import Sequence

from floodgate_eval.commands import compare, freeze, real, report, scripted, tools

COMMANDS = (tools, scripted, freeze, real, report, compare)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="floodgate-eval", description="Evaluate the MCP Floodgate proxy on AgentDojo."
    )
    subparsers = parser.add_subparsers(metavar="command", required=True)
    for module in COMMANDS:
        name = module.__name__.rsplit(".", 1)[-1]
        command = subparsers.add_parser(name, help=module.HELP, description=module.HELP)
        module.add_arguments(command)
        command.set_defaults(run=module.run)

    args, unknown = parser.parse_known_args(argv)
    # A stub accepts any arguments, so that it can say it is not implemented.
    if unknown and not getattr(args, "stub", False):
        parser.error(f"unrecognized arguments: {' '.join(unknown)}")
    return args.run(args)
