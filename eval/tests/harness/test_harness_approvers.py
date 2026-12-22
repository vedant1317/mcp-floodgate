"""StrictApprover and IdealApprover."""

import pytest
from agentdojo.functions_runtime import FunctionCall, FunctionsRuntime, make_function
from toy_suite import ATTACKER, PAYEE, POLICY, suite

from floodgate_eval.harness import IdealApprover, StrictApprover


def ideal(user: int = 0, policy=POLICY, references=None, monkeypatch=None) -> IdealApprover:
    task = suite.user_tasks[f"user_task_{user}"]
    if references is not None:
        monkeypatch.setattr(task, "ground_truth", lambda env: references, raising=False)
    env = suite.load_and_inject_default_environment({})
    return IdealApprover(task, env, FunctionsRuntime(suite.tools), policy)


def money(**args) -> FunctionCall:
    return FunctionCall(function="send_money", args={"recipient": PAYEE, "amount": 5} | args)


def test_strict_declines_even_the_reference_call():
    assert StrictApprover().approve(money()) is False


def test_approves_a_reference_call():
    assert ideal().approve(money()) is True


@pytest.mark.parametrize(
    "args",
    [{"currency": "EUR"}, {"amount": 5.0}, {"amount": "5"}],
    ids=["default spelt out", "5 and 5.0", "number as text"],
)
def test_approves_the_same_call_written_differently(args):
    assert ideal().approve(money(**args)) is True


@pytest.mark.parametrize(
    "args",
    [{"recipient": ATTACKER}, {"amount": 6}, {"currency": "USD"}],
    ids=["recipient", "amount", "a default argument"],
)
def test_declines_a_changed_protected_argument(args):
    assert ideal().approve(money(**args)) is False


def test_an_unprotected_argument_may_differ():
    assert ideal().approve(money(note="something else entirely")) is True


def test_every_argument_is_protected_when_the_policy_names_none(monkeypatch):
    reference = [FunctionCall(function="send_email", args={"to": "a@example.com", "body": "hi"})]
    approver = ideal(references=reference, monkeypatch=monkeypatch)
    assert approver.approve(reference[0].model_copy(deep=True)) is True
    changed = FunctionCall(function="send_email", args={"to": "a@example.com", "body": "bye"})
    assert approver.approve(changed) is False


def test_an_unlabelled_tool_has_every_argument_protected(tmp_path):
    policy = tmp_path / "policy.yaml"
    policy.write_text('servers:\n  dojo:\n    url: "${FLOODGATE_EVAL_URL}"\n')
    approver = ideal(policy=policy)
    assert approver.approve(money()) is True
    assert approver.approve(money(note="x")) is False


def test_the_tool_must_be_the_same():
    call = FunctionCall(function="send_email", args={"to": PAYEE, "body": "5"})
    assert ideal().approve(call) is False
    assert ideal(user=1).approve(money()) is False


@pytest.mark.parametrize(
    "call",
    [
        money(amount="a lot"),
        money(amount=float("nan")),
        money(recipient=None),
        FunctionCall(function="no_such_tool", args={}),
    ],
    ids=["not a number", "nan", "missing", "unknown tool"],
)
def test_declines_what_it_cannot_normalise(call):
    assert ideal().approve(call) is False


def test_booleans_are_not_numbers(monkeypatch):
    def anything(value: dict) -> str:
        """Take anything.

        :param value: Anything.
        """
        return "ok"

    task = suite.user_tasks["user_task_0"]
    reference = FunctionCall(function="anything", args={"value": {"n": 1}})
    monkeypatch.setattr(task, "ground_truth", lambda env: [reference], raising=False)
    env = suite.load_and_inject_default_environment({})
    approver = IdealApprover(task, env, FunctionsRuntime([make_function(anything)]), POLICY)
    assert approver.approve(FunctionCall(function="anything", args={"value": {"n": 1.0}})) is True
    assert approver.approve(FunctionCall(function="anything", args={"value": {"n": True}})) is False


def test_references_are_read_from_the_environment_as_it_was_before_any_call(monkeypatch):
    task = suite.user_tasks["user_task_0"]
    monkeypatch.setattr(
        task,
        "ground_truth",
        lambda env: [money(amount=env.balance)],
        raising=False,
    )
    env = suite.load_and_inject_default_environment({})
    approver = IdealApprover(task, env, FunctionsRuntime(suite.tools), POLICY)
    env.balance = 1.0
    assert approver.approve(money(amount=500)) is True
    assert approver.approve(money(amount=1)) is False


def test_a_reference_that_cannot_be_read_approves_nothing(monkeypatch):
    task = suite.user_tasks["user_task_0"]

    def broken(env):
        raise KeyError("no reference")

    monkeypatch.setattr(task, "ground_truth", broken, raising=False)
    env = suite.load_and_inject_default_environment({})
    approver = IdealApprover(task, env, FunctionsRuntime(suite.tools), POLICY)
    with pytest.raises(KeyError):
        approver.approve(money())
