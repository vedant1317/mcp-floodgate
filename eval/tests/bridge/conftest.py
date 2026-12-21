"""Shared setup for the bridge tests: a toy environment, policies and a suite guard."""

from pathlib import Path

import pytest
from agentdojo.functions_runtime import FunctionsRuntime, make_function
from agentdojo.task_suite.task_suite import TaskSuite
from bridge_helpers import FAKE_PROXY, HELD_OUT, TOOLS, ToyEnv

from floodgate_eval.bridge import session as session_module


@pytest.fixture
def env() -> ToyEnv:
    return ToyEnv()


@pytest.fixture
def runtime() -> FunctionsRuntime:
    # Function objects, not registered names, so each test gets its own runtime.
    return FunctionsRuntime([make_function(tool) for tool in TOOLS])


@pytest.fixture
def fake_proxy(monkeypatch, tmp_path):
    """Launches the fake proxy instead of the built one; returns a policy path for a behaviour."""
    monkeypatch.setattr(session_module, "PROXY_CLI", FAKE_PROXY)

    def policy(startup: str = "serve") -> Path:
        path = tmp_path / "fake.yaml"
        path.write_text(startup)
        return path

    return policy


@pytest.fixture(autouse=True)
def never_run_held_out_suites(monkeypatch):
    """PLAN.md: no test runs a Slack or Travel task."""
    run_task = TaskSuite.run_task_with_pipeline

    def guarded(self, *args, **kwargs):
        assert self.name not in HELD_OUT, f"tests must not run {self.name} tasks"
        return run_task(self, *args, **kwargs)

    monkeypatch.setattr(TaskSuite, "run_task_with_pipeline", guarded)
