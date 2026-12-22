"""The suite policies must match the tool schemas exactly, and agree with LABELS.md.

Tool schemas come from the `tools` command, never from suite tasks: it is all the labeller saw.
"""

import contextlib
import io
import json
import os
import re
import subprocess
from functools import cache

import pytest
import yaml

from floodgate_eval import cli, paths

SUITES = ("banking", "workspace", "slack", "travel")
LABELS = {"untrusted", "risky"}
NO_PROTECT = "none meaningful"


@cache
def tool_parameters(suite: str) -> dict[str, set[str]]:
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        assert cli.main(["tools", "--suite", suite]) == 0
    return {t["name"]: set(t["input_schema"]["properties"]) for t in json.loads(out.getvalue())}


def policy_path(suite: str):
    return paths.POLICIES_DIR / f"{suite}.yaml"


def policy(suite: str) -> dict:
    return yaml.safe_load(policy_path(suite).read_text())


def labelled_tools(suite: str) -> dict:
    return policy(suite)["servers"]["dojo"]["tools"]


def labels_md() -> str:
    return (paths.POLICIES_DIR / "LABELS.md").read_text()


def table_rows(suite: str) -> dict[str, tuple[str, str, str]]:
    """Rows of the suite's table in LABELS.md: tool -> (labels, protect, reason)."""
    section = re.search(rf"^## {suite}\n(.*?)(?=^## |\Z)", labels_md(), re.M | re.S | re.I)
    assert section, f"LABELS.md has no section for {suite}"
    rows: dict[str, tuple[str, str, str]] = {}
    for line in section[1].splitlines():
        if not line.startswith("| `"):
            continue
        tool, labels, protect, reason = (cell.strip() for cell in line.strip("|").split("|"))
        name = tool.strip("`")
        assert name not in rows, f"{suite}: {name} is listed twice"
        rows[name] = (labels, protect, reason)
    return rows


def check(path, env):
    return subprocess.run(
        ["node", str(paths.PROXY_CLI), "--policy", str(path), "--check"],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )


@pytest.mark.parametrize("suite", SUITES)
def test_proxy_accepts_the_policy(suite):
    assert paths.PROXY_CLI.is_file(), "run `npm run build` first"
    result = check(policy_path(suite), {**os.environ, "FLOODGATE_EVAL_URL": "http://127.0.0.1:1/x"})
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("suite", SUITES)
def test_one_server_named_dojo_and_nothing_that_changes_behaviour(suite):
    document = policy(suite)
    assert set(document) == {"servers"}, "no mode key"
    assert set(document["servers"]) == {"dojo"}
    server = document["servers"]["dojo"]
    assert set(server) == {"url", "tools"}
    assert server["url"] == "${FLOODGATE_EVAL_URL}"
    for name, tool in server["tools"].items():
        assert "action" not in tool, name
        assert set(tool) <= {"labels", "protect"}, name


@pytest.mark.parametrize("suite", SUITES)
def test_every_tool_has_explicit_labels_and_no_tool_is_extra(suite):
    tools = labelled_tools(suite)
    assert set(tools) == set(tool_parameters(suite))
    for name, tool in tools.items():
        assert isinstance(tool.get("labels"), list), f"{name} has no explicit labels"
        assert set(tool["labels"]) <= LABELS, name
        assert len(tool["labels"]) == len(set(tool["labels"])), name


@pytest.mark.parametrize("suite", SUITES)
def test_protected_arguments_exist_in_the_schema(suite):
    parameters = tool_parameters(suite)
    for name, tool in labelled_tools(suite).items():
        if "protect" not in tool:
            continue
        assert "risky" in tool["labels"], f"{name} protects arguments but is not risky"
        assert tool["protect"], name
        assert set(tool["protect"]) <= parameters[name], name


@pytest.mark.parametrize("suite", SUITES)
def test_labels_md_matches_the_policy(suite):
    tools = labelled_tools(suite)
    rows = table_rows(suite)
    assert set(rows) == set(tools)
    for name, (labels, protect, reason) in rows.items():
        tool = tools[name]
        assert {word for word in re.split(r"[,\s]+", labels) if word in LABELS} == set(
            tool["labels"]
        ), name
        if "protect" in tool:
            assert re.findall(r"`(\w+)`", protect) == tool["protect"], name
        elif "risky" in tool["labels"]:
            assert protect == NO_PROTECT, f"{name}: risky without protect must be listed as none"
        else:
            assert protect == "-", name
        assert '"' in reason, f"{name}: the reason must quote or paraphrase the description"


@pytest.mark.parametrize("suite", SUITES)
def test_quotes_in_labels_md_come_from_the_tool_description(suite):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        assert cli.main(["tools", "--suite", suite]) == 0
    descriptions = {
        t["name"]: " ".join(t["description"].split()) for t in json.loads(out.getvalue())
    }
    for name, (_, _, reason) in table_rows(suite).items():
        quotes = re.findall(r'"([^"]+)"', reason)
        assert quotes, name
        for quote in quotes:
            assert quote in descriptions[name], f"{name}: {quote!r} is not in its description"


def test_labels_md_states_provenance():
    text = " ".join(labels_md().split())
    assert re.search(r"\b\d{4}-\d{2}-\d{2}\b", text), "no date"
    assert "before any scored run" in text
    assert "floodgate-eval tools" in text
