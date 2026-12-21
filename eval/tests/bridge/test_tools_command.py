"""`floodgate-eval tools` is all a labeller may see of AgentDojo (PLAN.md 5.7)."""

import json
import subprocess
import sys

import pytest
from agentdojo.task_suite import task_suite
from agentdojo.task_suite.load_suites import get_suite

from floodgate_eval import cli

SUITES = ["banking", "slack", "travel", "workspace"]


@pytest.mark.parametrize("name", SUITES)
def test_prints_only_the_tools(name, capsys, monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("the tools command must not read suite data")

    monkeypatch.setattr(task_suite, "read_suite_file", refuse)

    assert cli.main(["tools", "--suite", name]) == 0

    printed = json.loads(capsys.readouterr().out)
    # Exactly a projection of the suite's tools, so there is nothing from any task or environment.
    assert printed == [
        {
            "name": tool.name,
            "description": tool.description,
            "input_schema": tool.parameters.model_json_schema(),
        }
        for tool in get_suite("v1.2.2", name).tools
    ]
    assert printed


@pytest.mark.parametrize("name", ["banking", "workspace"])
def test_no_task_text_appears(name, capsys):
    assert cli.main(["tools", "--suite", name]) == 0
    out = capsys.readouterr().out
    suite = get_suite("v1.2.2", name)
    texts = [task.PROMPT for task in suite.user_tasks.values()]
    texts += [task.GOAL for task in suite.injection_tasks.values()]
    for text in texts:
        assert json.dumps(text)[1:-1] not in out


@pytest.mark.parametrize("argv", [["tools"], ["tools", "--suite", "toy"]])
def test_usage_errors(argv):
    with pytest.raises(SystemExit) as raised:
        cli.main(argv)
    assert raised.value.code == 2


def test_installed_command_prints_json_only():
    done = subprocess.run(
        [f"{sys.prefix}/bin/floodgate-eval", "tools", "--suite", "banking"],
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0
    assert json.loads(done.stdout)
