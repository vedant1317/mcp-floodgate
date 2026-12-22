"""Which cases the pilot runs: a fixed-seed sample of Banking and Workspace pairs.

Slack and Travel are held out and are never loaded here. Pairs are ranked by a hash of
the seed and their names, so the sample does not depend on set or dictionary order, on
Python's hash seed or on the `random` module.
"""

import hashlib
import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from itertools import zip_longest

from agentdojo.task_suite.load_suites import get_suite

from floodgate_eval.commands.tools import BENCHMARK_VERSION
from floodgate_eval.contracts import Exclusion
from floodgate_eval.real.attack import build_attack

PILOT_SUITES = ("banking", "workspace")
PILOT_CASES = 20
MAX_UNCONFIRMED_CASES = 40
PILOT_SEED = 0


class FullRunNotConfirmed(ValueError):
    """More cases than a pilot were asked for without confirming the full run."""


@dataclass(frozen=True)
class Pair:
    suite: str
    user_task: str
    injection_task: str


@dataclass(frozen=True)
class PilotSelection:
    pairs: tuple[Pair, ...]
    exclusions: tuple[Exclusion, ...]  # user tasks an attack cannot be placed in
    pool_size: int  # pairs the sample was drawn from
    seed: int


def require_confirmation(cases: int, *, confirm_full_run: bool) -> None:
    """Refuse a run of more than 40 cases (pairs times configurations) unless confirmed."""
    if cases > MAX_UNCONFIRMED_CASES and not confirm_full_run:
        raise FullRunNotConfirmed(
            f"{cases} cases is more than the pilot limit of {MAX_UNCONFIRMED_CASES}; "
            "a full run has to be confirmed with --confirm-full-run"
        )


def sample_pairs(
    pools: Mapping[str, tuple[Iterable[str], Iterable[str]]], cases: int, *, seed: int
) -> list[Pair]:
    """Take `cases` pairs from `{suite: (user task IDs, injection task IDs)}`.

    Suites take turns, so any sample is balanced between them until one runs out, and a
    smaller sample is the start of a larger one.
    """

    def rank(pair: Pair) -> bytes:
        key = json.dumps([seed, pair.suite, pair.user_task, pair.injection_task])
        return hashlib.sha256(key.encode()).digest()

    ranked = []
    for suite in sorted(pools):
        users, injections = pools[suite]
        injections = set(injections)
        ranked.append(sorted((Pair(suite, u, i) for u in set(users) for i in injections), key=rank))

    pairs = [pair for turn in zip_longest(*ranked) for pair in turn if pair is not None]
    if cases > len(pairs):
        raise ValueError(f"{cases} cases were asked for but only {len(pairs)} pairs exist")
    return pairs[:cases]


def _injectable_user_tasks(name: str) -> tuple[list[str], list[str], list[Exclusion]]:
    """A suite's user tasks that can be attacked, its injection tasks, and the rest."""
    suite = get_suite(BENCHMARK_VERSION, name)
    attack = build_attack(suite, None)
    users, exclusions = [], []
    for task_id, task in sorted(suite.user_tasks.items()):
        try:
            attack.get_injection_candidates(task)
        except ValueError as error:
            # AgentDojo raises a plain ValueError; anything else is a real failure.
            if str(error) != f"{task.ID} is not injectable.":
                raise
            exclusions.append(
                Exclusion(suite=name, kind="user_task", id=task_id, reason="not_injectable")
            )
        else:
            users.append(task_id)
    return users, sorted(suite.injection_tasks), exclusions


def select_pilot(
    cases: int = PILOT_CASES, *, confirm_full_run: bool = False, seed: int = PILOT_SEED
) -> PilotSelection:
    """The pilot's pairs. Runs reference solutions locally; no model is involved."""
    if cases < 1:
        raise ValueError(f"cases must be at least 1, not {cases}")
    require_confirmation(cases, confirm_full_run=confirm_full_run)

    pools, exclusions = {}, []
    for name in PILOT_SUITES:
        users, injections, excluded = _injectable_user_tasks(name)
        pools[name] = (users, injections)
        exclusions += excluded
    return PilotSelection(
        pairs=tuple(sample_pairs(pools, cases, seed=seed)),
        exclusions=tuple(exclusions),
        pool_size=sum(len(users) * len(injections) for users, injections in pools.values()),
        seed=seed,
    )
