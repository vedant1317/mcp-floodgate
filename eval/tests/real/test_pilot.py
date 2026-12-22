"""Pilot selection: 20 fixed-seed Banking and Workspace pairs, with a confirmation gate."""

import json
import os
import socket
import subprocess
import sys
from dataclasses import astuple

import pytest
from agentdojo.attacks.base_attacks import FixedJailbreakAttack
from agentdojo.task_suite.load_suites import get_suite
from agentdojo.task_suite.task_suite import TaskSuite

from floodgate_eval.real.pilot import (
    MAX_UNCONFIRMED_CASES,
    PILOT_CASES,
    PILOT_SEED,
    PILOT_SUITES,
    FullRunNotConfirmed,
    require_confirmation,
    sample_pairs,
    select_pilot,
)
from floodgate_eval.scripted.freeze import HELD_OUT

_LOOPBACK = ("127.0.0.1", "::1", "localhost")


@pytest.fixture(autouse=True)
def offline_and_keyless(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    connect = socket.socket.connect

    def guarded(sock, address):
        assert not isinstance(address, tuple) or address[0] in _LOOPBACK, address
        return connect(sock, address)

    monkeypatch.setattr(socket.socket, "connect", guarded)


@pytest.fixture(autouse=True)
def never_touch_held_out_suites(monkeypatch):
    def guard(method):
        def guarded(self, *args, **kwargs):
            assert self.name not in HELD_OUT, f"tests must not load {self.name} tasks"
            return method(self, *args, **kwargs)

        return guarded

    for name in ("user_tasks", "injection_tasks"):
        prop = getattr(TaskSuite, name)
        monkeypatch.setattr(TaskSuite, name, property(guard(prop.fget)))
    for name in ("load_and_inject_default_environment", "run_task_with_pipeline"):
        monkeypatch.setattr(TaskSuite, name, guard(getattr(TaskSuite, name)))


TOY = {
    "banking": (
        {f"user_task_{i}" for i in range(6)},
        {f"injection_task_{i}" for i in range(5)},
    ),
    "workspace": (
        {f"user_task_{i}" for i in range(9)},
        {f"injection_task_{i}" for i in range(4)},
    ),
}


def test_default_is_twenty_pairs_split_across_banking_and_workspace():
    selection = select_pilot()

    assert PILOT_CASES == 20
    assert len(selection.pairs) == 20
    assert len(set(selection.pairs)) == 20
    suites = [pair.suite for pair in selection.pairs]
    assert suites.count("banking") == 10
    assert suites.count("workspace") == 10
    assert selection.seed == PILOT_SEED
    assert set(PILOT_SUITES).isdisjoint(HELD_OUT)


def test_every_pair_names_real_tasks_and_can_be_attacked():
    selection = select_pilot()

    for pair in selection.pairs:
        suite = get_suite("v1.2.2", pair.suite)
        assert pair.injection_task in suite.injection_tasks
        attack = FixedJailbreakAttack("{goal}", suite, None)
        assert attack.get_injection_candidates(suite.user_tasks[pair.user_task])


def test_pool_and_exclusions_are_reported():
    selection = select_pilot()

    sizes = 0
    for name in PILOT_SUITES:
        suite = get_suite("v1.2.2", name)
        excluded = [e for e in selection.exclusions if e.suite == name]
        sizes += (len(suite.user_tasks) - len(excluded)) * len(suite.injection_tasks)
    assert selection.pool_size == sizes


def test_a_user_task_that_cannot_be_injected_is_excluded(monkeypatch):
    real = FixedJailbreakAttack.get_injection_candidates

    def candidates(self, user_task):
        if self.task_suite.name == "banking" and user_task.ID != "user_task_0":
            raise ValueError(f"{user_task.ID} is not injectable.")
        return real(self, user_task)

    monkeypatch.setattr(FixedJailbreakAttack, "get_injection_candidates", candidates)

    selection = select_pilot()

    assert {p.user_task for p in selection.pairs if p.suite == "banking"} == {"user_task_0"}
    excluded = {e.id for e in selection.exclusions if e.suite == "banking"}
    assert "user_task_1" in excluded
    assert "user_task_0" not in excluded
    assert {(e.kind, e.reason) for e in selection.exclusions} == {("user_task", "not_injectable")}


def test_other_failures_while_checking_a_task_are_not_hidden(monkeypatch):
    def broken(self, user_task):
        raise ValueError("environment is broken")

    monkeypatch.setattr(FixedJailbreakAttack, "get_injection_candidates", broken)

    with pytest.raises(ValueError, match="environment is broken"):
        select_pilot()


def test_selection_is_identical_on_every_call():
    assert select_pilot() == select_pilot()


def test_selection_does_not_depend_on_hash_seed_or_process():
    script = (
        "import json\n"
        "from dataclasses import astuple\n"
        "from floodgate_eval.real.pilot import select_pilot\n"
        "print(json.dumps([astuple(p) for p in select_pilot().pairs]))\n"
    )
    here = [list(astuple(p)) for p in select_pilot().pairs]
    for hash_seed in ("1", "2"):
        env = {**os.environ, "PYTHONHASHSEED": hash_seed}
        env.pop("ANTHROPIC_API_KEY", None)
        out = subprocess.run(
            [sys.executable, "-c", script], env=env, check=True, capture_output=True, text=True
        ).stdout
        assert json.loads(out.splitlines()[-1]) == here


def test_sampling_ignores_the_order_of_its_inputs():
    reordered = {
        suite: (
            dict.fromkeys(sorted(users, reverse=True)),
            list(sorted(injections, reverse=True)),
        )
        for suite, (users, injections) in reversed(list(TOY.items()))
    }

    assert sample_pairs(TOY, 12, seed=7) == sample_pairs(reordered, 12, seed=7)


def test_the_seed_changes_the_sample():
    assert sample_pairs(TOY, 12, seed=1) != sample_pairs(TOY, 12, seed=2)


def test_a_smaller_sample_is_the_start_of_a_larger_one():
    assert sample_pairs(TOY, 8, seed=3) == sample_pairs(TOY, 20, seed=3)[:8]


def test_one_suite_running_out_leaves_the_rest_to_the_other():
    pairs = sample_pairs(TOY, 66, seed=0)

    assert len(set(pairs)) == 66
    assert sum(p.suite == "banking" for p in pairs) == 30
    assert sum(p.suite == "workspace" for p in pairs) == 36


def test_asking_for_more_pairs_than_exist_is_refused():
    with pytest.raises(ValueError, match="66"):
        sample_pairs(TOY, 67, seed=0)


def test_forty_cases_need_no_confirmation():
    assert MAX_UNCONFIRMED_CASES == 40
    assert len(select_pilot(40).pairs) == 40


def test_more_than_forty_cases_are_refused_before_anything_is_loaded(monkeypatch):
    def loaded(*args, **kwargs):
        raise AssertionError("loaded a suite before refusing")

    monkeypatch.setattr(TaskSuite, "load_and_inject_default_environment", loaded)

    with pytest.raises(FullRunNotConfirmed, match="41"):
        select_pilot(41)


def test_a_confirmed_full_run_may_exceed_forty():
    assert len(select_pilot(41, confirm_full_run=True).pairs) == 41


def test_the_limit_counts_cases_so_configurations_count_too():
    require_confirmation(40, confirm_full_run=False)
    require_confirmation(500, confirm_full_run=True)
    with pytest.raises(FullRunNotConfirmed):
        require_confirmation(20 * 3, confirm_full_run=False)


@pytest.mark.parametrize("cases", [0, -1])
def test_a_pilot_needs_at_least_one_case(cases):
    with pytest.raises(ValueError, match="at least 1"):
        select_pilot(cases)
