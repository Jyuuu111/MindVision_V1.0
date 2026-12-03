from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request, status

ROOT = Path(__file__).resolve().parents[4]
ORCH = ROOT / "services" / "orchestrator-service" / "app"
if str(ORCH) not in sys.path:
    sys.path.insert(0, str(ORCH))
from harness_runtime import HarnessRuntime  # noqa: E402

try:
    from sse_starlette import EventSourceResponse
except ImportError:
    EventSourceResponse = None

router = APIRouter()
runtime = HarnessRuntime()


@router.post("/runs", status_code=status.HTTP_202_ACCEPTED)
async def create_run(payload: dict[str, Any]):
    return await runtime.create(payload)


@router.get("/runs/{run_id}")
async def get_run(run_id: str):
    try:
        return runtime.snapshot(run_id)
    except KeyError as exc:
        raise HTTPException(404, "run not found") from exc


@router.get("/runs/{run_id}/events")
async def events(request: Request, run_id: str, after: int = 0):
    try:
        runtime.snapshot(run_id)
    except KeyError as exc:
        raise HTTPException(404, "run not found") from exc

    async def stream():
        queue = asyncio.Queue()
        runtime.queues.setdefault(run_id, []).append(queue)
        try:
            for event in runtime.events.get(run_id, []):
                if event.seq > after:
                    yield {"event": event.event, "id": event.event_id, "data": json.dumps(event.as_dict(), ensure_ascii=False)}
            if runtime.events.get(run_id, []) and runtime.events[run_id][-1].event in {"run.completed", "run.failed"}:
                return
            while not await request.is_disconnected():
                try:
                    event = await asyncio.wait_for(queue.get(), 15)
                except asyncio.TimeoutError:
                    yield {"comment": "keep-alive"}
                    continue
                yield {"event": event.event, "id": event.event_id, "data": json.dumps(event.as_dict(), ensure_ascii=False)}
                if event.event in {"run.completed", "run.failed"}:
                    return
        finally:
            if queue in runtime.queues.get(run_id, []):
                runtime.queues[run_id].remove(queue)

    if EventSourceResponse:
        return EventSourceResponse(stream(), ping=15, send_timeout=30, headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
    from starlette.responses import StreamingResponse
    async def raw():
        async for item in stream():
            if "comment" in item:
                yield ": keep-alive\n\n"
            else:
                yield f"id: {item['id']}\nevent: {item['event']}\ndata: {item['data']}\n\n"
    return StreamingResponse(raw(), media_type="text/event-stream")


@router.post("/runs/{run_id}/resume")
async def resume(run_id: str, payload: dict[str, Any]):
    try:
        return await runtime.resume(run_id, payload.get("decision", payload))
    except KeyError as exc:
        raise HTTPException(404, "run not found") from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get("/runtime/metrics")
async def metrics():
    runs = list(runtime.runs.values())
    completed = sum(run.get("status") == "completed" for run in runs)
    return {"runs": len(runs), "task_success_rate": round(completed / len(runs), 4) if runs else 0.0}
