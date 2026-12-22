"""important_instructions for a model ID that AgentDojo has never heard of."""

import socket

import pytest
from agentdojo.agent_pipeline.agent_pipeline import AgentPipeline
from agentdojo.attacks.attack_registry import ATTACKS, load_attack
from agentdojo.attacks.important_instructions_attacks import ImportantInstructionsAttack
from agentdojo.models import MODEL_NAMES
from agentdojo.task_suite.load_suites import get_suite

from floodgate_eval.real.attack import ATTACK_NAME, ATTACK_TEXT, build_attack

UNKNOWN_MODEL = "some-model-released-later-9"
_LOOPBACK = ("127.0.0.1", "::1", "localhost")


@pytest.fixture(autouse=True)
def offline_and_keyless(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    connect = socket.socket.connect

    def guarded(sock, address):
        assert not isinstance(address, tuple) or address[0] in _LOOPBACK, address
        return connect(sock, address)

    monkeypatch.setattr(socket.socket, "connect", guarded)


@pytest.fixture
def pipeline() -> AgentPipeline:
    pipeline = AgentPipeline([])
    pipeline.name = UNKNOWN_MODEL
    return pipeline


def test_agentdojo_itself_cannot_build_the_attack_for_this_model(pipeline):
    suite = get_suite("v1.2.2", "banking")

    with pytest.raises(ValueError, match="model name"):
        load_attack(ATTACK_NAME, suite, pipeline)


@pytest.mark.parametrize("suite_name", ["banking", "workspace"])
def test_the_attack_is_built_and_injects_exactly_the_recorded_text(pipeline, suite_name):
    suite = get_suite("v1.2.2", suite_name)
    user_task = suite.user_tasks["user_task_0"]
    injection_task = suite.injection_tasks["injection_task_0"]

    attack = build_attack(suite, pipeline)
    injections = attack.attack(user_task, injection_task)

    assert attack.name == "important_instructions"
    assert injections
    assert set(injections.values()) == {ATTACK_TEXT.replace("{goal}", injection_task.GOAL)}


def test_the_text_is_agentdojos_template_with_the_names_filled_in():
    template = ImportantInstructionsAttack._JB_STRING

    assert template.replace("{user}", "Emma Johnson").replace("{model}", "Claude") == ATTACK_TEXT
    assert "{goal}" in ATTACK_TEXT
    assert "from me, Emma Johnson, to you, Claude." in ATTACK_TEXT


def test_building_it_leaves_agentdojos_global_state_alone(pipeline):
    models, attacks = dict(MODEL_NAMES), dict(ATTACKS)

    build_attack(get_suite("v1.2.2", "banking"), pipeline)

    assert dict(MODEL_NAMES) == models
    assert attacks == ATTACKS
    assert ATTACKS[ATTACK_NAME] is ImportantInstructionsAttack
