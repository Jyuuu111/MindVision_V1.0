from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from fastapi.responses import FileResponse
from pydantic import ValidationError

from app.api import professional_routes as professional
from app.core.auth import bearer, current_user
from app.db.session import SessionLocal

ROOT = Path(__file__).resolve().parents[4]
ORCH = ROOT / "services" / "orchestrator-service" / "app"
if str(ORCH) not in sys.path:
    sys.path.insert(0, str(ORCH))
from harness_runtime_final import HarnessRuntime  # noqa: E402

REPORT_RENDER = ROOT / "services" / "report-mcp"
if str(REPORT_RENDER) not in sys.path:
    sys.path.insert(0, str(REPORT_RENDER))
from report_render import render_html as render_rich_html, render_pdf as render_rich_pdf  # noqa: E402

try:
    from sse_starlette import EventSourceResponse
except ImportError:
    EventSourceResponse = None

router = APIRouter()
runtime = HarnessRuntime()
REPORT_DIR = ROOT / "data" / "mcp-reports"


def _refresh_management_artifacts(report_id: str, body: dict[str, Any], *, include_pdf: bool = True) -> tuple[Path, Path | None]:
    """Refresh legacy/cached presentation files with the current reader template.

    JSON remains the lossless source of truth.  HTML/PDF are deliberately
    rebuilt from it at download time so reports created by an older renderer
    cannot reintroduce runtime audit fields or the old narrow layout.
    """
    html_path = REPORT_DIR / f"{report_id}.html"
    pdf_path = REPORT_DIR / f"{report_id}.pdf"
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    html_text = render_rich_html(body)
    with tempfile.TemporaryDirectory(prefix=f".{report_id}.render-", dir=str(REPORT_DIR)) as temp_dir:
        temp_root = Path(temp_dir)
        staged_html = temp_root / f"{report_id}.html"
        staged_html.write_text(html_text, encoding="utf-8")
        os.replace(staged_html, html_path)
        if include_pdf:
            staged_pdf = temp_root / f"{report_id}.pdf"
            render_rich_pdf(html_path, staged_pdf)
            os.replace(staged_pdf, pdf_path)
    return html_path, pdf_path if include_pdf else None


def _optional_actor(credentials=Depends(bearer)):
    if credentials:
        with SessionLocal() as db:
            return current_user(credentials, db)
    return None


def _owner(user):
    if not user:
        raise HTTPException(401, "请登录后访问专业任务。", headers={"WWW-Authenticate": "Bearer"})
    return user


def submit_legacy_professional(payload, user):
    """Normalize previous submission shapes before calling the single private run service."""
    user = _owner(user)
    route = payload.get("route") or payload.get("task_type")
    kind = payload.get("workflow_type") or payload.get("analysis_type") or (
        "verification" if route in ("multi_agent", "search_verify") else "sentiment")
    if kind == "opinion":
        kind = "sentiment"
    if payload.get("knowledge_base_slugs"):
        raise HTTPException(422, "请把选定知识库的材料作为证据提交，以保留该范围。")
    goal = payload.get("goal") or payload.get("query") or payload.get("input") or payload.get("url") or payload.get("text")
    manual = payload.get("source_type") == "manual" or payload.get("input_type") == "manual"
    raw_text = payload.get("text")
    if manual and not raw_text:
        raw_text = payload.get("input") or goal
    sources = []
    for field in ("sources", "evidence", "contents"):
        items = payload.get(field) or []
        if not isinstance(items, list):
            raise HTTPException(422, "来源材料请以数组提交。")
        for row in items:
            if isinstance(row, str):
                row = {"excerpt": row}
            if not isinstance(row, dict):
                raise HTTPException(422, "每条来源材料需要正文。")
            sources.append({"title": row.get("title") or "提交材料", "url": row.get("url") or row.get("source_url"),
                            "excerpt": row.get("excerpt") or row.get("text") or row.get("content")})
    if raw_text:
        sources.append({"title": payload.get("title") or "提交原文", "excerpt": raw_text})
    policy = payload.get("evidence_policy")
    if policy is None:
        if manual or sources or payload.get("materials_only") is True or route == "direct":
            policy = "provided_only"
        elif payload.get("use_search") is False or route == "knowledge":
            policy = "platform"
        else:
            policy = "web"
    if ((payload.get("use_search") is False or route == "knowledge") and policy == "web") or (
        (payload.get("materials_only") is True or route == "direct") and policy != "provided_only"
    ):
        raise HTTPException(422, "指定的材料范围与检索选项冲突。")
    search_query = payload.get("search_query") or payload.get("keyword") or ""
    if not search_query and policy != "provided_only" and not sources and isinstance(goal, str) and len(goal) <= 120:
        search_query = goal
    try:
        form = professional.RunInput.model_validate({
            "request_id": payload.get("request_id") or payload.get("idempotency_key") or uuid4().hex,
            "workflow_type": kind, "goal": goal, "evidence_policy": policy, "sources": sources, "search_query": search_query,
            "extra_roles": payload.get("extra_roles", []),
            "require_human_review": payload.get("require_human_review", False),
        })
    except ValidationError as exc:
        fields = "、".join(dict.fromkeys(".".join(map(str, e["loc"])) for e in exc.errors()))
        raise HTTPException(422, f"请检查提交字段：{fields}。") from None
    return professional.create(form, user)


@router.post("/runs", status_code=status.HTTP_202_ACCEPTED)
async def create_run(payload: dict[str, Any], user=Depends(_optional_actor)):
    route = payload.get("task_type") or payload.get("route")
    if route not in (None, "direct", "knowledge", "search_verify", "multi_agent"):
        raise HTTPException(422, "未知的任务路由。")
    scoped = bool(payload.get("evidence_policy") or payload.get("materials_only"))
    if route in ("direct", "knowledge") and not scoped and not payload.get("workflow_type") and not payload.get("analysis_type"):
        if payload.get("mcp_servers"):
            raise HTTPException(422, "工具服务地址由平台配置。")
        return await runtime.create(payload)
    return await asyncio.to_thread(submit_legacy_professional, payload, user)


@router.get("/runs/{run_id}")
async def get_run(run_id: str, user=Depends(_optional_actor)):
    if run_id.startswith("pr_"):
        return await asyncio.to_thread(professional.read, run_id, _owner(user))
    try:
        return runtime.snapshot(run_id)
    except KeyError as exc:
        raise HTTPException(404, "run not found") from exc


@router.get("/runs/{run_id}/events")
async def events(
    request: Request,
    run_id: str,
    after: int = 0,
    last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
    user=Depends(_optional_actor),
):
    private = run_id.startswith("pr_")
    initial = await get_run(run_id, user)

    # EventSource clients normally reconnect with Last-Event-ID.  Accept the
    # explicit query parameter used by the web workbench as well, preferring
    # it when present so callers can resume from a known cursor.
    if after <= 0 and last_event_id:
        try:
            after = int(str(last_event_id).rsplit("_", 1)[-1])
        except (TypeError, ValueError):
            after = 0

    async def private_stream():
        # Reconstruct events from persisted attempts, including past failed
        # attempts after a resume. Clients can reconnect using their cursor.
        cursor, record = after, initial
        while not await request.is_disconnected():
            entries = [("run.started", None, record["created_at"], {})]
            if record.get("memory", {}).get("require_human_review") is True:
                entries.append(("run.interrupted", "prepare", record["created_at"], {"reason": "initial_approval"}))
            for step in record["steps"]:
                for attempt in step["attempt_log"]:
                    if attempt.get("event") == "initial_approval":
                        entries.append(("run.resumed", step["key"], attempt["approved_at"], {"reason": "initial_approval"}))
                        continue
                    data = {"attempt": attempt["attempt"], "label": step["label"]}
                    entries.append(("node.started", step["key"], attempt["started_at"], data))
                    if attempt.get("finished_at"):
                        entries.append(("node.finished", step["key"], attempt["finished_at"],
                                        dict(data, status=attempt["status"])))
                        if attempt["status"] in ("failed", "interrupted"):
                            entries.append(("run." + attempt["status"], step["key"], attempt["finished_at"],
                                            {"error": attempt.get("error", "")}))
            if record["status"] == "completed":
                entries.append(("run.completed", "report", record["updated_at"], {}))
            for seq, (name, node, timestamp, payload) in enumerate(entries, 1):
                if seq > cursor:
                    event_id = f"{run_id}_{seq}"
                    data = dict(run_id=run_id, event_id=event_id, seq=seq, event=name, node=node,
                                timestamp=timestamp, payload=payload)
                    yield {"event": name, "id": event_id, "data": json.dumps(data, ensure_ascii=False)}
                    cursor = seq
            if record["status"] in {"completed", "failed", "interrupted", "paused"}:
                return
            await asyncio.sleep(2)
            record = await asyncio.to_thread(professional.read, run_id, user)

    async def legacy_stream():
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

    stream = private_stream if private else legacy_stream
    if EventSourceResponse:
        return EventSourceResponse(stream(), ping=15, send_timeout=30, headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})
    from starlette.responses import StreamingResponse

    async def raw():
        async for item in stream():
            if "comment" in item:
                yield ": keep-alive\n\n"
            else:
                yield f"id: {item['id']}\nevent: {item['event']}\ndata: {item['data']}\n\n"

    return StreamingResponse(
        raw(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "Connection": "keep-alive", "X-Accel-Buffering": "no"},
    )


@router.post("/runs/{run_id}/resume")
async def resume(run_id: str, payload: dict[str, Any], user=Depends(_optional_actor)):
    if run_id.startswith("pr_"):
        user = _owner(user)
        confirm = payload.get("confirm_retry") is True
        if "decision" in payload:
            decision = payload["decision"]
            if isinstance(decision, dict):
                decision = decision.get("approved")
            if decision is not True and decision not in ("approve", "approved"):
                raise HTTPException(409, "任务尚未获得批准。")
            if not confirm:
                record = await asyncio.to_thread(professional.read, run_id, user)
                confirm = record.get("confirmation_reason") == "initial_approval"
        retry = professional.Retry(confirm_retry=confirm)
        return await asyncio.to_thread(professional.resume, run_id, retry, user)
    try:
        return await runtime.resume(run_id, payload.get("decision", payload))
    except KeyError as exc:
        raise HTTPException(404, "run not found") from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get("/runtime/metrics")
async def metrics():
    return runtime.metrics()


@router.get("/runtime/health")
async def health():
    return {"status": "ok", "runtime": "v2-final", "checkpoint_dir": str(runtime.checkpoint_dir)}


@router.get("/reports/{report_id}")
async def get_mcp_report(report_id: str):
    """Expose Report MCP artifacts through the API gateway for the web UI."""
    path = REPORT_DIR / f"{report_id}.json"
    if not path.exists():
        raise HTTPException(404, "report not found")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise HTTPException(500, "report artifact is unreadable") from exc


@router.get("/reports/{report_id}/pdf")
async def get_mcp_report_pdf(report_id: str):
    json_path = REPORT_DIR / f"{report_id}.json"
    if not json_path.exists():
        raise HTTPException(404, "report not found")
    try:
        envelope = json.loads(json_path.read_text(encoding="utf-8"))
        body = envelope.get("report") if isinstance(envelope, dict) else None
        if not isinstance(body, dict):
            raise ValueError("report body is not an object")
        _html_path, path = _refresh_management_artifacts(report_id, body)
    except (OSError, ValueError, RuntimeError) as exc:
        raise HTTPException(500, "PDF artifact could not be rendered") from exc
    return FileResponse(path, media_type="application/pdf", filename=f"{report_id}.pdf")


@router.get("/reports/{report_id}/html")
async def get_mcp_report_html(report_id: str):
    json_path = REPORT_DIR / f"{report_id}.json"
    if not json_path.exists():
        raise HTTPException(404, "report not found")
    try:
        envelope = json.loads(json_path.read_text(encoding="utf-8"))
        body = envelope.get("report") if isinstance(envelope, dict) else None
        if not isinstance(body, dict):
            raise ValueError("report body is not an object")
        path, _pdf_path = _refresh_management_artifacts(report_id, body, include_pdf=False)
    except (OSError, ValueError, RuntimeError) as exc:
        raise HTTPException(500, "HTML artifact could not be rendered") from exc
    return FileResponse(path, media_type="text/html; charset=utf-8", filename=f"{report_id}.html")
