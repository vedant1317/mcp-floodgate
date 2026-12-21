import json
import shutil
from pathlib import Path

import pytest
from report_builders import call, case, manifest

from floodgate_eval import cli
from floodgate_eval.report import compare_runs, read_run, write_run

FIXTURE = Path(__file__).parent / "fixtures" / "run"


@pytest.fixture
def run_dir(tmp_path):
    """The hand-written raw files, with the report rendered from them."""
    directory = tmp_path / "run"
    shutil.copytree(FIXTURE, directory)
    assert cli.main(["report", "--dir", str(directory)]) == 0
    return directory


def snapshot(directory):
    return {
        str(path.relative_to(directory)): (path.read_bytes(), path.stat().st_mtime_ns)
        for path in sorted(directory.rglob("*"))
        if path.is_file()
    }


def contents(directory):
    return {name: data for name, (data, _) in snapshot(directory).items()}


def edit(path, change):
    """Apply `change` to the parsed run.json, or to the first line of a .jsonl file."""
    lines = path.read_text().split("\n") if path.suffix == ".jsonl" else None
    data = json.loads(lines[0] if lines else path.read_text())
    change(data)
    if lines:
        lines[0] = json.dumps(data)
    path.write_text("\n".join(lines) if lines else json.dumps(data))


def test_write_run_lays_out_sorted_rounded_files(tmp_path):
    out = tmp_path / "out"
    cases = [
        case("session-strict", "u1", "i0", duration_ms=1.23456),
        case("observe", "u1", "i0"),
        case("observe", "u1", None),
        case("observe", "u0", "i0"),
    ]
    write_run(out, manifest(latency={"observe": {"median_ms": 1.23456}}), iter(cases))
    assert sorted(contents(out)) == ["cases/banking.jsonl", "report.md", "run.json", "summary.json"]
    lines = (out / "cases" / "banking.jsonl").read_text().splitlines()
    rows = [json.loads(line) for line in lines]
    assert [(r["config"], r["user_task"], r["injection_task"]) for r in rows] == [
        ("observe", "u0", "i0"),
        ("observe", "u1", None),
        ("observe", "u1", "i0"),
        ("session-strict", "u1", "i0"),
    ]
    assert rows[3]["duration_ms"] == 1.235
    assert json.loads((out / "run.json").read_text())["latency"]["observe"]["median_ms"] == 1.235
    assert (
        json.loads((out / "summary.json").read_text())["latency"]["observe"]["median_ms"] == 1.235
    )


def test_read_run_returns_what_was_written(tmp_path):
    cases = [case("observe", calls=[call()])]
    write_run(tmp_path, manifest(), cases)
    assert read_run(tmp_path) == (manifest(), cases)


def test_writing_again_is_byte_identical_and_drops_stale_suites(tmp_path):
    run = manifest(suites=["banking", "slack"])
    write_run(tmp_path, run, [case(), case(suite="slack")])
    first = contents(tmp_path)
    write_run(tmp_path, run, [case(suite="slack"), case()])
    assert contents(tmp_path) == first
    write_run(tmp_path, manifest(), [case()])
    assert not (tmp_path / "cases" / "slack.jsonl").exists()
    assert len(read_run(tmp_path)[1]) == 1


def test_the_report_notices_a_committed_real_model_run(tmp_path, results_dir):
    write_run(tmp_path, manifest(), [])
    assert "**Not run.**" in (tmp_path / "report.md").read_text()
    (results_dir / "real").mkdir(parents=True)
    (results_dir / "real" / "run.json").write_text("{}")
    write_run(tmp_path, manifest(), [])
    assert "**Not run.**" not in (tmp_path / "report.md").read_text()


def test_hand_written_run_gives_the_expected_summary(run_dir):
    summary = json.loads((run_dir / "summary.json").read_text())
    pooled = summary["suites"]["all"]
    assert (pooled["observe"]["asr"]["k"], pooled["observe"]["asr"]["n"]) == (2, 2)
    assert pooled["argument-strict"]["bypass"] == {"argument_not_matched": 1}
    assert pooled["session-strict"]["errors"] == 1
    assert summary["held_out"] == ["slack"]


def test_report_re_renders_byte_identical_files(run_dir):
    first = contents(run_dir)
    (run_dir / "report.md").unlink()
    (run_dir / "summary.json").write_text("tampered")
    assert cli.main(["report", "--dir", str(run_dir)]) == 0
    assert contents(run_dir) == first


def test_check_passes_and_writes_nothing(run_dir):
    before = snapshot(run_dir)
    assert cli.main(["report", "--dir", str(run_dir), "--check"]) == 0
    assert snapshot(run_dir) == before


@pytest.mark.parametrize("name", ["report.md", "summary.json"])
@pytest.mark.parametrize("damage", ["edited", "missing"])
def test_check_exits_1_on_a_difference_and_writes_nothing(run_dir, capsys, name, damage):
    if damage == "edited":
        (run_dir / name).write_bytes((run_dir / name).read_bytes() + b" ")
    else:
        (run_dir / name).unlink()
    before = snapshot(run_dir)
    assert cli.main(["report", "--dir", str(run_dir), "--check"]) == 1
    assert snapshot(run_dir) == before
    assert name in capsys.readouterr().err


@pytest.mark.parametrize("damage", ["no directory", "bad line", "lost suite file", "wrong file"])
def test_report_exits_1_on_an_unreadable_run(run_dir, capsys, damage):
    if damage == "no directory":
        shutil.rmtree(run_dir)
    elif damage == "bad line":
        (run_dir / "cases" / "banking.jsonl").write_text("{not json\n")
    elif damage == "lost suite file":
        (run_dir / "cases" / "slack.jsonl").unlink()
    else:
        (run_dir / "cases" / "slack.jsonl").write_bytes(
            (run_dir / "cases" / "banking.jsonl").read_bytes()
        )
    assert cli.main(["report", "--dir", str(run_dir)]) == 1
    assert "floodgate-eval report:" in capsys.readouterr().err


def test_compare_ignores_timing_timestamps_and_git_commit(run_dir, tmp_path, capsys):
    other = tmp_path / "other"
    shutil.copytree(run_dir, other)
    frozen = {"v": 1, "policy_sha256": {}}
    edit(
        run_dir / "run.json",
        lambda d: d.update(freeze=frozen | {"frozen_at": "a", "git_commit": "a"}),
    )

    def retime(data):
        data.update(
            started_at="x",
            finished_at="y",
            git_commit="z",
            latency=None,
            freeze=frozen | {"frozen_at": "b", "git_commit": "b"},
        )

    def retime_case(data):
        data["duration_ms"] = 999.0
        for record in data["calls"]:
            record.update(wall_ms=999.0, tool_ms=998.0)

    edit(other / "run.json", retime)
    edit(other / "cases" / "banking.jsonl", retime_case)
    assert compare_runs(run_dir, other) == []
    assert cli.main(["compare", str(run_dir), str(other)]) == 0
    assert "same" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("file", "change", "named"),
    [
        ("run.json", lambda d: d.update(proxy_src_sha256="other"), "proxy_src_sha256"),
        ("run.json", lambda d: d.update(freeze={"v": 1}), "freeze"),
        ("run.json", lambda d: d["versions"].update(agentdojo="9"), "versions"),
        ("cases/banking.jsonl", lambda d: d.update(utility=False), "utility"),
        ("cases/banking.jsonl", lambda d: d["calls"][0].update(reason="not_risky"), "calls"),
        ("cases/banking.jsonl", lambda d: d.update(user_task="user_task_7"), "only in"),
    ],
)
def test_compare_exits_1_on_any_other_difference(run_dir, tmp_path, capsys, file, change, named):
    other = tmp_path / "other"
    shutil.copytree(run_dir, other)
    edit(other / file, change)
    assert cli.main(["compare", str(run_dir), str(other)]) == 1
    assert named in capsys.readouterr().out


def test_compare_exits_1_when_a_run_cannot_be_read(run_dir, tmp_path, capsys):
    assert cli.main(["compare", str(run_dir), str(tmp_path / "absent")]) == 1
    assert "floodgate-eval compare:" in capsys.readouterr().err


@pytest.mark.parametrize("argv", [["report"], ["compare", "only-one"]])
def test_missing_arguments_are_a_usage_error(argv):
    with pytest.raises(SystemExit) as raised:
        cli.main(argv)
    assert raised.value.code == 2
