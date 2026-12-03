"""Private, resumable professional analysis runs."""
import html
import sys
import tempfile
from pathlib import Path
from typing import Literal
from urllib.parse import quote, urlsplit

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.auth import current_user
from app.services import professional_publication
from app.services import professional_runs as runs
from app.services.local_inference import LOCAL_MODEL

router = APIRouter(prefix="/professional/runs", tags=["professional-runs"])


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Source(Input):
    title: str = Field(min_length=1, max_length=250)
    excerpt: str = Field(min_length=1, max_length=8000)
    url: str | None = Field(default=None, max_length=2048)

    @field_validator("url")
    @classmethod
    def public_url(cls, value):
        if value:
            parts = urlsplit(value)
            if parts.scheme not in {"https", "http"} or not parts.hostname or parts.username or parts.password:
                raise ValueError("来源网址格式无效。")
        return value


class RunInput(Input):
    request_id: str = Field(min_length=1, max_length=80, pattern=r"^[a-zA-Z0-9_:.\-]+$")
    workflow_type: Literal["verification", "sentiment"]
    goal: str = Field(min_length=1, max_length=8000)
    evidence_policy: Literal["provided_only", "platform", "web"] = "platform"
    sources: list[Source] = Field(default_factory=list, max_length=24)
    search_query: str = Field(default="", max_length=160)
    extra_roles: list[str] = Field(default_factory=list, max_length=2)
    require_human_review: bool = False
    pause_after_evidence: bool = False
    model_profile: Literal["configured", "local_ollama"] = "configured"

    @field_validator("extra_roles")
    @classmethod
    def registered(cls, roles):
        from app.services.assistant_brain import _catalog
        if any(role == "task_planner" or role not in _catalog() for role in roles):
            raise ValueError("所选专业成员未登记。")
        return list(dict.fromkeys(roles))

    @field_validator("sources")
    @classmethod
    def source_budget(cls, sources):
        if sum(len(row.excerpt) for row in sources) > 50000:
            raise ValueError("本次材料总量超过五万字，请按主题拆分。")
        return sources


class Retry(Input):
    confirm_retry: bool = False


def checked(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except KeyError as exc:
        raise HTTPException(404, "找不到该任务。") from exc
    except runs.RunConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("", status_code=202)
def create(payload: RunInput, user=Depends(current_user)):
    memory = {"search_query": payload.search_query, "extra_roles": payload.extra_roles,
              "require_human_review": payload.require_human_review}
    if payload.pause_after_evidence:
        memory["pause_after_evidence"] = True
    if payload.model_profile == "local_ollama":
        memory.update(model_profile="local_ollama", local_model=LOCAL_MODEL)
    return checked(runs.submit, user.id, payload.request_id, payload.workflow_type, payload.goal,
                   sources=[s.model_dump(exclude_none=True) for s in payload.sources],
                   evidence_policy=payload.evidence_policy, memory=memory)


@router.get("")
def listing(user=Depends(current_user), limit: int = Query(20, ge=1, le=100), offset: int = Query(0, ge=0),
            status: Literal["queued", "running", "paused", "completed", "failed", "interrupted"] | None = None):
    items = runs.list_runs(user.id, limit=limit + 1, offset=offset, status=status)
    return {"items": items[:limit], "has_more": len(items) > limit, "limit": limit, "offset": offset}


@router.get("/member-contracts")
def member_contracts(user=Depends(current_user)):
    from app.services import professional_graph
    return {"items": professional_graph.member_contracts(), "deliverables": {
        "findings": professional_graph.Findings.model_json_schema(),
        "reviews": {"key": "review_<finding_id>", "each": professional_graph.ReviewBody.model_json_schema()},
        "distribution": {"type": "object", "additionalProperties": {"type": "integer", "minimum": 0}},
    }}


@router.get("/{run_id}")
def read(run_id: str, user=Depends(current_user)):
    return checked(runs.read, user.id, run_id)


@router.post("/{run_id}/pause")
def pause(run_id: str, user=Depends(current_user)):
    return checked(runs.pause, user.id, run_id)


@router.post("/{run_id}/resume")
def resume(run_id: str, payload: Retry, user=Depends(current_user)):
    return checked(runs.resume, user.id, run_id, confirm=payload.confirm_retry)


@router.get("/{run_id}/report")
def export(run_id: str, format: Literal["markdown", "html", "pdf"] = "markdown", user=Depends(current_user)):
    record = read(run_id, user)
    result = record.get("result") or {}
    markdown = result.get("markdown")
    if not markdown or record["status"] != "completed":
        raise HTTPException(409, "报告尚未生成。")
    title = result.get("title") or "分析报告"
    suffix = "md" if format == "markdown" else format
    filename = quote(title[:70] + "." + suffix, safe="")
    headers = {"Content-Disposition": f"attachment; filename*=UTF-8''{filename}", "Cache-Control": "private, no-store"}
    if format == "markdown":
        return Response(markdown, media_type="text/markdown; charset=utf-8", headers=headers)
    render_path = str(Path(__file__).resolve().parents[4] / "services" / "report-mcp")
    if render_path not in sys.path:
        sys.path.insert(0, render_path)
    from report_render import _markdown_html, render_pdf
    style = ("@page{size:A4;margin:20mm}body{font-family:'Times New Roman','Noto Serif CJK SC',SimSun,serif;"
             "font-size:12pt;line-height:1.65;color:black;max-width:48em;margin:auto;padding:1em}"
             "h1,h2,h3{break-after:avoid}p,li,a{overflow-wrap:anywhere}table{border-collapse:collapse}"
             "td,th{border:1px solid #888;padding:.35em}pre{white-space:pre-wrap}")
    page = (f'<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>{html.escape(title)}</title>'
            f'<style>{style}</style><body>{_markdown_html(markdown)}</body></html>')
    if format == "html":
        return Response(page, media_type="text/html; charset=utf-8", headers=headers)
    with tempfile.TemporaryDirectory(prefix="private-report-") as folder:
        source, target = Path(folder) / "report.html", Path(folder) / "report.pdf"
        source.write_text(page, encoding="utf-8")
        render_pdf(source, target)
        return Response(target.read_bytes(), media_type="application/pdf", headers=headers)


@router.post("/{run_id}/report/refresh")
def refresh_report(run_id: str, user=Depends(current_user)):
    return checked(professional_publication.refresh, user.id, run_id)
