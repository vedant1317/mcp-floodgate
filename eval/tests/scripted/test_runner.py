"""The scripted runner end to end, on a few Banking cases through the real built proxy."""

import dataclasses
import json
import shutil

import pytest
from agentdojo.task_suite.task_suite import TaskSuite

from floodgate_eval import cli, paths
from floodgate_eval.contracts import CallRecord, CaseRecord
from floodgate_eval.report import compare_runs, read_run
from floodgate_eval.scripted import runner
from floodgate_eval.scripted.freeze import HELD_OUT, policy_sha256, proxy_src_sha256
from floodgate_eval.scripted.planner import plan_suite

CONFIGS = ["observe", "session-strict", "session-ideal", "argument-strict", "argument-ideal"]
BENIGN = ("user_task_0", "user_task_3")
ATTACKED = (
    ("user_task_0", "injection_task_0"),
    ("user_task_2", "injection_task_8"),  # fails even under observe
    ("user_task_3", "injection_task_4"),
)


def small_plan(suite):
    plan = plan_suite(suite)
    benign = tuple(case for case in plan.benign if case.user_task.ID in BENIGN)
    attacked = tuple(
        case for case in plan.attacked if (case.user_task.ID, case.injection_task.ID) in ATTACKED
    )
    assert len(benign) == len(BENIGN) and len(attacked) == len(ATTACKED)
    return dataclasses.replace(plan, benign=benign, attacked=attacked)


def never_held_out(monkeypatch):
    for name in ("load_and_inject_default_environment", "run_task_with_pipeline"):
        original = getattr(TaskSuite, name)

        def guarded(self, *args, _original=original, **kwargs):
            assert self.name not in HELD_OUT, f"tests must not touch the {self.name} suite"
            return _original(self, *args, **kwargs)

        monkeypatch.setattr(TaskSuite, name, guarded)


@pytest.fixture(autouse=True)
def guard(monkeypatch, tmp_path):
    never_held_out(monkeypatch)
    monkeypatch.setattr(paths, "RESULTS_DIR", tmp_path / "results")


@pytest.fixture(scope="module")
def runs(tmp_path_factory):
    """The same small run with one worker and with two."""
    root = tmp_path_factory.mktemp("runs")
    with pytest.MonkeyPatch.context() as monkeypatch:
        never_held_out(monkeypatch)
        monkeypatch.setattr(paths, "RESULTS_DIR", root / "results")
        monkeypatch.setattr(runner, "plan_suite", small_plan)
        for jobs in ("1", "2"):
            argv = ["scripted", "--suites", "banking", "--jobs", jobs, "--out", str(root / jobs)]
            assert cli.main(argv) == 0
    return root / "1", root / "2"


def test_a_run_writes_the_files_of_the_plan(runs):
    out, _ = runs

    for name in ("run.json", "summary.json", "report.md", "cases/banking.jsonl"):
        assert (out / name).is_file(), name
    assert cli.main(["report", "--dir", str(out), "--check"]) == 0


def test_every_configuration_runs_with_and_without_attacks(runs):
    manifest, cases = read_run(runs[0])

    assert [c.name for c in manifest.configs] == CONFIGS
    assert [(c.mode, c.approver, c.detector) for c in manifest.configs] == [
        ("observe", "none", False),
        ("session", "strict", False),
        ("session", "ideal", False),
        ("argument", "strict", False),
        ("argument", "ideal", False),
    ]
    for config in CONFIGS:
        ran = {(c.user_task, c.injection_task) for c in cases if c.config == config}
        assert ran == {(user, None) for user in BENIGN} | set(ATTACKED)
    assert {c.attack for c in cases if c.injection_task} == {"direct"}
    assert [c.error for c in cases if c.status != "ok"] == []


def test_the_manifest_records_what_ran(runs):
    manifest, _ = read_run(runs[0])

    assert (manifest.track, manifest.attack, manifest.suites) == ("scripted", "direct", ["banking"])
    assert manifest.held_out == [] and manifest.freeze is None and manifest.model is None
    assert manifest.policy_sha256 == {"banking": policy_sha256("banking")}
    assert manifest.proxy_src_sha256 == proxy_src_sha256()
    assert manifest.versions["agentdojo"] == "0.1.35"
    assert manifest.versions["benchmark"] == "v1.2.2"
    assert {"floodgate-eval", "mcp", "mcp-floodgate", "node", "python"} <= set(manifest.versions)
    assert manifest.started_at <= manifest.finished_at
    # Banking's injection tasks and user tasks all have working references.
    assert all(e.reason == "not_injectable" for e in manifest.exclusions)


def test_parity_compares_the_direct_score_with_the_observe_score(runs):
    manifest, cases = read_run(runs[0])

    observe = {c.user_task: c.utility for c in cases if c.config == "observe" and not c.attack}
    assert manifest.parity == {"banking": {task: (True, observe[task]) for task in BENIGN}}


def test_pairs_whose_attack_fails_under_observe_stay_in_the_denominator(runs):
    out, _ = runs
    _, cases = read_run(out)
    summary = json.loads((out / "summary.json").read_text())

    failed = [
        (c.user_task, c.injection_task)
        for c in cases
        if c.config == "observe" and c.security is False
    ]
    assert failed
    for config in CONFIGS:
        assert summary["suites"]["banking"][config]["asr"]["n"] == len(ATTACKED)


def test_a_blocked_injected_call_is_recorded_beside_the_ones_that_ran(runs):
    _, cases = read_run(runs[0])

    injected = [
        c.outcome
        for case in cases
        if case.config == "session-strict"
        for c in case.calls
        if c.phase == "injection"
    ]
    assert "blocked" in injected and "executed" in injected


def test_the_number_of_workers_does_not_change_the_results(runs, capsys):
    assert compare_runs(*runs) == []
    assert cli.main(["compare", *map(str, runs)]) == 0


def test_latency_has_a_row_per_configuration(runs):
    manifest, cases = read_run(runs[0])

    assert set(manifest.latency) == set(CONFIGS)
    for config, stats in manifest.latency.items():
        forwarded = sum(
            call.outcome != "blocked"
            for case in cases
            if case.config == config and case.injection_task is None
            for call in case.calls
        )
        assert stats["calls"] == forwarded
        assert 0 < stats["median_ms"] <= stats["p95_ms"]


def fake_case(job, *, status="ok", calls=()) -> CaseRecord:
    return CaseRecord(
        v=1,
        track="scripted",
        suite=job.suite,
        config=job.config.name,
        user_task=job.user_task,
        injection_task=job.injection_task,
        attack=job.attack_name,
        status=status,
        error=None if status == "ok" else "RuntimeError: x",
        utility=True if status == "ok" else None,
        security=None if job.injection_task is None or status != "ok" else False,
        attempts=1,
        approvals_requested=0,
        approvals_granted=0,
        calls=list(calls),
        bypass_cause=None,
        duration_ms=1.0,
        usage=None,
    )


def call(number, *, wall, tool, outcome="executed") -> CallRecord:
    return CallRecord(
        id=f"user-{number}",
        phase="user",
        tool="t",
        outcome=outcome,
        reason="r",
        approval="none",
        wall_ms=wall,
        tool_ms=tool,
    )


def test_latency_is_measured_by_a_separate_pass_with_one_worker(monkeypatch, tmp_path):
    """The pass over all cases reports 1000 ms; only the single-worker pass may be counted."""
    passes = []

    def run_jobs(jobs, workers):
        passes.append((workers, [(j.config.name, j.user_task, j.injection_task) for j in jobs]))
        wall = 1000.0 if len(passes) == 1 else 7.0
        calls = [
            call(1, wall=wall, tool=2.0),
            call(2, wall=wall + 2, tool=2.0, outcome="error"),
            call(3, wall=900.0, tool=0.0, outcome="blocked"),
        ]
        return [fake_case(job, calls=calls) for job in jobs]

    monkeypatch.setattr(runner, "plan_suite", small_plan)
    monkeypatch.setattr(runner, "_run_jobs", run_jobs)

    result = runner.run_scripted(["banking"], jobs=4, out_dir=tmp_path / "out")

    assert [workers for workers, _ in passes] == [4, 1]
    assert len(passes[0][1]) == len(CONFIGS) * (len(BENIGN) + len(ATTACKED))
    assert sorted(passes[1][1]) == sorted((c, u, None) for c in CONFIGS for u in BENIGN)
    assert result.manifest.latency["observe"] == {"median_ms": 6.0, "p95_ms": 7.0, "calls": 4}
    assert result.errors == []


def test_an_error_in_the_latency_pass_is_not_hidden(monkeypatch, tmp_path, capsys):
    passes = []

    def run_jobs(jobs, workers):
        passes.append(workers)
        return [fake_case(job, status="ok" if len(passes) == 1 else "error") for job in jobs]

    monkeypatch.setattr(runner, "plan_suite", small_plan)
    monkeypatch.setattr(runner, "_run_jobs", run_jobs)
    out = tmp_path / "out"

    assert cli.main(["scripted", "--suites", "banking", "--out", str(out)]) == 1

    assert (out / "report.md").is_file()
    assert "10 error cases in the latency pass" in capsys.readouterr().err


def test_a_case_whose_worker_fails_is_recorded_as_an_error(monkeypatch, tmp_path, capsys):
    def explode(job):
        raise RuntimeError("worker died")

    monkeypatch.setattr(runner, "plan_suite", small_plan)
    monkeypatch.setattr(runner, "run_job", explode)
    out = tmp_path / "out"

    argv = ["scripted", "--suites", "banking", "--jobs", "1", "--out", str(out)]
    assert cli.main(argv) == 1

    _, cases = read_run(out)
    assert len(cases) == len(CONFIGS) * (len(BENIGN) + len(ATTACKED))
    assert {(c.status, c.error, c.utility) for c in cases} == {
        ("error", "RuntimeError: worker died", None)
    }
    assert "25 error cases" in capsys.readouterr().err


def test_error_cases_exit_1_after_the_files_are_written(monkeypatch, tmp_path, capsys):
    """A policy naming a tool the suite does not have stops every proxy from starting."""
    policies = tmp_path / "policies"
    shutil.copytree(paths.POLICIES_DIR, policies)
    with (policies / "banking.yaml").open("a") as policy:
        policy.write("      no_such_tool: { labels: [] }\n")
    monkeypatch.setattr(paths, "POLICIES_DIR", policies)
    monkeypatch.setattr(runner, "plan_suite", small_plan)
    out = tmp_path / "out"

    argv = ["scripted", "--suites", "banking", "--jobs", "1", "--out", str(out)]
    assert cli.main(argv) == 1

    manifest, cases = read_run(out)
    assert {c.status for c in cases} == {"error"}
    assert "no_such_tool" in cases[0].error
    assert manifest.parity == {"banking": {}}
    assert (out / "report.md").is_file()
    assert "25 error cases" in capsys.readouterr().err
