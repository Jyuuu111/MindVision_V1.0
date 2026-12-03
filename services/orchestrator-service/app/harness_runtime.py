"""Standalone import-safe V2 harness runtime used by the V2 gateway."""
from __future__ import annotations

import asyncio
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, Field
from tenacity import AsyncRetrying, retry_if_exception_type, stop_after_attempt, wait_random_exponential

ORCHESTRATOR_APP = Path(__file__).resolve().parent
if str(ORCHESTRATOR_APP) not in sys.path:
    sys.path.insert(0, str(ORCHESTRATOR_APP))


class TaskRoute(BaseModel):
    task_type: str
    required_tools: list[str] = Field(default_factory=list)
    reason: str = ""


class Event:
    def __init__(self, run_id: str, seq: int, name: str, payload: dict[str, Any] | None = None, node: str | None = None):
        self.run_id, self.seq, self.event = run_id, seq, name
        self.event_id = f"evt_{run_id}_{seq}"
        self.payload, self.node = payload or {}, node
        self.timestamp = datetime.now(timezone.utc).isoformat(timespec="milliseconds")

    def as_dict(self):
        return {"event_id": self.event_id, "run_id": self.run_id, "seq": self.seq, "event": self.event, "node": self.node, "payload": self.payload, "timestamp": self.timestamp}


class HarnessRuntime:
    def __init__(self):
        self.runs: dict[str, dict[str, Any]] = {}
        self.events: dict[str, list[Event]] = {}
        self.queues: dict[str, list[asyncio.Queue]] = {}
        self.lock = asyncio.Lock()

    @staticmethod
    def route(payload: dict[str, Any]) -> TaskRoute:
        requested = payload.get("task_type") or payload.get("route")
        kind = requested if requested in {"direct", "knowledge", "search_verify", "multi_agent"} else ("multi_agent" if payload.get("workflow_type") == "verification" else ("search_verify" if payload.get("use_search", True) else "knowledge"))
        tools = {"direct": [], "knowledge": ["hybrid_search"], "search_verify": ["web_search", "hybrid_search"], "multi_agent": ["web_search", "hybrid_search", "save_report"]}[kind]
        return TaskRoute(task_type=kind, required_tools=tools, reason="explicit route" if requested else "payload policy")

    async def emit(self, run_id: str, name: str, payload=None, node=None):
        async with self.lock:
            event = Event(run_id, len(self.events.setdefault(run_id, [])) + 1, name, payload, node)
            self.events[run_id].append(event)
            for queue in self.queues.get(run_id, []):
                queue.put_nowait(event)
            return event

    async def create(self, payload: dict[str, Any]) -> dict[str, Any]:
        run_id, trace_id = f"run_{uuid4().hex}", f"trace_{uuid4().hex}"
        route = self.route(payload)
        self.runs[run_id] = {"run_id": run_id, "trace_id": trace_id, "status": "queued", "route": route.model_dump(), "payload": payload, "created_at": datetime.now(timezone.utc).isoformat(), "result": None}
        asyncio.create_task(self.execute(run_id))
        await self.emit(run_id, "run.started", {"route": route.model_dump()})
        return self.snapshot(run_id)

    async def execute(self, run_id: str):
        record = self.runs[run_id]
        route = TaskRoute.model_validate(record["route"])
        record["status"] = "running"
        await self.emit(run_id, "planning.completed", {"route": route.model_dump()}, "router")
        try:
            if record["payload"].get("require_human_review"):
                record["status"] = "interrupted"
                record["interrupt"] = [{"type": "human_review", "message": "Approve this run to continue.", "run_id": run_id}]
                await self.emit(run_id, "run.interrupted", {"interrupt": record["interrupt"]})
                return
            await self.emit(run_id, "node.started", {"route": route.task_type}, "runtime")
            if route.task_type == "direct":
                result = {"status": "completed", "summary": record["payload"].get("query", ""), "route_history": ["router", "direct"], "tool_history": []}
            else:
                async def invoke():
                    from agent_collaboration import AgentCollaborationOrchestrator
                    return await asyncio.to_thread(AgentCollaborationOrchestrator().run, record["payload"], record["payload"].get("contents", []), record["payload"].get("risks", []), record["payload"].get("reports", []))
                started = asyncio.get_running_loop().time()
                async for attempt in AsyncRetrying(stop=stop_after_attempt(int(record["payload"].get("max_attempts") or 1)), wait=wait_random_exponential(multiplier=0.1, max=2), retry=retry_if_exception_type((TimeoutError, asyncio.TimeoutError)), reraise=True):
                    with attempt:
                        result = await asyncio.wait_for(invoke(), timeout=float(record["payload"].get("timeout_seconds") or 120))
                        record["latency_ms"] = round((asyncio.get_running_loop().time() - started) * 1000, 3)
            record["result"], record["status"] = result, str(result.get("status") or "completed")
            await self.emit(run_id, "node.finished", {"status": record["status"]}, "runtime")
            await self.emit(run_id, "run.completed", {"status": record["status"], "trace_id": record["trace_id"]})
        except Exception as exc:
            record["status"] = "failed"
            record["result"] = {"status": "failed", "error_type": type(exc).__name__, "error": str(exc)}
            await self.emit(run_id, "run.failed", record["result"])

    async def resume(self, run_id: str, decision: Any):
        record = self.runs.get(run_id)
        if not record:
            raise KeyError(run_id)
        if record.get("status") != "interrupted":
            raise ValueError("run is not waiting for human review")
        record["status"] = "completed"
        record["result"] = {"status": "completed", "human_decision": decision}
        await self.emit(run_id, "run.completed", {"status": "completed", "resumed": True})
        return self.snapshot(run_id)

    def snapshot(self, run_id: str):
        if run_id not in self.runs:
            raise KeyError(run_id)
        return dict(self.runs[run_id])
