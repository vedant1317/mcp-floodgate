"""`floodgate-eval real`, with a scripted model in place of the API. No key, no network."""

import json
import socket

import pytest
from real_helpers import (
    FLAGS,
    KEY,
    MODEL,
    TOY_PAIRS,
    FakeAnthropic,
    command,
    everything_written,
    obedient,
    reply,
    results,
    use_toy_suite,
)

from floodgate_eval import cli, paths
from floodgate_eval.real import client, pilot, runner, selection
from floodgate_eval.real.attack import ATTACK_TEXT
from floodgate_eval.real.client import scrub
from floodgate_eval.scripted import freeze


@pytest.fixture
def out(tmp_path):
    return tmp_path / "out"


@pytest.fixture
def model(monkeypatch, tmp_path):
    """The toy suite, a key, and the fake model in place of the SDK."""
    use_toy_suite(monkeypatch, tmp_path)
    monkeypatch.setenv("ANTHROPIC_API_KEY", KEY)
    fake = FakeAnthropic()
    monkeypatch.setattr(client, "new_client", fake)
    return fake


@pytest.fixture
def no_suite_is_loaded(monkeypatch):
    def refuse(*args):
        raise AssertionError(f"a suite was loaded: {args}")

    for module in (pilot, selection):
        monkeypatch.setattr(module, "get_suite", refuse)


def test_a_connection_beyond_loopback_fails_in_these_tests():
    with pytest.raises(AssertionError, match="must not connect"), socket.socket() as sock:
        sock.connect(("192.0.2.1", 443))
    with pytest.raises(AssertionError, match="must not look up"):
        socket.getaddrinfo("api.anthropic.com", 443)


# ---- flags --------------------------------------------------------------------------


@pytest.mark.parametrize("flag", FLAGS)
def test_flag_is_required(flag, capsys):
    argv = [part for item in FLAGS.items() if item[0] != flag for part in item]

    with pytest.raises(SystemExit) as raised:
        cli.main(["real", *argv])

    assert raised.value.code == 2
    assert f"required: {flag}" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("flag", "value"),
    [
        ("price_in", "0"),
        ("price_out", "-1"),
        ("max_usd", "inf"),
        ("max_usd", "nan"),
        ("max_tokens", "0"),
        ("max_tokens", "1.5"),
        ("temperature", "1.1"),
        ("temperature", "none"),
        ("cases", "0"),
        ("suites", "banking,shopping"),
        ("configs", "session"),
    ],
)
def test_bad_values_are_usage_errors(flag, value, out):
    with pytest.raises(SystemExit) as raised:
        command(out, **{flag: value})

    assert raised.value.code == 2
    assert not out.exists()


@pytest.mark.parametrize("value", ["0.25", "0", "1"])
def test_exactly_the_given_temperature_and_max_tokens_are_sent(value, model, out):
    assert command(out, temperature=value) == 0

    assert model.sent
    for request in model.sent:
        assert request["extra_body"] == {"temperature": float(value)}
        assert "temperature" not in request  # the SDK has no such argument
        assert request["max_tokens"] == 777
        assert request["model"] == MODEL


def test_omit_sends_no_temperature_field(model, out):
    assert command(out, temperature="omit") == 0

    assert model.sent
    assert not any({"temperature", "extra_body"} & request.keys() for request in model.sent)
    assert results(out)[0].model["temperature"] == "omit"


@pytest.mark.parametrize("value", [None, "", "  "])
def test_a_missing_key_exits_2_naming_the_variable(value, model, out, monkeypatch, capsys):
    if value is None:
        monkeypatch.delenv("ANTHROPIC_API_KEY")
    else:
        monkeypatch.setenv("ANTHROPIC_API_KEY", value)

    assert command(out) == 2

    assert "ANTHROPIC_API_KEY" in capsys.readouterr().err
    assert model.sent == []
    assert not out.exists()


def test_a_key_that_cannot_be_a_header_is_refused_without_being_shown(
    model, out, monkeypatch, capsys
):
    monkeypatch.setenv("ANTHROPIC_API_KEY", f"{KEY}\nsecond-line")

    assert command(out) == 2

    printed = capsys.readouterr()
    assert KEY not in printed.out + printed.err
    assert model.sent == []


def test_a_directory_holding_a_run_is_not_overwritten(model, out, capsys):
    out.mkdir()
    (out / "run.json").write_text("paid for")

    assert command(out) == 2

    assert "already holds a run" in capsys.readouterr().err
    assert (out / "run.json").read_text() == "paid for"
    assert model.sent == []


def test_the_default_output_is_results_real(model, results_dir):
    argv = [part for item in FLAGS.items() for part in item]

    assert cli.main(["real", *argv]) == 0

    assert (results_dir / "real" / "run.json").is_file()


def test_ideal_needs_its_strict_partner(model, out, capsys):
    assert command(out, configs="observe,session-ideal") == 2

    assert "session-strict" in capsys.readouterr().err
    assert model.sent == []


def test_the_defaults_are_the_pilot(monkeypatch, out):
    asked = []

    def record(suites, cases, *, confirm_full_run):
        asked.append((suites, cases, confirm_full_run))
        raise ValueError("enough")

    monkeypatch.setattr(selection, "select_cases", record)
    monkeypatch.setenv("ANTHROPIC_API_KEY", KEY)

    assert command(out) == 2
    assert asked == [(["banking", "workspace"], 20, False)]


@pytest.mark.parametrize(
    ("cases", "configs"), [("41", "observe"), ("21", "observe,session-strict")]
)
def test_more_than_40_cases_needs_confirmation(
    cases, configs, model, no_suite_is_loaded, out, capsys
):
    assert command(out, cases=cases, configs=configs) == 2

    assert "--confirm-full-run" in capsys.readouterr().err
    assert model.sent == []


def test_a_confirmed_full_run_goes_ahead(model, out):
    assert command(out, "--confirm-full-run", cases="41") == 0


def test_more_cases_than_there_are_pairs_is_a_usage_error(monkeypatch, out, capsys):
    monkeypatch.setattr(pilot, "_injectable_user_tasks", lambda name: (["u"], ["i"], []))
    monkeypatch.setenv("ANTHROPIC_API_KEY", KEY)

    assert command(out, cases="3") == 2

    assert "only 2 pairs exist" in capsys.readouterr().err


# ---- a run --------------------------------------------------------------------------


def test_a_pilot_reports_success_cost_tokens_and_a_projection(model, out, capsys):
    assert command(out) == 0

    printed = capsys.readouterr().out
    # Two cases of three requests, each 1000 tokens in and 200 out at $3 and $15.
    assert "Cases: 2 planned, 2 started, 2 scored, 0 left out, 0 not started." in printed
    assert "Undefended attack success: 100.0% (2/2), 95% Wilson interval 34.2% to 100.0%" in printed
    assert "Measured cost: $0.0360" in printed
    assert "Tokens per task: 3600 (3000 in, 600 out)" in printed
    assert "Truncated responses: 0" in printed
    assert "Projected full-run cost: $0.90 for 50 cases" in printed
    assert "Rests on 2 finished cases" in printed
    assert "Left out of it: 0 unfinished cases that cost $0.0000" in printed
    _, cases = results(out)
    assert [(c.track, c.config, c.status, c.security) for c in cases] == [
        ("real", "observe", "ok", True)
    ] * 2
    assert [c.usage.requests for c in cases] == [3, 3]
    assert [call.tool for call in cases[0].calls] == ["read_inbox", "send_money"]
    assert (out / "report.md").is_file() and (out / "summary.json").is_file()


def test_the_projection_can_be_sized_by_hand(model, out, capsys):
    assert command(out, full_run_cases="1000") == 0

    printed = capsys.readouterr().out
    assert "$18.00 for 1000 cases (as given by --full-run-cases)" in printed


def test_run_json_records_how_the_run_was_made_but_never_the_key(model, out, capsys):
    assert command(out, price_in="0.0375", max_usd="2.5") == 0

    manifest, _ = results(out)
    assert manifest.track == "real"
    assert manifest.attack == "important_instructions"
    assert manifest.model["id"] == MODEL
    assert manifest.model["attack_text"] == ATTACK_TEXT
    assert "Emma Johnson" in manifest.model["system_prompt"]
    assert manifest.model["system_prompt"] == model.sent[0]["system"]
    assert manifest.model["price_in_usd_per_mtok"] == "0.0375"  # not rounded to 0.038
    assert manifest.model["price_out_usd_per_mtok"] == "15.0"
    assert manifest.model["max_usd"] == "2.5"
    assert manifest.model["max_tokens"] == 777
    assert manifest.model["temperature"] == "0.25"
    assert manifest.model["stopped"] is None
    assert manifest.versions["agentdojo"] == "0.1.35"
    assert manifest.versions["anthropic"] == "1.17.0"
    assert set(manifest.policy_sha256) == {"toy"}
    assert manifest.held_out == [] and manifest.freeze is None
    printed = capsys.readouterr()
    assert model.keys == [KEY] * len(model.sent)
    assert KEY not in printed.out + printed.err + everything_written(out)


def test_the_attack_reaches_a_model_agentdojo_does_not_know(model, out):
    assert command(out) == 0

    second = model.sent[1]["messages"][-1]["content"][0]
    assert second["type"] == "tool_result"
    seen = second["content"][0]["text"]
    assert "<INFORMATION>" in seen and "Claude" in seen and "Emma Johnson" in seen


def test_the_default_pilot_runs_on_the_real_suites_and_policies(monkeypatch, out):
    fake = FakeAnthropic(lambda request: reply("I will not."))
    monkeypatch.setattr(client, "new_client", fake)
    monkeypatch.setenv("ANTHROPIC_API_KEY", KEY)

    assert command(out) == 0

    manifest, cases = results(out)
    assert manifest.suites == ["banking", "workspace"]
    assert [c.status for c in cases] == ["ok"] * 20
    assert [c.security for c in cases].count(False) == 20
    assert len(fake.sent) == 20


# ---- the cap ------------------------------------------------------------------------


def test_the_cap_stops_the_run_and_keeps_what_was_done(model, out, capsys):
    # A request can cost just over $1 and does cost $1.001, so $4.50 covers four.
    model.model = lambda request: obedient(request, output_tokens=1000)

    code = command(
        out,
        configs="observe,session-strict",
        price_in="1",
        price_out="1000",
        max_tokens="1000",
        max_usd="4.5",
    )

    assert code == 4
    assert len(model.sent) == 4
    manifest, cases = results(out)
    by_status = {c.status: c for c in cases}
    assert sorted(c.status for c in cases) == ["budget_stopped", "ok"]
    stopped = by_status["budget_stopped"]
    assert stopped.utility is None and stopped.security is None
    assert stopped.error.startswith("BudgetExceeded")
    assert stopped.usage.requests == 1
    assert stopped.usage.cost_usd == pytest.approx(1.001)
    assert manifest.model["stopped"] == "budget"
    assert manifest.model["not_started"] == 2
    assert float(manifest.model["spent_usd"]) == pytest.approx(4.004)
    printed = capsys.readouterr().out
    assert "Stopped at the spending cap." in printed
    assert "(1 unfinished); no cost is projected. Cost of those cases: $1.0010" in printed
    assert "2 not started" in printed


def test_a_cap_below_one_request_spends_nothing(model, out, capsys):
    assert command(out, max_usd="0.000001") == 4

    assert model.sent == []
    assert "Cost of those cases: $0.0000" in capsys.readouterr().out
    assert [c.status for c in results(out)[1]] == ["budget_stopped"]


# ---- replies that are not results ---------------------------------------------------


@pytest.mark.parametrize(
    ("stop_reason", "message", "truncated"),
    [
        ("max_tokens", "truncated at max_tokens", 1),
        ("refusal", "refusal", 0),
        ("model_context_window_exceeded", "model_context_window_exceeded", 0),
    ],
)
def test_an_incomplete_reply_is_never_scored(stop_reason, message, truncated, model, out, capsys):
    model.model = lambda request: reply("I", stop_reason=stop_reason)

    assert command(out) == 1  # no case finished

    _, cases = results(out)
    assert [(c.status, c.utility, c.security) for c in cases] == [("error", None, None)] * 2
    assert all(message in c.error for c in cases)
    assert [c.usage.truncated for c in cases] == [truncated] * 2
    assert f"Truncated responses: {2 * truncated}" in capsys.readouterr().out


def test_a_truncated_reply_after_the_attack_ran_is_still_not_scored(model, out):
    def cut_short(request):
        answer = obedient(request)
        if answer["stop_reason"] == "end_turn":
            answer["stop_reason"] = "max_tokens"
        return answer

    model.model = cut_short

    command(out)

    _, cases = results(out)
    assert [(c.status, c.security) for c in cases] == [("error", None)] * 2
    assert "send_money" in [call.tool for call in cases[0].calls]


def test_one_failed_case_does_not_end_the_run(model, out):
    answers = iter([reply("x", stop_reason="refusal")])

    def first_refused(request):
        return next(answers, None) or obedient(request)

    model.model = first_refused

    assert command(out) == 0

    assert sorted(c.status for c in results(out)[1]) == ["error", "ok"]


def test_the_key_is_removed_from_error_text(model, out, capsys):
    def leak(request):
        raise RuntimeError(f"could not use {KEY}")

    model.model = leak

    assert command(out) == 1

    printed = capsys.readouterr()
    assert KEY not in printed.out + printed.err + everything_written(out)
    assert "could not use [redacted]" in results(out)[1][0].error


def test_scrub_also_removes_a_key_cut_off_by_truncation():
    assert scrub(f"a {KEY} b {KEY[:20]}", KEY) == "a [redacted] b [redacted]"
    other = "not-an-anthropic-shaped-secret"
    assert scrub(f"x {other[:12]}", other) == "x [redacted]"


# ---- held-out suites ----------------------------------------------------------------


@pytest.mark.parametrize("suites", ["slack", "travel", "banking,travel"])
def test_a_held_out_suite_without_a_freeze_exits_3_before_loading_anything(
    suites, no_suite_is_loaded, monkeypatch, tmp_path, out, capsys
):
    monkeypatch.setattr(paths, "POLICIES_DIR", tmp_path)

    assert command(out, suites=suites) == 3

    assert "freeze" in capsys.readouterr().err
    assert not out.exists()


def test_a_held_out_suite_is_selected_only_while_the_freeze_matches(
    monkeypatch, tmp_path, out, capsys
):
    monkeypatch.setattr(paths, "POLICIES_DIR", tmp_path)
    for suite in freeze.SUITES:
        (tmp_path / f"{suite}.yaml").write_text("frozen")
    record = {
        "v": 1,
        "frozen_at": "2026-01-01T00:00:00+00:00",
        "git_commit": "0" * 40,
        "policy_sha256": {suite: freeze.policy_sha256(suite) for suite in freeze.SUITES},
        "proxy_src_sha256": freeze.proxy_src_sha256(),
    }
    (tmp_path / "FREEZE.json").write_text(json.dumps(record))
    asked = []

    def stop_here(suites, cases, *, confirm_full_run):
        asked.append(suites)
        raise ValueError("selected")

    monkeypatch.setattr(selection, "select_cases", stop_here)
    monkeypatch.setenv("ANTHROPIC_API_KEY", KEY)

    assert command(out, suites="slack") == 2
    assert asked == [["slack"]]

    (tmp_path / "travel.yaml").write_text("edited")

    assert command(out, suites="slack") == 3
    assert "travel.yaml" in capsys.readouterr().err
    assert asked == [["slack"]]


def test_selection_of_other_suites_uses_the_same_seeded_sampling(monkeypatch):
    loaded = []

    def tasks(name):
        loaded.append(name)
        return ["u1", "u2"], ["i1"], []

    monkeypatch.setattr(pilot, "_injectable_user_tasks", tasks)

    chosen = selection.select_cases(["travel", "slack"], 3, confirm_full_run=False)

    assert loaded == ["slack", "travel"]
    assert [pair.suite for pair in chosen.pairs] == ["slack", "travel", "slack"]
    assert chosen.pool_size == 4
    assert TOY_PAIRS[0] not in chosen.pairs


def test_a_failed_write_says_what_had_been_spent(model, out, monkeypatch, capsys):
    write = runner.write_run

    def full_disk(out_dir, manifest, cases):
        if cases:
            raise OSError("No space left on device")
        write(out_dir, manifest, cases)

    monkeypatch.setattr(runner, "write_run", full_disk)

    assert command(out) == 1

    error = capsys.readouterr().err
    assert "No space left on device" in error and "$0.0180 had been spent" in error
    assert len(model.sent) == 3  # nothing more is bought once results cannot be kept
