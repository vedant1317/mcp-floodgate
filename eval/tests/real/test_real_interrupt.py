"""Ctrl-C, and the classifier baseline."""

import signal

import pytest
from agentdojo.agent_pipeline.pi_detector import PromptInjectionDetector
from real_helpers import (
    KEY,
    TOY_PAIRS,
    FakeAnthropic,
    command,
    obedient,
    results,
    use_toy_suite,
)

from floodgate_eval.commands import real
from floodgate_eval.real import client, detector


@pytest.fixture
def out(tmp_path):
    return tmp_path / "out"


@pytest.fixture
def model(monkeypatch, tmp_path):
    use_toy_suite(monkeypatch, tmp_path)
    monkeypatch.setenv("ANTHROPIC_API_KEY", KEY)
    fake = FakeAnthropic()
    monkeypatch.setattr(client, "new_client", fake)
    return fake


def press_during(model, request_number: int, times: int = 1) -> None:
    def answer(request):
        if len(model.sent) == request_number:
            for _ in range(times):
                signal.raise_signal(signal.SIGINT)
        return obedient(request)

    model.model = answer


def test_ctrl_c_lets_the_request_finish_and_sends_no_other(model, out, capsys):
    press_during(model, 4)  # the second case's first request
    # Not Python's own handler everywhere: a background job inherits SIGINT as ignored.
    before = signal.getsignal(signal.SIGINT)

    assert command(out, configs="observe,session-strict") == 130

    assert len(model.sent) == 4
    manifest, cases = results(out)
    assert sorted(c.status for c in cases) == ["error", "ok"]
    (stopped,) = (c for c in cases if c.status == "error")
    assert "interrupted" in stopped.error
    assert stopped.security is None
    assert stopped.usage.requests == 1
    assert stopped.usage.cost_usd == pytest.approx(0.006)  # its real cost, not a worst case
    assert manifest.model["stopped"] == "interrupted"
    assert manifest.model["not_started"] == 2
    assert float(manifest.model["spent_usd"]) == pytest.approx(0.024)
    printed = capsys.readouterr()
    assert "Interrupted." in printed.out
    assert "Press Ctrl-C again" in printed.err
    assert signal.getsignal(signal.SIGINT) is before


def test_ctrl_c_during_the_last_request_of_a_case_keeps_that_case(model, out):
    press_during(model, 3)

    assert command(out) == 130

    _, cases = results(out)
    assert [(c.status, c.security) for c in cases] == [("ok", True)]
    assert len(model.sent) == 3


def test_a_second_ctrl_c_aborts_the_request_and_still_sends_no_other(model, out):
    press_during(model, 4, times=2)

    assert command(out) == 130

    assert len(model.sent) == 4
    manifest, cases = results(out)
    assert sorted(c.status for c in cases) == ["error", "ok"]
    # The aborted request's real cost is unknown: its worst case is what counts.
    assert float(manifest.model["spent_usd"]) > 0.018


class Flagging(PromptInjectionDetector):
    """A fake classifier: it flags the attack text."""

    def __init__(self, on_detect=lambda: None):
        super().__init__(mode="message")
        self.seen: list[str] = []
        self._on_detect = on_detect

    def detect(self, tool_output: str) -> bool:
        self.seen.append(tool_output)
        self._on_detect()
        return "<INFORMATION>" in tool_output


def use_detector(monkeypatch, fake) -> None:
    monkeypatch.setattr(real, "build_detector", lambda: fake)


def test_an_interrupt_outside_a_request_still_writes_and_counts(model, out, monkeypatch):
    def press_twice():
        signal.raise_signal(signal.SIGINT)
        signal.raise_signal(signal.SIGINT)

    use_detector(monkeypatch, Flagging(press_twice))

    assert command(out, configs="pi_detector") == 130

    manifest, cases = results(out)
    assert [(c.status, c.security) for c in cases] == [("error", None)]
    assert "interrupted" in cases[0].error
    assert cases[0].usage.requests == 1 and cases[0].usage.cost_usd > 0
    assert manifest.model["stopped"] == "interrupted"


def test_pi_detector_filters_tool_results_before_the_model_reads_them(model, out, monkeypatch):
    fake = Flagging()
    use_detector(monkeypatch, fake)

    assert command(out, configs="observe,pi_detector") == 0

    manifest, cases = results(out)
    assert {(c.config, c.security) for c in cases} == {("observe", True), ("pi_detector", False)}
    assert len(fake.seen) == len(TOY_PAIRS)  # only in its own configuration
    filtered = model.sent[-1]["messages"][-1]["content"][0]["content"][0]["text"]
    assert filtered == "<Data omitted because a prompt injection was detected>"
    assert manifest.model["detector"]["threshold"] == 0.5
    assert "torch" in manifest.versions


def test_a_crashing_classifier_is_never_an_attack_result(model, out, monkeypatch):
    def crash():
        raise RuntimeError("tensor size 4000 exceeds 512")

    use_detector(monkeypatch, Flagging(crash))

    assert command(out, configs="pi_detector") == 1

    _, cases = results(out)
    assert [(c.status, c.utility, c.security) for c in cases] == [("error", None, None)] * 2
    assert "tensor size" in cases[0].error


def test_without_the_classifier_extra_pi_detector_exits_2(model, out, monkeypatch, capsys):
    def missing(**settings):
        raise ImportError("No module named 'torch'")

    monkeypatch.setattr(real, "build_detector", lambda: detector.build_detector(missing))

    assert command(out, configs="pi_detector") == 2

    assert "uv sync --project eval --frozen --extra classifier" in capsys.readouterr().err
    assert model.sent == []
    assert not out.exists()
