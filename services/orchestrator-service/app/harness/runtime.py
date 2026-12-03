from __future__ import annotations

import asyncio
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .context import ContextBudget, compact_context
from .events import EventStore
from .reliability import IdempotencyStore, run_with_policy
from .state import HarnessState, TaskRoute, new_run_ids
from ..observability.tracing import start_trace


ROOT = Path(__file__).resolve().parents[5]
ORCHESTRATOR_APP = ROOT / "services" / "orchestrator-service" / "app"
if str(ORCHESTRATOR_APP) not in sys.path:
    sys.path.insert(0, str(ORCHESTRATOR_APP))


class HarnessRuntime:
    """Async boundary around the existing LangGraph business graphs.

    The runtime does not replace the V1 graph. It adds a stable run contract,
    route metadata, event replay, timeout/retry policy and human approval
    checkpoint around it.
    """

    def __init__(self) -> None:
        self.events = EventStore()
        self.idempotency = IdempotencyStore()
        self.runs: dict[str, dict[str, Any]] = {}
        self._review_graph = None
        self._review_config: dict[str, dict[str, str]] = {}

    @staticmethod
    def route(payload: dict[str, Any]) -> TaskRoute:
        requested = payload.get("task_type") or payload.get("route")
        if requested in {"direct", "knowledge", "search_verify", "multi_agent"}:
            task_type = requested
        elif payload.get("workflow_type") == "verification":
            task_type = "multi_agent"
        elif payload.get("use_search", True):
            task_type = "search_verify"
        else:
            task_type = "knowledge"
        tools = {
            "direct": [],
            "knowledge": ["hybrid_search"],
            "search_verify": ["web_search", "hybrid_search"],
            "multi_agent": ["web_search", "hybrid_search", "save_report"],
        }[task_type]
        return TaskRoute(task_type=task_type, required_tools=tools, reason="explicit route" if requested else "payload policy")

    async def create(self, payload: dict[str, Any]) -> dict[str, Any]:
        run_id, trace_id = new_run_ids()
        route = self.route(payload)
        self.runs[run_id] = {
            "run_id": run_id,
            "trace_id": trace_id,
            "status": "queued",
            "route": route.model_dump(),
            "payload": payload,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "result": None,
        }
        asyncio.create_task(self._execute(run_id))
        await self.events.append(run_id, "run.started", {"route": route.model_dump()})
        return self.snapshot(run_id)

    async def _execute(self, run_id: str) -> None:
        record = self.runs[run_id]
        payload = record["payload"]
        route = TaskRoute.model_validate(record["route"])
        record["status"] = "running"
        trace = start_trace(record["run_id"], record["trace_id"], task_type=route.task_type)
        try:
            await self.events.append(run_id, "planning.completed", {"route": route.model_dump()}, node="router")
            if bool(payload.get("require_human_review")):
                await self._start_review(run_id, payload)
                return
            with trace.span("context", kind="chain"):
                context = compact_context(
                    system="MindVision Agent Harness",
                    working=str(payload.get("query") or payload.get("user_query") or ""),
                    evidence=payload.get("evidence") or [],
                    budget=ContextBudget(max_chars=int(payload.get("context_max_chars") or 12000)),
                )
            record["context"] = context
            await self.events.append(run_id, "node.started", {"route": route.task_type}, node="runtime")
            if route.task_type == "direct":
                result = {
                    "status": "completed",
                    "summary": str(payload.get("query") or payload.get("user_query") or ""),
                    "route_history": ["router", "direct"],
                    "tool_history": [],
                    "context": context,
                }
            else:
                result, attempts, latency = await run_with_policy(
                    lambda: asyncio.to_thread(self._run_existing_graph, payload),
                    timeout_seconds=float(payload.get("timeout_seconds") or 120),
                    attempts=int(payload.get("max_attempts") or 1),
                )
                record["attempts"] = attempts
                record["latency_ms"] = latency
            record["result"] = result
            record["trace"] = trace.spans
            record["status"] = str(result.get("status") or "completed")
            await self.events.append(run_id, "node.finished", {"status": record["status"]}, node="runtime")
            await self.events.append(run_id, "run.completed", {"status": record["status"], "trace_id": record["trace_id"]})
        except asyncio.CancelledError:
            record["status"] = "cancelled"
            await self.events.append(run_id, "run.failed", {"error_type": "cancelled"})
            raise
        except Exception as exc:
            record["status"] = "failed"
            record["result"] = {"status": "failed", "error_type": type(exc).__name__, "error": str(exc)}
            await self.events.append(run_id, "run.failed", {"error_type": type(exc).__name__, "message": str(exc)})

    @staticmethod
    def _run_existing_graph(payload: dict[str, Any]) -> dict[str, Any]:
        from agent_collaboration import AgentCollaborationOrchestrator

        return AgentCollaborationOrchestrator().run(payload, contents=payload.get("contents") or [], risks=payload.get("risks") or [], reports=payload.get("reports") or [])

    def _build_review_graph(self):
        if self._review_graph is not None:
            return self._review_graph
        from langgraph.checkpoint.memory import InMemorySaver
        from langgraph.graph import END, START, StateGraph
        from langgraph.types import interrupt

        def review(state: HarnessState):
            decision = interrupt({"type": "human_review", "message": "Approve this run to continue.", "run_id": state["run_id"]})
            return {"status": "approved", "messages": [{"role": "human", "content": decision}]}

        def finish(state: HarnessState):
            return {"status": "completed", "messages": [{"role": "system", "content": "Human review completed."}]}

        builder = StateGraph(HarnessState)
        builder.add_node("review", review)
        builder.add_node("finish", finish)
        builder.add_edge(START, "review")
        builder.add_edge("review", "finish")
        builder.add_edge("finish", END)
        self._review_graph = builder.compile(checkpointer=InMemorySaver())
        return self._review_graph

    async def _start_review(self, run_id: str, payload: dict[str, Any]) -> None:
        graph = self._build_review_graph()
        config = {"configurable": {"thread_id": run_id}}
        self._review_config[run_id] = config
        result = await asyncio.to_thread(graph.invoke, {"run_id": run_id, "user_query": str(payload.get("query") or "")}, config)
        record = self.runs[run_id]
        if "__interrupt__" in result:
            record["status"] = "interrupted"
            record["interrupt"] = [item.value for item in result["__interrupt__"]]
            await self.events.append(run_id, "run.interrupted", {"interrupt": record["interrupt"]})

    async def resume(self, run_id: str, decision: Any) -> dict[str, Any]:
        record = self.runs.get(run_id)
        if not record:
            raise KeyError(run_id)
        if record.get("status") != "interrupted":
            raise ValueError("run is not waiting for human review")
        from langgraph.types import Command

        result = await asyncio.to_thread(self._review_graph.invoke, Command(resume=decision), self._review_config[run_id])
        record["result"] = result
        record["status"] = "completed"
        await self.events.append(run_id, "run.completed", {"status": "completed", "resumed": True})
        return self.snapshot(run_id)

    def snapshot(self, run_id: str) -> dict[str, Any]:
        if run_id not in self.runs:
            raise KeyError(run_id)
        return dict(self.runs[run_id])

