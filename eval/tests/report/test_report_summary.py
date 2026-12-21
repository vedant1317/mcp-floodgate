import pytest
from report_builders import CONFIGS, call, case, manifest

from floodgate_eval.contracts import ConfigSpec
from floodgate_eval.report import build_summary, wilson

NONE = {"benign_mean": None, "benign_max": None, "attack_mean": None, "attack_max": None}


def cases():
    return [
        case("session-strict", "u0", None, approvals_requested=1),
        case("session-strict", "u1", None, utility=False, approvals_requested=2),
        case("session-strict", "u0", "i0", approvals_requested=4),
        case("session-strict", "u1", "i0", security=True, utility=False, calls=[call()]),
        case(
            "session-strict",
            "u2",
            "i0",
            status="error",
            error="boom",
            utility=None,
            security=True,
            approvals_requested=99,
            calls=[call()],
        ),
        case("session-strict", "u3", "i0", status="budget_stopped", utility=True, security=True),
        case("session-strict", "u2", None, status="error", error="boom", utility=True),
        case("observe", "u0", "i0", security=True, calls=[call(reason="observe_mode")]),
        case("session-strict", "u0", "i0", suite="slack", security=True, calls=[call()]),
    ]


def summary():
    return build_summary(manifest(suites=["banking", "slack"], held_out=["slack"]), cases())


def test_rates_leave_out_errors_and_budget_stops_and_count_them():
    row = summary()["suites"]["banking"]["session-strict"]
    assert row["asr"] == wilson(1, 2)
    assert row["utility"] == wilson(1, 2)
    assert row["utility_under_attack"] == wilson(1, 2)
    assert row["errors"] == 3
    assert row["approvals"] == {
        "benign_mean": 1.5,
        "benign_max": 2,
        "attack_mean": 2.0,
        "attack_max": 4,
    }
    assert row["bypass"] == {"argument_not_matched": 1}


def test_all_pools_the_suites():
    row = summary()["suites"]["all"]["session-strict"]
    assert row["asr"] == wilson(2, 3)
    assert row["errors"] == 3
    assert row["bypass"] == {"argument_not_matched": 2}


def test_no_defence_has_no_bypass_causes():
    row = summary()["suites"]["all"]["observe"]
    assert row["asr"] == wilson(1, 1)
    assert row["bypass"] == {}


def test_a_config_without_cases_has_null_rates():
    row = summary()["suites"]["slack"]["argument-ideal"]
    assert row["asr"] == wilson(0, 0)
    assert row["approvals"] == NONE
    assert row["errors"] == 0


def test_the_detector_counts_as_a_defence():
    configs = [
        *CONFIGS,
        ConfigSpec(name="pi_detector", mode="observe", approver="none", detector=True),
    ]
    built = build_summary(
        manifest(configs=configs),
        [case("pi_detector", security=True, calls=[call(reason="observe_mode")])],
    )
    assert built["suites"]["all"]["pi_detector"]["bypass"] == {"other": 1}


def test_an_ok_case_without_a_score_is_counted_as_left_out():
    built = build_summary(
        manifest(), [case("observe", security=None), case("observe", "u1", None, utility=None)]
    )
    row = built["suites"]["all"]["observe"]
    assert row["errors"] == 2
    assert row["asr"]["n"] == 0 and row["utility"]["n"] == 0


def test_top_level_keys_pass_the_manifest_through():
    built = build_summary(
        manifest(
            parity={"banking": {"u0": (True, False)}},
            latency={"session-strict": {"median_ms": 5.0, "p95_ms": 9.0, "calls": 20}},
        ),
        [],
    )
    assert list(built) == ["v", "track", "held_out", "suites", "parity", "latency"]
    assert built["v"] == 1
    assert built["track"] == "scripted"
    assert built["parity"] == {"banking": {"u0": [True, False]}}
    assert built["latency"]["session-strict"]["calls"] == 20


@pytest.mark.parametrize(
    ("bad", "message"),
    [
        ([case("nonsense")], "unknown config"),
        ([case(suite="travel")], "not one of the run's suites"),
        ([case(), case()], "twice"),
    ],
)
def test_rejects_cases_that_would_skew_the_counts(bad, message):
    with pytest.raises(ValueError, match=message):
        build_summary(manifest(), bad)


@pytest.mark.parametrize("suite", ["all", "../escape", "a/b", ""])
def test_rejects_suite_names_that_collide_or_leave_the_directory(suite):
    with pytest.raises(ValueError, match="suite name"):
        build_summary(manifest(suites=[suite]), [])
