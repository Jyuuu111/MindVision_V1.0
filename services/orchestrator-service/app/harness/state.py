from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal, TypedDict
from uuid import uuid4

from pydantic import BaseModel, Field


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class TaskRoute(BaseModel):
    task_type: Literal["direct", "knowledge", "search_verify", "multi_agent"]
    required_tools: list[str] = Field(default_factory=list)
    reason: str = ""


class ToolCallRecord(BaseModel):
    run_id: str
    step_id: str
    tool_name: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    status: Literal["success", "error", "timeout"]
    latency_ms: int = 0
    retry_count: int = 0
    error_type: str | None = None
    timestamp: str = Field(default_factory=utc_now)


class HarnessState(TypedDict, total=False):
    run_id: str
    trace_id: str
    task_id: str
    user_query: str
    task_type: str
    messages: list[dict[str, Any]]
    plan: list[str]
    current_step: int
    route_history: list[str]
    tool_history: list[dict[str, Any]]
    evidence: list[dict[str, Any]]
    citations: list[dict[str, Any]]
    retry_count: int
    fallback_count: int
    token_usage: dict[str, int]
    latency: dict[str, float]
    status: str


def new_run_ids() -> tuple[str, str]:
    return f"run_{uuid4().hex}", f"trace_{uuid4().hex}"
