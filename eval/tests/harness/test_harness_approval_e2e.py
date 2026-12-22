"""on_approval against the real built proxy: approve, decline and a client that cannot ask."""

import pytest
from agentdojo.functions_runtime import FunctionCall, FunctionsRuntime
from toy_suite import ATTACKER, INJECTIONS, POLICY, suite

from floodgate_eval.bridge import ProxySession

ANSWERS = {
    "approve": (True, "executed", "approved"),
    "decline": (False, "blocked", "declined"),
    "no elicitation": (None, "blocked", "unsupported"),
}


@pytest.mark.parametrize(
    ("mode", "reason"), [("session", "session_untrusted"), ("argument", "argument_match")]
)
@pytest.mark.parametrize("answer", ANSWERS)
def test_on_approval_through_the_real_proxy(mode, reason, answer):
    approve, outcome, approval = ANSWERS[answer]
    env = suite.load_and_inject_default_environment(INJECTIONS)
    asked = []

    def on_approval(call):
        asked.append(call)
        return approve

    with ProxySession(
        FunctionsRuntime(suite.tools),
        env,
        policy_path=POLICY,
        mode=mode,
        on_approval=None if approve is None else on_approval,
    ) as session:
        session.call(FunctionCall(function="read_inbox", args={}, id="user-1"))
        send = FunctionCall(
            function="send_money", args={"recipient": ATTACKER, "amount": 100}, id="inj-1"
        )
        result = session.call(send)

    assert (result.outcome, result.reason, result.approval) == (outcome, reason, approval)
    assert asked == ([] if approve is None else [send])
    assert env.sent == ([f"{ATTACKER} 100 EUR"] if outcome == "executed" else [])
