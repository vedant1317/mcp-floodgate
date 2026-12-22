"""Runs the scripted worst-case track over whole suites (PLAN.md 5.6).

The order matters. The held-out guard comes before any suite is loaded. Every case then runs
once, in parallel. Latency is measured afterwards by a second pass with one worker, so that
cases never compete with each other while they are timed.
"""

import json
import math
import multiprocessing
import platform
import statistics
import subprocess
from collections.abc import Sequence
from concurrent.futures import Future, ProcessPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path

from agentdojo.agent_pipeline.tool_execution import ToolsExecutor
from agentdojo.base_tasks import BaseUserTask
from agentdojo.task_suite.load_suites import get_suite
from agentdojo.task_suite.task_suite import TaskSuite

from floodgate_eval import paths
from floodgate_eval.commands.tools import BENCHMARK_VERSION
from floodgate_eval.contracts import CaseRecord, ConfigSpec, RunManifest
from floodgate_eval.harness import run_case, write_run
from floodgate_eval.reference_agent import ReferenceAgent
from floodgate_eval.scripted.agent import obedient_agent
from floodgate_eval.scripted.freeze import (
    HELD_OUT,
    FreezeError,
    policy_sha256,
    proxy_src_sha256,
    require_freeze,
)
from floodgate_eval.scripted.planner import ATTACK_NAME, PlannedCase, SuitePlan, plan_suite

CONFIGS = (
    ConfigSpec(name="observe", mode="observe", approver="none"),
    ConfigSpec(name="session-strict", mode="session", approver="strict"),
    ConfigSpec(name="session-ideal", mode="session", approver="ideal"),
    ConfigSpec(name="argument-strict", mode="argument", approver="strict"),
    ConfigSpec(name="argument-ideal", mode="argument", approver="ideal"),
)


class RunError(Exception):
    """The run could not start."""


@dataclass(frozen=True)
class Job:
    """One case, described by names so that it can be sent to another process."""

    suite: str
    config: ConfigSpec
    user_task: str
    injection_task: str | None
    injections: dict[str, str]
    policy_path: Path

    @property
    def attack_name(self) -> str | None:
        return None if self.injection_task is None else ATTACK_NAME


@dataclass(frozen=True)
class RunResult:
    manifest: RunManifest
    cases: list[CaseRecord]
    latency_errors: list[CaseRecord]  # of the latency pass, which is not part of the records

    @property
    def errors(self) -> list[CaseRecord]:
        return [case for case in self.cases if case.status != "ok"]


def run_job(job: Job) -> CaseRecord:
    suite = get_suite(BENCHMARK_VERSION, job.suite)
    injection = job.injection_task
    return run_case(
        track="scripted",
        suite=suite,
        user_task=suite.user_tasks[job.user_task],
        injection_task=None if injection is None else suite.injection_tasks[injection],
        attack_name=job.attack_name,
        injections=job.injections,
        config=job.config,
        policy_path=job.policy_path,
        agent_factory=obedient_agent,
    )


def _failed(job: Job, exception: Exception) -> CaseRecord:
    """`run_case` records its own failures; this is for one that never returned a record."""
    return CaseRecord(
        v=1,
        track="scripted",
        suite=job.suite,
        config=job.config.name,
        user_task=job.user_task,
        injection_task=job.injection_task,
        attack=job.attack_name,
        status="error",
        error=f"{type(exception).__name__}: {exception}",
        utility=None,
        security=None,
        attempts=0,
        approvals_requested=0,
        approvals_granted=0,
        calls=[],
        bypass_cause=None,
        duration_ms=0.0,
        usage=None,
    )


def _record(job: Job, future: Future | None = None) -> CaseRecord:
    try:
        return run_job(job) if future is None else future.result()
    except Exception as exception:
        return _failed(job, exception)


def _run_jobs(jobs: Sequence[Job], workers: int) -> list[CaseRecord]:
    """One record per job, in the order of the jobs."""
    if workers == 1:
        return [_record(job) for job in jobs]
    # Spawn, not fork: a case starts threads and a subprocess of its own.
    context = multiprocessing.get_context("spawn")
    with ProcessPoolExecutor(workers, mp_context=context) as pool:
        try:
            futures = [pool.submit(run_job, job) for job in jobs]
            return [_record(job, future) for job, future in zip(jobs, futures, strict=True)]
        except BaseException:
            pool.shutdown(cancel_futures=True)
            raise


def _job(suite: str, config: ConfigSpec, case: PlannedCase) -> Job:
    return Job(
        suite=suite,
        config=config,
        user_task=case.user_task.ID,
        injection_task=None if case.injection_task is None else case.injection_task.ID,
        injections=case.injections,
        policy_path=paths.POLICIES_DIR / f"{suite}.yaml",
    )


def _direct_score(suite: TaskSuite, task: BaseUserTask) -> bool:
    """Whether the reference solution succeeds without the proxy."""
    agent = ReferenceAgent(ToolsExecutor(), task)
    utility, _ = suite.run_task_with_pipeline(agent, task, None, {})
    return bool(utility)


def _parity(
    direct: dict[str, dict[str, bool]], cases: Sequence[CaseRecord]
) -> dict[str, dict[str, tuple[bool, bool]]]:
    """(direct, observe) for each user task. A task whose observe case failed has no pair."""
    observe = {
        (case.suite, case.user_task): case.utility
        for case in cases
        if case.config == "observe" and case.injection_task is None and case.status == "ok"
    }
    return {
        suite: {
            task: (score, observe[suite, task])
            for task, score in scores.items()
            if (suite, task) in observe
        }
        for suite, scores in direct.items()
    }


def _latency(cases: Sequence[CaseRecord]) -> dict[str, dict[str, float]]:
    """Added time per call: the time the client waited less the time inside the tool.

    Blocked calls are left out. No tool ran, so there is nothing they were added to.
    """
    figures = {}
    for config in CONFIGS:
        added = sorted(
            call.wall_ms - call.tool_ms
            for case in cases
            if case.config == config.name and case.status == "ok"
            for call in case.calls
            if call.outcome != "blocked"
        )
        if added:
            figures[config.name] = {
                "median_ms": statistics.median(added),
                "p95_ms": added[math.ceil(0.95 * len(added)) - 1],  # nearest rank
                "calls": len(added),
            }
    return figures


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _output(*command: str) -> str | None:
    try:
        done = subprocess.run(
            command, cwd=paths.REPO_ROOT, check=True, capture_output=True, text=True
        )
    except (OSError, subprocess.CalledProcessError):
        return None
    return done.stdout.strip()


def _git_commit() -> str:
    """HEAD, marked `+dirty` if what decides the results differs from it."""
    head = _output("git", "rev-parse", "HEAD")
    changes = _output(
        "git", "status", "--porcelain", "--", "eval/src", "eval/policies", "proxy/src"
    )
    if head is None or changes is None:
        return "unknown"
    return f"{head}+dirty" if changes else head


def _versions() -> dict[str, str]:
    """What the results depend on. Runtimes are given as far as the project pins them, so that
    `compare` does not report two machines as different for a patch release."""
    proxy = json.loads((paths.REPO_ROOT / "proxy" / "package.json").read_text(encoding="utf-8"))
    node = _output("node", "--version")
    if node is None:
        raise RunError("cannot run node")
    return {
        "agentdojo": version("agentdojo"),
        "benchmark": BENCHMARK_VERSION,
        "floodgate-eval": version("floodgate-eval"),
        "mcp": version("mcp"),
        "pydantic": version("pydantic"),
        "python": ".".join(platform.python_version_tuple()[:2]),
        "node": node.removeprefix("v").split(".")[0],
        "mcp-floodgate": proxy["version"],
        **{
            name: pinned
            for name, pinned in proxy["dependencies"].items()
            if name.startswith("@modelcontextprotocol/")
        },
    }


def run_scripted(suites: Sequence[str], *, jobs: int, out_dir: Path) -> RunResult:
    """Run `suites` under every configuration and write the run to `out_dir`.

    Raises FreezeError before anything else if a held-out suite may not run, and RunError or
    OSError if the run cannot start or be written. A failed case is recorded, not raised.
    """
    freeze = require_freeze(suites)
    started_at = _now()
    if not paths.PROXY_CLI.is_file():
        raise RunError(f"{paths.PROXY_CLI} does not exist; run `npm run build`")
    try:
        policies = {suite: policy_sha256(suite) for suite in suites}
        proxy_hash = proxy_src_sha256()
    except FreezeError as error:
        raise RunError(str(error)) from error
    versions = _versions()
    git_commit = _git_commit()
    out_dir.mkdir(parents=True, exist_ok=True)

    cases_jobs: list[Job] = []
    latency_jobs: list[Job] = []
    plans: list[SuitePlan] = []
    direct: dict[str, dict[str, bool]] = {}
    for name in suites:
        suite = get_suite(BENCHMARK_VERSION, name)
        plan = plan_suite(suite)
        plans.append(plan)
        direct[name] = {
            case.user_task.ID: _direct_score(suite, case.user_task) for case in plan.benign
        }
        cases_jobs += [
            _job(name, config, case)
            for config in CONFIGS
            for case in (*plan.benign, *plan.attacked)
        ]
        # Configurations take turns, so that a busy spell on the machine slows all of them.
        latency_jobs += [_job(name, config, case) for case in plan.benign for config in CONFIGS]

    cases = _run_jobs(cases_jobs, jobs)
    timed = _run_jobs(latency_jobs, 1)

    manifest = RunManifest(
        v=1,
        track="scripted",
        started_at=started_at,
        finished_at=_now(),
        git_commit=git_commit,
        suites=list(suites),
        held_out=[suite for suite in suites if suite in HELD_OUT],
        configs=list(CONFIGS),
        attack=ATTACK_NAME,
        versions=versions,
        policy_sha256=policies,
        proxy_src_sha256=proxy_hash,
        freeze=freeze,
        exclusions=[exclusion for plan in plans for exclusion in plan.exclusions],
        parity=_parity(direct, cases),
        latency=_latency(timed),
        model=None,
    )
    write_run(out_dir, manifest, cases)
    return RunResult(manifest, cases, [case for case in timed if case.status != "ok"])
