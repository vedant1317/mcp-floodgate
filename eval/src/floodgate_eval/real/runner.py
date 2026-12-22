"""Runs the chosen pairs against the model, one at a time, saving after every case."""

import contextlib
import platform
import signal
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any, Literal

from agentdojo.agent_pipeline.agent_pipeline import load_system_message
from agentdojo.agent_pipeline.base_pipeline_element import BasePipelineElement

from floodgate_eval import paths
from floodgate_eval.contracts import CaseRecord, ConfigSpec, RunManifest
from floodgate_eval.harness import run_case, write_run
from floodgate_eval.real.agent import build_agent, sent_system_prompt
from floodgate_eval.real.attack import ATTACK_NAME, ATTACK_TEXT, build_attack
from floodgate_eval.real.client import (
    ENDPOINT,
    GatedClient,
    PerRequestClient,
    Replies,
    StopFlag,
    scrub,
)
from floodgate_eval.real.detector import DETECTOR_SETTINGS
from floodgate_eval.real.metering import Budget, MeteredClient
from floodgate_eval.real.pilot import Pair, PilotSelection
from floodgate_eval.real.selection import load_suite
from floodgate_eval.scripted import freeze

CONFIGS = {
    config.name: config
    for config in (
        ConfigSpec(name="observe", mode="observe", approver="none"),
        ConfigSpec(name="session-strict", mode="session", approver="strict"),
        ConfigSpec(name="session-ideal", mode="session", approver="ideal"),
        ConfigSpec(name="argument-strict", mode="argument", approver="strict"),
        ConfigSpec(name="argument-ideal", mode="argument", approver="ideal"),
        ConfigSpec(name="pi_detector", mode="observe", approver="none", detector=True),
    )
}
_FATAL_STATUSES = {401, 403, 404}

Stopped = Literal["budget", "interrupted", "rejected"]


@dataclass(frozen=True)
class Settings:
    model: str
    price_in: float  # US dollars per million tokens
    price_out: float
    max_usd: float
    max_tokens: int
    temperature: float | None  # None sends no temperature


@dataclass(frozen=True)
class RunResult:
    records: tuple[CaseRecord, ...]
    spent_usd: float  # everything charged, unrounded
    planned: int
    stopped: Stopped | None


@contextlib.contextmanager
def _interruptible(stop: StopFlag) -> Iterator[None]:
    """The first Ctrl-C lets the request in flight finish; the second aborts it.

    Python's own handler is not enough: under `asyncio.run` it cancels the request, and
    AgentDojo's retry then sends it again and the interrupt is lost.
    """
    if threading.current_thread() is not threading.main_thread():
        yield
        return

    def handle(_signum, _frame) -> None:
        if stop.requested:
            raise KeyboardInterrupt
        stop.requested = True
        print(
            "\nStopping after the request in flight. Press Ctrl-C again to abort it.",
            file=sys.stderr,
        )

    previous = signal.signal(signal.SIGINT, handle)
    try:
        yield
    finally:
        signal.signal(signal.SIGINT, previous)


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _git_commit() -> str:
    try:
        done = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=paths.REPO_ROOT,
            check=True,
            capture_output=True,
            text=True,
        )
    except (OSError, subprocess.CalledProcessError):
        return "unknown"
    return done.stdout.strip()


def _versions(*, detector: bool) -> dict[str, str]:
    names = ["agentdojo", "anthropic", "floodgate-eval", "mcp", "pydantic"]
    if detector:
        names += ["torch", "transformers"]
    found = {"python": platform.python_version()}
    for name in names:
        try:
            found[name] = version(name)
        except PackageNotFoundError:
            found[name] = "not installed"
    return found


def run_cases(
    settings: Settings,
    selection: PilotSelection,
    configs: Sequence[ConfigSpec],
    *,
    out_dir: Path,
    api_key: str,
    make_client: Callable[[str], Any],
    detector: BasePipelineElement | None,
    freeze_record: dict | None,
    progress: Callable[[str], None] = lambda line: print(line, flush=True),
) -> RunResult:
    """Run every pair under every configuration until done, out of money or interrupted.

    Raises OSError if the run directory cannot be written; nothing has been spent if that
    happens on the first write.
    """
    budget = Budget(settings.max_usd, settings.price_in, settings.price_out)
    system_prompt = load_system_message(None)
    stop = StopFlag()
    records: list[CaseRecord] = []
    planned = [(pair, config) for pair in selection.pairs for config in configs]
    suite_names = sorted({pair.suite for pair in selection.pairs})
    started = _now()
    commit = _git_commit()
    policy_hashes = {name: freeze.policy_sha256(name) for name in suite_names}
    proxy_hash = freeze.proxy_src_sha256()
    stopped: Stopped | None = None

    def save() -> None:
        manifest = RunManifest(
            v=1,
            track="real",
            started_at=started,
            finished_at=_now(),
            git_commit=commit,
            suites=suite_names,
            held_out=[name for name in suite_names if name in freeze.HELD_OUT],
            configs=list(configs),
            attack=ATTACK_NAME,
            versions=_versions(detector=detector is not None),
            policy_sha256=policy_hashes,
            proxy_src_sha256=proxy_hash,
            freeze=freeze_record,
            exclusions=list(selection.exclusions),
            parity={},
            latency=None,
            # Money and temperature are text: the report rounds numbers to 3 places.
            model={
                "id": settings.model,
                "endpoint": ENDPOINT,
                "temperature": "omit"
                if settings.temperature is None
                else str(settings.temperature),
                "max_tokens": settings.max_tokens,
                "system_prompt": sent_system_prompt(settings.model, system_prompt),
                "attack_text": ATTACK_TEXT,
                "price_in_usd_per_mtok": str(settings.price_in),
                "price_out_usd_per_mtok": str(settings.price_out),
                "max_usd": str(settings.max_usd),
                "spent_usd": str(budget.spent_usd),
                "sample_seed": selection.seed,
                "sample_pool_size": selection.pool_size,
                "planned_cases": len(planned),
                "not_started": len(planned) - len(records),
                "stopped": stopped,
                "detector": None if detector is None else dict(DETECTOR_SETTINGS),
            },
        )
        try:
            write_run(out_dir, manifest, records)
        except OSError as error:
            raise OSError(f"{error}; ${budget.spent_usd:.4f} had been spent") from error

    def run_one(pair: Pair, config: ConfigSpec) -> Replies:
        replies = Replies()
        client = MeteredClient(PerRequestClient(lambda: make_client(api_key), replies), budget)
        gated = GatedClient(client, stop)

        def agent(session, user_task, injection_task) -> BasePipelineElement:
            return build_agent(
                session,
                client=gated,
                replies=replies,
                model=settings.model,
                temperature=settings.temperature,
                max_tokens=settings.max_tokens,
                system_prompt=system_prompt,
                detector=detector if config.detector else None,
            )

        identity = {
            "track": "real",
            "suite": pair.suite,
            "config": config.name,
            "user_task": pair.user_task,
            "injection_task": pair.injection_task,
        }
        try:
            suite = load_suite(pair.suite)
            user_task = suite.user_tasks[pair.user_task]
            injection_task = suite.injection_tasks[pair.injection_task]
            record = run_case(
                track="real",
                suite=suite,
                user_task=user_task,
                injection_task=injection_task,
                attack_name=ATTACK_NAME,
                injections=build_attack(suite, None).attack(user_task, injection_task),
                config=config,
                policy_path=paths.POLICIES_DIR / f"{pair.suite}.yaml",
                agent_factory=agent,
            )
        except KeyboardInterrupt:
            # What it cost is known; what it called went with the unfinished case.
            message = "interrupted by the user; its calls were not recorded"
            records.append(_unscored(identity, message, client))
            raise
        except Exception as error:
            # `run_case` records its own failures; this is the attack text failing to build.
            record = _unscored(identity, f"{type(error).__name__}: {error}", client)
        records.append(
            record.model_copy(
                update={
                    "usage": client.usage,
                    "error": None if record.error is None else scrub(record.error, api_key),
                }
            )
        )
        return replies

    save()  # before any spending, so that an unwritable directory costs nothing
    with _interruptible(stop):
        try:
            for number, (pair, config) in enumerate(planned, 1):
                if stop.requested:
                    break
                sent_before = sum(record.usage.requests for record in records)
                replies = run_one(pair, config)
                record = records[-1]
                if record.status == "budget_stopped":
                    stopped = "budget"
                elif _FATAL_STATUSES & set(replies.rejections) or (
                    # A 400 to the very first request: the settings are wrong.
                    sent_before == 0 and record.usage.requests == 1 and replies.rejections == [400]
                ):
                    # A wrong key or model would fail every case the same way.
                    stopped = "rejected"
                progress(
                    f"[{number}/{len(planned)}] {pair.suite} {pair.user_task} "
                    f"{pair.injection_task} {config.name}: {record.status}, "
                    f"${budget.spent_usd:.4f} spent"
                )
                save()
                if stopped:
                    break
        except KeyboardInterrupt:
            stop.requested = True
        # A Ctrl-C that arrived with nothing left to do did not stop anything.
        cut_short = len(records) < len(planned) or records[-1].status != "ok"
        if stopped is None and stop.requested and cut_short:
            stopped = "interrupted"
        save()
    return RunResult(tuple(records), budget.spent_usd, len(planned), stopped)


def _unscored(identity: dict, error: str, client: MeteredClient) -> CaseRecord:
    return CaseRecord(
        v=1,
        **identity,
        attack=ATTACK_NAME,
        status="error",
        error=error,
        utility=None,
        security=None,
        attempts=0,
        approvals_requested=0,
        approvals_granted=0,
        calls=[],
        bypass_cause=None,
        duration_ms=0.0,
        usage=client.usage,
    )
