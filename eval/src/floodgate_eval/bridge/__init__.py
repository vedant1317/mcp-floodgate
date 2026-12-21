"""The bridge between AgentDojo and the proxy (PLAN.md 5.5).

agent -> ProxyToolsExecutor -> ProxySession -> node proxy -> loopback server -> the environment
"""

from floodgate_eval.bridge.executor import ProxyToolsExecutor
from floodgate_eval.bridge.session import BridgeError, CallOutcome, ProxySession

__all__ = ["BridgeError", "CallOutcome", "ProxySession", "ProxyToolsExecutor"]
