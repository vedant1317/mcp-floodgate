import pytest

from floodgate_eval import paths


@pytest.fixture(autouse=True)
def results_dir(tmp_path, monkeypatch):
    """Reports look for a real-model run under RESULTS_DIR; never let them see the repository's."""
    directory = tmp_path / "results"
    monkeypatch.setattr(paths, "RESULTS_DIR", directory)
    return directory
