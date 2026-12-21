import subprocess
import sys

import pytest

from floodgate_eval import cli, paths

COMMANDS = ["tools", "scripted", "freeze", "real", "report", "compare"]


def test_help_lists_every_command(capsys):
    with pytest.raises(SystemExit) as raised:
        cli.main(["--help"])
    assert raised.value.code == 0
    out = capsys.readouterr().out
    listed = [line.split()[0] for line in out.splitlines() if line.startswith("    ")]
    assert [word for word in listed if word in COMMANDS] == COMMANDS


@pytest.mark.parametrize("command", COMMANDS)
@pytest.mark.parametrize("extra", [[], ["--suite", "banking"]])
def test_stub_exits_2_with_not_implemented(command, extra, capsys):
    assert cli.main([command, *extra]) == 2
    captured = capsys.readouterr()
    assert f"{command}: not implemented" in captured.err
    assert captured.out == ""


@pytest.mark.parametrize("argv", [[], ["unknown"]])
def test_missing_or_unknown_command_is_a_usage_error(argv):
    with pytest.raises(SystemExit) as raised:
        cli.main(argv)
    assert raised.value.code == 2


def test_each_command_has_its_own_module():
    assert [module.__name__ for module in cli.COMMANDS] == [
        f"floodgate_eval.commands.{name}" for name in COMMANDS
    ]


def test_installed_script_runs():
    done = subprocess.run(
        [f"{sys.prefix}/bin/floodgate-eval", "compare"], capture_output=True, text=True
    )
    assert done.returncode == 2
    assert "not implemented" in done.stderr


def test_paths_point_into_the_repository():
    assert (paths.REPO_ROOT / "docs" / "design.md").is_file()
    assert paths.PROXY_CLI == paths.REPO_ROOT / "proxy" / "dist" / "cli.js"
    assert (paths.PROXY_SRC / "cli.ts").is_file()
    assert paths.POLICIES_DIR == paths.REPO_ROOT / "eval" / "policies"
    assert paths.RESULTS_DIR == paths.REPO_ROOT / "results"
