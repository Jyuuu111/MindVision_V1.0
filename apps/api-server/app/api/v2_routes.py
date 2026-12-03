from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request, status

ROOT = Path(__file__).resolve().parents[4]
ORCHESTRATOR_APP = ROOT / "services" / "orchestrator-service" / "app"
if str(ORCHESTRATOR_APP) not in sys.path:
    sys.path.insert(0, str(ORCHESTRATOR_APP))

from harness.runtime import HarnessRuntime  # noqa: E402

try:
    from sse_starlette import EventSourceResponse
except ImportError:  # pragma: no cover - only used before dependency installation
    EventSourceResponse = None


router = APIRouter()
runtime = HarnessRuntime()


def _event_data(item) -> dict[str, Any]:
    return {
        "event": item.event,
        "id": item.event_id,
        "data": json.dumps(item.as_dict(), ensure_ascii=False),
    }


@router.post("/runs", status_code=status.HTTP_202_ACCEPTED)
async def create_v2_run(payload: dict[str, Any]) -> dict[str, Any]:
    return await runtime.create(payload)


@router.get("/runs/{run_id}")
async def get_v2_run(run_id: str) -> dict[str, Any]:
    try:
        return runtime.snapshot(run_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="run not found") from exc


@router.get("/runs/{run_id}/events")
async def stream_v2_events(request: Request, run_id: str, after: int = 0):
    try:
        runtime.snapshot(run_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="run not found") from exc

    async def generator():
        queue, existing = await runtime.events.subscribe(run_id)
        try:
            for item in existing:
                if item.seq > after:
                    yield _event_data(item)
            terminal = {"run.completed", "run.failed"}
            if existing and existing[-1].event in terminal:
                return
            while not await request.is_disconnected():
                try:
                    item = await asyncio.wait_for(queue.get(), timeout=15)
                except asyncio.TimeoutError:
                    yield {"comment": "keep-alive"}
                    continue
                yield _event_data(item)
                if item.event in terminal:
                    return
        finally:
            await runtime.events.unsubscribe(run_id, queue)

    if EventSourceResponse is not None:
        return EventSourceResponse(
            generator(),
            ping=15,
            send_timeout=30,
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    from starlette.responses import StreamingResponse

    async def raw_generator():
        async for item in generator():
            if "comment" in item:
                yield ": keep-alive\n\n"
            else:
                yield f"id: {item['id']}\nevent: {item['event']}\ndata: {item['data']}\n\n"

    return StreamingResponse(raw_generator(), media_type="text/event-stream")


@router.post("/runs/{run_id}/resume")
async def resume_v2_run(run_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    try:
        return await runtime.resume(run_id, payload.get("decision", payload))
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="run not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/runtime/metrics")
async def v2_runtime_metrics() -> dict[str, Any]:
    runs = list(runtime.runs.values())
    completed = [run for run in runs if run.get("status") == "completed"]
    failed = [run for run in runs if run.get("status") == "failed"]
    latencies = [float(run["latency_ms"]) for run in runs if run.get("latency_ms") is not None]
    return {
        "runs": len(runs),
        "task_success_rate": round(len(completed) / len(runs), 4) if runs else 0.0,
        "failure_rate": round(len(failed) / len(runs), 4) if runs else 0.0,
        "p50_latency_ms": round(sorted(latencies)[(len(latencies) - 1) // 2], 3) if latencies else None,
        "p95_latency_ms": round(sorted(latencies)[max(0, int(len(latencies) * 0.95) - 1)], 3) if latencies else None,
    }
