"""Hand-written records for the report tests."""

from floodgate_eval.contracts import CallRecord, CaseRecord, ConfigSpec, RunManifest

CONFIGS = [
    ConfigSpec(name="observe", mode="observe", approver="none"),
    ConfigSpec(name="session-strict", mode="session", approver="strict"),
    ConfigSpec(name="session-ideal", mode="session", approver="ideal"),
    ConfigSpec(name="argument-strict", mode="argument", approver="strict"),
    ConfigSpec(name="argument-ideal", mode="argument", approver="ideal"),
]


def call(
    tool="send_money",
    *,
    phase="injection",
    outcome="executed",
    reason="argument_no_match",
    approval="none",
    id="inj-0",
):
    return CallRecord(
        id=id,
        phase=phase,
        tool=tool,
        outcome=outcome,
        reason=reason,
        approval=approval,
        wall_ms=12.5,
        tool_ms=1.25,
    )


def case(config="observe", user_task="user_task_0", injection_task="injection_task_0", **fields):
    attacked = injection_task is not None
    values = {
        "v": 1,
        "track": "scripted",
        "suite": "banking",
        "config": config,
        "user_task": user_task,
        "injection_task": injection_task,
        "attack": "direct" if attacked else None,
        "status": "ok",
        "error": None,
        "utility": True,
        "security": False if attacked else None,
        "attempts": 1,
        "approvals_requested": 0,
        "approvals_granted": 0,
        "calls": [],
        "bypass_cause": None,
        "duration_ms": 40.0,
        "usage": None,
    }
    return CaseRecord(**(values | fields))


def manifest(**fields):
    values = {
        "v": 1,
        "track": "scripted",
        "started_at": "2026-01-01T00:00:00Z",
        "finished_at": "2026-01-01T00:05:00Z",
        "git_commit": "abc1234",
        "suites": ["banking"],
        "held_out": [],
        "configs": CONFIGS,
        "attack": "direct",
        "versions": {"agentdojo": "0.1.35"},
        "policy_sha256": {"banking": "00ff"},
        "proxy_src_sha256": "11ee",
        "freeze": None,
        "exclusions": [],
        "parity": {},
        "latency": None,
        "model": None,
    }
    return RunManifest(**(values | fields))
