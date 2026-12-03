"""MindVision V2 Agent Harness.

The harness is deliberately thin: LangGraph remains responsible for graph
execution while this package owns the run contract, context budget, events and
reliability policy that are shared by every graph.
"""

from .runtime import HarnessRuntime

__all__ = ["HarnessRuntime"]
