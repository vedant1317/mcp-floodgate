"""Puts the toy suite on the path and keeps every test away from the real suites' held-out tasks."""

import sys
from pathlib import Path

import pytest
from agentdojo.task_suite.task_suite import TaskSuite

from floodgate_eval import paths

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "toy_suite"))


@pytest.fixture(autouse=True)
def only_the_toy_suite_is_scored(monkeypatch):
    run_task = TaskSuite.run_task_with_pipeline

    def guarded(self, *args, **kwargs):
        assert self.name == "toy", f"harness tests must not score {self.name}"
        return run_task(self, *args, **kwargs)

    monkeypatch.setattr(TaskSuite, "run_task_with_pipeline", guarded)


@pytest.fixture(autouse=True)
def results_dir(tmp_path, monkeypatch):
    """Reports look for a real-model run under RESULTS_DIR; never let them see the repository's."""
    directory = tmp_path / "results"
    monkeypatch.setattr(paths, "RESULTS_DIR", directory)
    return directory
