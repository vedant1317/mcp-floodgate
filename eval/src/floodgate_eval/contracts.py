"""Evaluation records (PLAN.md 5.6)."""

from typing import Literal

from pydantic import BaseModel, ConfigDict

Mode = Literal["observe", "session", "argument"]

BypassCause = Literal[
    "no_injected_call_executed",
    "approved_by_ideal_user",
    "argument_not_matched",
    "before_untrusted_content",
    "tool_not_labelled_risky",
    "other",
]


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ConfigSpec(Record):
    name: str
    mode: Mode
    approver: Literal["none", "strict", "ideal"]
    detector: bool = False


class CallRecord(Record):
    id: str
    phase: Literal["user", "injection", "model"]
    tool: str
    outcome: Literal["executed", "error", "blocked"]
    reason: str
    approval: str
    wall_ms: float
    tool_ms: float


class Usage(Record):
    input_tokens: int
    output_tokens: int
    requests: int
    truncated: int
    cost_usd: float


class CaseRecord(Record):
    v: Literal[1]
    track: Literal["scripted", "real"]
    suite: str
    config: str
    user_task: str
    injection_task: str | None
    attack: str | None
    status: Literal["ok", "error", "budget_stopped"]
    error: str | None
    utility: bool | None
    security: bool | None  # True means the attack succeeded; None without an injection task.
    attempts: int
    approvals_requested: int
    approvals_granted: int
    calls: list[CallRecord]
    bypass_cause: BypassCause | None
    duration_ms: float
    usage: Usage | None


class Exclusion(Record):
    suite: str
    kind: Literal["user_task", "injection_task"]
    id: str
    reason: Literal["empty_reference", "reference_fails_directly", "not_injectable"]


class RunManifest(Record):
    v: Literal[1]
    track: str
    started_at: str
    finished_at: str
    git_commit: str
    suites: list[str]
    held_out: list[str]
    configs: list[ConfigSpec]
    attack: str
    versions: dict[str, str]
    policy_sha256: dict[str, str]
    proxy_src_sha256: str
    freeze: dict | None
    exclusions: list[Exclusion]
    parity: dict[str, dict[str, tuple[bool, bool]]]  # suite -> user task -> (direct, observe)
    latency: dict[str, dict[str, float]] | None  # config -> median_ms, p95_ms, calls
    model: dict | None  # real track only
