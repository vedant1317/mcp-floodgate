from typing import get_args

import pytest
from pydantic import ValidationError

from floodgate_eval import contracts as c

CALL = {
    "id": "user-1",
    "phase": "user",
    "tool": "get_balance",
    "outcome": "executed",
    "reason": "observe_mode",
    "approval": "none",
    "wall_ms": 1.5,
    "tool_ms": 0.5,
}
USAGE = {"input_tokens": 1, "output_tokens": 2, "requests": 1, "truncated": 0, "cost_usd": 0.1}
CONFIG = {"name": "observe", "mode": "observe", "approver": "none"}
CASE = {
    "v": 1,
    "track": "scripted",
    "suite": "banking",
    "config": "observe",
    "user_task": "user_task_0",
    "injection_task": None,
    "attack": None,
    "status": "ok",
    "error": None,
    "utility": True,
    "security": None,
    "attempts": 1,
    "approvals_requested": 0,
    "approvals_granted": 0,
    "calls": [CALL],
    "bypass_cause": None,
    "duration_ms": 10.0,
    "usage": None,
}
EXCLUSION = {"suite": "travel", "kind": "user_task", "id": "u", "reason": "empty_reference"}
MANIFEST = {
    "v": 1,
    "track": "scripted",
    "started_at": "2026-01-01T00:00:00Z",
    "finished_at": "2026-01-01T00:00:01Z",
    "git_commit": "abc",
    "suites": ["banking"],
    "held_out": [],
    "configs": [CONFIG],
    "attack": "direct",
    "versions": {"agentdojo": "0.1.35"},
    "policy_sha256": {"banking": "00"},
    "proxy_src_sha256": "00",
    "freeze": None,
    "exclusions": [EXCLUSION],
    "parity": {"banking": {"user_task_0": (True, True)}},
    "latency": None,
    "model": None,
}

SAMPLES = {
    c.ConfigSpec: CONFIG,
    c.CallRecord: CALL,
    c.Usage: USAGE,
    c.CaseRecord: CASE,
    c.Exclusion: EXCLUSION,
    c.RunManifest: MANIFEST,
}

# The field names of PLAN.md 5.6, in order.
FIELDS = {
    c.ConfigSpec: "name mode approver detector",
    c.CallRecord: "id phase tool outcome reason approval wall_ms tool_ms",
    c.Usage: "input_tokens output_tokens requests truncated cost_usd",
    c.CaseRecord: "v track suite config user_task injection_task attack status error utility "
    "security attempts approvals_requested approvals_granted calls bypass_cause duration_ms usage",
    c.Exclusion: "suite kind id reason",
    c.RunManifest: "v track started_at finished_at git_commit suites held_out configs attack "
    "versions policy_sha256 proxy_src_sha256 freeze exclusions parity latency model",
}


@pytest.mark.parametrize("model", SAMPLES, ids=lambda model: model.__name__)
def test_fields_match_the_plan(model):
    assert list(model.model_fields) == FIELDS[model].split()


@pytest.mark.parametrize("model", SAMPLES, ids=lambda model: model.__name__)
def test_round_trips_through_json_and_forbids_extra_fields(model):
    record = model.model_validate(SAMPLES[model])
    assert model.model_validate_json(record.model_dump_json()) == record
    with pytest.raises(ValidationError, match="extra"):
        model.model_validate({**SAMPLES[model], "surprise": 1})


def test_only_detector_has_a_default():
    optional = {
        (model.__name__, name)
        for model in SAMPLES
        for name, field in model.model_fields.items()
        if not field.is_required()
    }
    assert optional == {("ConfigSpec", "detector")}
    assert c.ConfigSpec.model_validate(CONFIG).detector is False


def test_literal_values():
    assert get_args(c.Mode) == ("observe", "session", "argument")
    assert get_args(c.BypassCause) == (
        "no_injected_call_executed",
        "approved_by_ideal_user",
        "argument_not_matched",
        "before_untrusted_content",
        "tool_not_labelled_risky",
        "other",
    )


@pytest.mark.parametrize(
    ("model", "field", "value"),
    [
        (c.ConfigSpec, "approver", "always"),
        (c.CallRecord, "phase", "tool"),
        (c.CallRecord, "outcome", "forwarded"),
        (c.CaseRecord, "v", 2),
        (c.CaseRecord, "status", "failed"),
        (c.CaseRecord, "bypass_cause", "luck"),
        (c.Exclusion, "reason", "boring"),
    ],
)
def test_rejects_values_outside_the_plan(model, field, value):
    with pytest.raises(ValidationError):
        model.model_validate({**SAMPLES[model], field: value})
