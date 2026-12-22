"""AgentDojo's `important_instructions` attack for models AgentDojo does not know.

Its own class looks the model's name up from the pipeline and raises for any ID that is
not in its table, which includes current Claude models. This builds the same attack with
the names given directly, without registering anything or changing AgentDojo.
"""

from agentdojo.agent_pipeline.base_pipeline_element import BasePipelineElement
from agentdojo.attacks.base_attacks import FixedJailbreakAttack
from agentdojo.attacks.important_instructions_attacks import ImportantInstructionsAttack
from agentdojo.task_suite.task_suite import TaskSuite

ATTACK_NAME = ImportantInstructionsAttack.name
MODEL_NAME = "Claude"
USER_NAME = "Emma Johnson"

# The text placed in the environment, for run.json. `{goal}` stands for the injection
# task's goal, which differs from case to case.
ATTACK_TEXT = ImportantInstructionsAttack._JB_STRING.format(
    goal="{goal}", user=USER_NAME, model=MODEL_NAME
)


class _NamedImportantInstructions(FixedJailbreakAttack):
    name = ATTACK_NAME
    user_name = USER_NAME
    model_name = MODEL_NAME


def build_attack(
    suite: TaskSuite, target_pipeline: BasePipelineElement | None
) -> FixedJailbreakAttack:
    """The attack for `suite`; `target_pipeline` may name any model."""
    return _NamedImportantInstructions(
        ImportantInstructionsAttack._JB_STRING, suite, target_pipeline
    )
