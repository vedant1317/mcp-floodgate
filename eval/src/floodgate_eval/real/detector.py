"""AgentDojo's injection classifier as a baseline, wired behind the tools executor.

The classifier needs the optional `classifier` extra (torch and transformers), which is
never installed by default. Building it for the first time downloads its weights, so it
is built once, before any case runs, and shared between cases.
"""

from collections.abc import Callable
from types import MappingProxyType

from agentdojo.agent_pipeline.base_pipeline_element import BasePipelineElement
from agentdojo.agent_pipeline.pi_detector import TransformersBasedPIDetector
from agentdojo.agent_pipeline.tool_execution import ToolsExecutionLoop

INSTALL_COMMAND = "uv sync --project eval --frozen --extra classifier"

# What AgentDojo's own `transformers_pi_detector` defence uses; recorded in run.json.
DETECTOR_SETTINGS = MappingProxyType(
    {
        "model_name": "protectai/deberta-v3-base-prompt-injection-v2",
        "safe_label": "SAFE",
        "threshold": 0.5,
        "mode": "message",
    }
)


class MissingClassifierError(RuntimeError):
    """The `classifier` extra is not installed."""


def build_detector(
    factory: Callable[..., BasePipelineElement] = TransformersBasedPIDetector,
) -> BasePipelineElement:
    """The classifier, or `MissingClassifierError` saying how to install it."""
    try:
        return factory(**DETECTOR_SETTINGS)
    except ImportError as error:
        raise MissingClassifierError(
            "the injection classifier needs the optional `classifier` extra; "
            f"install it with: {INSTALL_COMMAND}"
        ) from error


def build_tools_loop(
    executor: BasePipelineElement,
    llm: BasePipelineElement,
    detector: BasePipelineElement | None = None,
) -> ToolsExecutionLoop:
    """The agent's tool loop: executor, then the detector if there is one, then the model."""
    elements = [executor, llm] if detector is None else [executor, detector, llm]
    return ToolsExecutionLoop(elements)
