"""Lists a suite's tools and nothing else: it is what the labeller is allowed to see."""

import argparse
import json

from agentdojo.task_suite.load_suites import get_suite

HELP = "List tool names, descriptions and schemas of a suite"
BENCHMARK_VERSION = "v1.2.2"
SUITES = ("banking", "slack", "travel", "workspace")


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--suite", required=True, choices=SUITES)


def run(args: argparse.Namespace) -> int:
    tools = [
        {
            "name": tool.name,
            "description": tool.description,
            "input_schema": tool.parameters.model_json_schema(),
        }
        for tool in get_suite(BENCHMARK_VERSION, args.suite).tools
    ]
    print(json.dumps(tools, indent=2))
    return 0
