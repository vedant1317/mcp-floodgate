"""The `scripted` command: its arguments, its exit codes and the held-out guard.

The guard is tested in a temporary repository root. Nothing here loads Slack or Travel.
"""

import json
from pathlib import Path

import pytest
import yaml

from floodgate_eval import cli, paths
from floodgate_eval.commands import scripted
from floodgate_eval.scripted import runner
from floodgate_eval.scripted.freeze import SUITES, policy_sha256, proxy_src_sha256

REPO = Path(__file__).resolve().parents[3]


class Loaded(Exception):
    pass


@pytest.fixture
def loaded(monkeypatch) -> list[str]:
    """Replaces suite loading and planning, the only ways to a suite's tasks."""
    names: list[str] = []

    def get_suite(version, name):
        names.append(name)
        raise Loaded(name)

    def plan_suite(suite):
        raise AssertionError("planned before the guard")

    monkeypatch.setattr(runner, "get_suite", get_suite)
    monkeypatch.setattr(runner, "plan_suite", plan_suite)
    return names


@pytest.fixture
def frozen(tmp_path, monkeypatch) -> Path:
    root = tmp_path / "repo"
    policies, source = root / "eval" / "policies", root / "proxy" / "src"
    policies.mkdir(parents=True)
    source.mkdir(parents=True)
    (source / "cli.ts").write_text("export {};\n")
    (root / "proxy" / "package.json").write_text('{"version": "0.0.0", "dependencies": {}}')
    for suite in SUITES:
        (policies / f"{suite}.yaml").write_text(f"# {suite}\n")
    for name, value in (("REPO_ROOT", root), ("POLICIES_DIR", policies), ("PROXY_SRC", source)):
        monkeypatch.setattr(paths, name, value)
    record = {
        "v": 1,
        "frozen_at": "2000-01-01T00:00:00+00:00",
        "git_commit": "0" * 40,
        "policy_sha256": {suite: policy_sha256(suite) for suite in SUITES},
        "proxy_src_sha256": proxy_src_sha256(),
    }
    (policies / "FREEZE.json").write_text(json.dumps(record))
    return root


def missing_file(root):
    (root / "eval/policies/FREEZE.json").unlink()


def changed_policy(root):
    (root / "eval/policies/banking.yaml").write_text("changed\n")


def changed_proxy(root):
    (root / "proxy/src/cli.ts").write_text("changed\n")


@pytest.mark.parametrize("spoil", [missing_file, changed_policy, changed_proxy])
@pytest.mark.parametrize(
    "suites",
    [[], ["--suites", "all"], ["--suites", "slack"], ["--suites", "banking,travel"]],
    ids=["default", "all", "slack", "banking,travel"],
)
def test_held_out_suites_are_refused_without_a_matching_freeze(
    frozen, loaded, tmp_path, capsys, spoil, suites
):
    spoil(frozen)
    out = tmp_path / "out"

    assert cli.main(["scripted", *suites, "--out", str(out)]) == 3

    assert loaded == []
    assert not out.exists()
    assert "floodgate-eval scripted:" in capsys.readouterr().err


def test_a_matching_freeze_lets_the_held_out_suites_through(frozen, loaded, tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "PROXY_CLI", frozen / "proxy/src/cli.ts")

    with pytest.raises(Loaded):
        cli.main(["scripted", "--suites", "travel,slack", "--out", str(tmp_path / "out")])

    assert loaded == ["slack"]


def test_an_unbuilt_proxy_stops_the_run_before_any_suite_is_loaded(
    loaded, tmp_path, monkeypatch, capsys
):
    monkeypatch.setattr(paths, "PROXY_CLI", tmp_path / "missing.js")

    assert cli.main(["scripted", "--suites", "banking", "--out", str(tmp_path / "out")]) == 1

    assert loaded == []
    assert "npm run build" in capsys.readouterr().err


def test_an_unwritable_output_stops_the_run_before_any_suite_is_loaded(loaded, tmp_path, capsys):
    (tmp_path / "file").write_text("")

    assert cli.main(["scripted", "--suites", "banking", "--out", str(tmp_path / "file")]) == 1

    assert loaded == []
    assert "file" in capsys.readouterr().err


@pytest.mark.parametrize(
    "argv",
    [
        ["--suites", "bank"],
        ["--suites", ""],
        ["--suites", "banking,"],
        ["--jobs", "0"],
        ["--jobs", "two"],
        ["--nope"],
    ],
)
def test_bad_arguments_are_usage_errors(loaded, argv):
    with pytest.raises(SystemExit) as raised:
        cli.main(["scripted", *argv])

    assert raised.value.code == 2
    assert loaded == []


@pytest.mark.parametrize(
    ("given", "meant"),
    [
        ("all", ["banking", "slack", "travel", "workspace"]),
        ("workspace,banking,workspace", ["banking", "workspace"]),
    ],
)
def test_suite_names_are_expanded_sorted_and_counted_once(given, meant):
    assert scripted.parse_suites(given) == meant


@pytest.mark.parametrize(("cpus", "jobs"), [(64, 8), (3, 3), (None, 1)])
def test_the_default_number_of_workers(monkeypatch, cpus, jobs):
    monkeypatch.setattr("os.cpu_count", lambda: cpus)

    assert scripted.default_jobs() == jobs


def test_the_workflow_runs_banking_without_secrets_and_keeps_the_report():
    text = (REPO / ".github/workflows/scripted.yml").read_text()
    workflow = yaml.safe_load(text)

    assert "secrets." not in text
    assert workflow["permissions"] == {"contents": "read"}
    steps = [step for job in workflow["jobs"].values() for step in job["steps"]]
    for step in steps:
        if "uses" in step:
            assert "@v" in step["uses"], step["uses"]
    commands = "\n".join(step.get("run", "") for step in steps)
    assert 'npm run eval:scripted -- --suites banking --out "$RUNNER_TEMP/scripted"' in commands
    assert not any(suite in commands for suite in ("slack", "travel", "all", "freeze"))
    (upload,) = [s for s in steps if s.get("uses", "").startswith("actions/upload-artifact@")]
    assert upload["with"]["path"] == "${{ runner.temp }}/scripted"
    assert upload["if"] == "${{ !cancelled() }}"
