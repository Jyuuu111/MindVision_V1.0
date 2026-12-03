"""Business tools exposed to the conversational coordinator."""
from __future__ import annotations

import asyncio
import json
import os
from urllib.parse import urlsplit

from sqlalchemy import or_, select

from app.db.models import ContentItem, KnowledgeBaseCollection, KnowledgeDocumentRecord, Report, WorkflowJob
from app.db.session import SessionLocal
from mcp_runtime import MCPToolRuntime


def _web_url(value):
    value = str(value or "").strip()
    try:
        parts = urlsplit(value)
        if parts.scheme in {"http", "https"} and parts.hostname and not parts.username and not parts.password:
            return value
    except ValueError:
        pass
    return ""


def _rows(value):
    if isinstance(value, list):
        for item in value:
            yield from _rows(item)
    elif isinstance(value, dict):
        for key in ("results", "result", "items"):
            if isinstance(value.get(key), (dict, list)):
                yield from _rows(value[key])
                return
        yield value
    elif isinstance(value, str):
        try:
            decoded = json.loads(value)
        except ValueError:
            return
        if isinstance(decoded, (list, dict)):
            yield from _rows(decoded)


def _sources(receipt, web):
    records, seen = [], set()
    for item in _rows(receipt.get("structured_content") or receipt.get("content")):
        if web and not item.get("url"):
            continue
        url = _web_url(item.get("url") or item.get("source"))
        text = str(item.get("content") or item.get("text") or "").strip()[:1400]
        if (web and not url) or (not web and not text):
            continue
        meta = item.get("metadata") or {}
        title = str(item.get("title") or meta.get("title") or item.get("source") or item.get("document_id") or url)
        key = url if web else (item.get("document_id"), item.get("chunk_id"), text[:100])
        if key in seen:
            continue
        seen.add(key)
        records.append({"title": title[:240], "excerpt": text, "url": url,
                        "published_at": str(item.get("published_date") or "")[:40]})
        if len(records) == 6:
            break
    return records


def _stored_documents(query):
    terms = list(dict.fromkeys(query.split()))[:5]
    doc = KnowledgeDocumentRecord
    predicates = [column.icontains(term, autoescape=True) for term in terms for column in (doc.title, doc.text)]
    with SessionLocal() as db:
        rows = db.execute(
            select(doc.title, doc.text).join(doc.collection)
            .where(KnowledgeBaseCollection.enabled == 1, or_(*predicates))
            .order_by(doc.created_at.desc(), doc.id).limit(6)
        ).all()
    sources = []
    for title, body in rows:
        if not body.strip():
            continue
        start = min((pos for term in terms if (pos := body.lower().find(term.lower())) >= 0), default=0)
        sources.append({"title": title, "excerpt": body[max(0, start - 100):start + 1000], "url": ""})
    return sources


async def execute_tool(name: str, arguments: dict, turn_id: str) -> dict:
    if name == "find_records":
        kind = arguments.get("kind")
        if kind not in {"tasks", "reports", "materials"}:
            return {"ok": False, "summary": "请选择任务、报告或来源材料。"}
        query = str(arguments.get("query") or "").strip()[:180]
        return await asyncio.to_thread(_find_records, kind, query)

    if name == "save_report":
        # The caller commits this document with the assistant reply, under the
        # same conversation owner. Nothing is published to the shared library.
        title = str(arguments.get("title") or "").strip()[:180]
        markdown = str(arguments.get("markdown") or "").strip()
        if not title or not markdown or len(markdown) > 24000:
            return {"ok": False, "summary": "报告需要标题和有效正文。"}
        return {"ok": True, "summary": title, "report_id": turn_id, "title": title, "markdown": markdown}

    if name not in {"web_search", "knowledge_search"}:
        return {"ok": False, "summary": "该工具未登记。"}
    query = str(arguments.get("query") or "").strip()[:600]
    if not query:
        return {"ok": False, "summary": "请提供检索主题或关键词。"}
    web = name == "web_search"
    server, tool = ("search", "web_search") if web else ("knowledge", "hybrid_search")
    port = 8101 if web else 8102
    service_url = os.getenv(f"MINDVISION_{server.upper()}_MCP_URL", f"http://{server}-mcp:{port}/mcp")
    receipt = {}
    try:
        async with asyncio.timeout(25):
            receipt = await MCPToolRuntime().call(service_url, tool, {"query": query, "top_k": 6}, 22)
    except Exception:
        # Upstream exceptions can contain headers or provider account details.
        # Only return a bounded, public diagnostic to the model and browser.
        pass
    if receipt and not receipt.get("is_error"):
        sources = _sources(receipt, web)
        return {"ok": True, "summary": f"{'网页' if web else '知识库'}检索找到 {len(sources)} 条材料。", "sources": sources}
    if not web:
        sources = await asyncio.to_thread(_stored_documents, query)
        return {"ok": True, "summary": f"向量检索不可用，已按关键词查询知识库，找到 {len(sources)} 条材料。", "sources": sources}
    return {"ok": False, "summary": "本次网页检索未成功，请在系统设置中检查搜索服务配置和可用额度。", "sources": []}


def _find_records(kind, query):
    # Use the same persisted run and report views as the existing shared library.
    from app.api.routes import _v2_job_views, _v2_report_views

    with SessionLocal() as db:
        if kind == "materials":
            stmt = select(ContentItem)
            if query:
                stmt = stmt.where(or_(ContentItem.title.icontains(query, autoescape=True),
                                      ContentItem.text.icontains(query, autoescape=True)))
            items = db.scalars(stmt.order_by(ContentItem.crawl_time.desc()).limit(6)).all()
            sources = [{"title": row.title, "excerpt": (row.text or "")[:1000],
                        "url": _web_url(row.source_url), "href": f"/contents/{row.id}"} for row in items]
        else:
            tasks = kind == "tasks"
            entity = WorkflowJob if tasks else Report
            title = entity.input_value if tasks else entity.title
            stmt = select(entity)
            if query:
                stmt = stmt.where(or_(entity.id == query, title.icontains(query, autoescape=True)))
            items = list(db.scalars(stmt.order_by(entity.created_at.desc()).limit(6)).all())
            for row in (_v2_job_views() if tasks else _v2_report_views()):
                label = row.input_value if tasks else row.title
                if not query or row.id == query or query.casefold() in (label or "").casefold():
                    items.append(row)
            items.sort(key=lambda row: row.created_at, reverse=True)
            sources = []
            for row in items[:6]:
                detail = (f"任务状态 {row.status}，当前步骤 {row.current_step or '未记录'}"
                          if tasks else (row.markdown or "")[:1000])
                sources.append({"title": (row.input_value if tasks else row.title) or row.id,
                                "excerpt": detail, "href": f"/{kind}/{row.id}"})
    return {"ok": True, "summary": f"找到 {len(sources)} 条记录（最多返回最近 6 条）。", "sources": sources}
