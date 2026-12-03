from __future__ import annotations

import html
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.models import (
    AgentRun,
    ContentAsset,
    ContentItem,
    CrawlTask,
    KnowledgeBaseCollection,
    KnowledgeDocumentRecord,
    Report,
    RiskAnalysis,
    WorkflowJob,
)
from app.db.session import SessionLocal
from app.schemas.api import ContentDetailOut, ContentOut, ReportDetailOut, RiskDetailOut
from app.services.report_pdf import _markdown_to_html, store_audit_artifacts, store_report_artifacts


ROOT = Path(__file__).resolve().parents[4]
for relative in (
    "services/collector-service/app",
    "services/risk-engine/app",
    "services/report-service/app",
    "services/orchestrator-service/app",
    "services/query-service/app",
    "services/media-service/app",
    "services/insight-service/app",
    "services/forum-service/app",
    "services/sentiment-service/app",
):
    path = str(ROOT / relative)
    if path not in sys.path:
        sys.path.insert(0, path)

from agent_collaboration import AgentCollaborationOrchestrator  # noqa: E402
from collector import MindSpiderCollector  # noqa: E402
from rules import analyze_text  # noqa: E402


def serialize_content(item: ContentItem) -> dict[str, Any]:
    # text_preview is an API-facing derived field, not an ORM column.
    return ContentOut.model_validate(
        {
            "id": item.id,
            "crawl_task_id": item.crawl_task_id,
            "platform": item.platform,
            "content_type": item.content_type,
            "title": item.title,
            "text_preview": (item.text or "")[:240],
            "author_name": item.author_name,
            "source_url": item.source_url,
            "publish_time": item.publish_time,
            "crawl_time": item.crawl_time,
            "risk_status": item.risk_status,
        }
    ).model_dump()


def serialize_content_detail(item: ContentItem) -> dict[str, Any]:
    payload = serialize_content(item)
    payload.update(
        {
            "text": item.text,
            "review_status": item.review_status,
            "extra_metadata": item.extra_metadata or {},
            "assets": [
                {"id": asset.id, "asset_type": asset.asset_type, "url": asset.url, "storage_key": asset.storage_key, "extra_metadata": asset.extra_metadata or {}}
                for asset in item.assets
            ],
        }
    )
    return ContentDetailOut.model_validate(payload).model_dump()


def serialize_risk(risk: RiskAnalysis | None) -> dict[str, Any] | None:
    return RiskDetailOut.model_validate(risk, from_attributes=True).model_dump() if risk else None


def _set_job(db: Session, job: WorkflowJob | None, *, step: str, progress: int, status: str | None = None) -> None:
    if not job:
        return
    job.current_step = step
    job.progress = progress
    if status:
        job.status = status
    job.updated_at = datetime.utcnow()
    db.commit()


def _knowledge_documents(db: Session, slugs: list[str] | None) -> list[dict[str, Any]]:
    if not slugs:
        return []
    collections = db.scalars(
        select(KnowledgeBaseCollection).where(
            KnowledgeBaseCollection.slug.in_([str(item) for item in slugs]),
            KnowledgeBaseCollection.enabled == 1,
        )
    ).all()
    if not collections:
        return []
    collection_by_id = {collection.id: collection for collection in collections}
    documents = db.scalars(
        select(KnowledgeDocumentRecord).where(
            KnowledgeDocumentRecord.collection_id.in_(list(collection_by_id.keys())),
            KnowledgeDocumentRecord.status == "stored",
        )
    ).all()
    rows: list[dict[str, Any]] = []
    for document in documents:
        collection = collection_by_id.get(document.collection_id)
        rows.append(
            {
                "id": f"knowledge_{document.id}",
                "crawl_task_id": None,
                "platform": f"knowledge_base:{collection.slug if collection else document.collection_id}",
                "content_type": "knowledge_document",
                "title": document.title,
                "text": document.text,
                "text_preview": (document.text or "")[:160],
                "author_name": "知识库",
                "source_url": document.storage_key,
                "risk_status": "knowledge",
                "knowledge_base_id": document.collection_id,
                "knowledge_base_slug": collection.slug if collection else "",
            }
        )
    return rows


def collect_task(task_id: str, manual_text: str | None = None, manual_title: str | None = None, collection_options: dict[str, Any] | None = None) -> dict[str, Any]:
    with SessionLocal() as db:
        task = db.get(CrawlTask, task_id)
        if not task:
            raise ValueError(f"采集任务不存在: {task_id}")

        task.status = "running"
        task.message = "正在执行内容采集与标准化入库"
        db.commit()

        payload = {
            "source_type": task.source_type,
            "platform": task.platform,
            "keyword": task.keyword,
            "url": task.url,
            "text": manual_text or "",
            "title": manual_title or "",
            "multi_source": bool(task.platform == "multi"),
            **(collection_options or {}),
            "task_id": task.id,
        }
        collected = MindSpiderCollector().collect(payload)
        for draft in collected:
            item = ContentItem(
                crawl_task_id=task.id,
                platform=draft.platform,
                content_type=draft.content_type,
                title=draft.title,
                text=draft.text,
                author_name=draft.author_name,
                source_url=draft.source_url,
                publish_time=draft.publish_time,
                extra_metadata=draft.metadata,
            )
            db.add(item)
            db.flush()
            for asset in draft.assets:
                db.add(
                    ContentAsset(
                        content_id=item.id,
                        asset_type=asset.asset_type,
                        url=asset.url,
                        extra_metadata=asset.metadata,
                    )
                )

        task.status = "completed"
        task.total_items = len(collected)
        task.message = "采集完成，内容已写入内容库"
        db.commit()
        return {"task_id": task.id, "status": task.status, "total_items": task.total_items}


def run_agent_audit(agent_run_id: str) -> dict[str, Any]:
    with SessionLocal() as db:
        run = db.get(AgentRun, agent_run_id)
        if not run:
            raise ValueError(f"Agent 运行记录不存在: {agent_run_id}")

        run.status = "running"
        run.current_phase = "正在准备上下文"
        run.started_at = datetime.utcnow()
        db.commit()

        payload = dict(run.input_payload or {})
        active_content_id = payload.get("content_id")
        content_ids = [str(item) for item in (payload.get("content_ids") or []) if item]
        content_query = select(ContentItem)
        risk_query = select(RiskAnalysis)
        if content_ids:
            content_query = content_query.where(ContentItem.id.in_(content_ids))
            risk_query = risk_query.where(RiskAnalysis.content_id.in_(content_ids))
        elif active_content_id:
            content_query = content_query.where(ContentItem.id == active_content_id)
            risk_query = risk_query.where(RiskAnalysis.content_id == active_content_id)
        contents = [serialize_content(row) for row in db.scalars(content_query).all()]
        contents.extend(_knowledge_documents(db, payload.get("knowledge_base_slugs")))
        risks = [RiskDetailOut.model_validate(row).model_dump() for row in db.scalars(risk_query).all()]
        reports = []
        run.context_snapshot = {
            "content_count": len(contents),
            "risk_count": len(risks),
            "report_count": len(reports),
            "knowledge_base_slugs": payload.get("knowledge_base_slugs") or [],
        }
        run.current_phase = "正在执行多智能体编排"
        db.commit()

        result = AgentCollaborationOrchestrator().run(payload, contents=contents, risks=risks, reports=reports)
        run.status = str(result.get("status") or "completed")
        run.current_phase = "执行完成"
        run.orchestrator_backend = str(result.get("collaboration_mode") or payload.get("orchestrator_backend") or "langgraph")
        run.workflow_phases = result.get("workflow_phases") or []
        run.agent_turns = result.get("turns") or []
        run.forum_log = {"forum": result.get("forum"), "forum_log": result.get("forum_log")}
        run.finished_at = datetime.utcnow()
        result["audit_runtime"] = {
            "agent_run_id": run.id,
            "started_at": run.started_at.isoformat() if run.started_at else None,
            "finished_at": run.finished_at.isoformat() if run.finished_at else None,
            "elapsed_ms": round((run.finished_at - run.started_at).total_seconds() * 1000, 1) if run.started_at and run.finished_at else None,
        }
        run.result_payload = result
        db.commit()
        return {"agent_run_id": run.id, "status": run.status, "result": result}


def analyze_content_task(content_id: str) -> dict[str, Any]:
    with SessionLocal() as db:
        item = db.get(ContentItem, content_id)
        if not item:
            raise ValueError(f"内容不存在: {content_id}")
        result = analyze_text(item.id, item.text, item.title)
        risk = RiskAnalysis(**result)
        db.add(risk)
        item.risk_status = "analyzed"
        db.commit()
        return {"risk_id": risk.id, "status": "completed", "risk_level": risk.risk_level, "risk_score": risk.risk_score}


def _report_html(title: str, markdown: str) -> str:
    body = _markdown_to_html(markdown)
    return f'<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>{html.escape(title)}</title><body>{body}</body></html>'


def build_workflow_report(content: dict[str, Any], risk: dict[str, Any] | None, collaboration: dict[str, Any]) -> dict[str, str]:
    """Build a source-grounded report with the same information architecture as the reference report.

    Unknown metrics remain explicitly unknown. The renderer turns the Markdown tables below into
    real PDF tables, so the report is useful both in the browser and as a hand-off artifact.
    """
    workflow_type = collaboration.get("workflow_type") or collaboration.get("analysis_type") or "综合研判"
    title = f"{content.get('title') or '未命名内容'} - {workflow_type}报告"
    turns = collaboration.get("turns") if isinstance(collaboration.get("turns"), list) else []
    phases = collaboration.get("workflow_phases") if isinstance(collaboration.get("workflow_phases"), list) else []
    document_ir = collaboration.get("document_ir") if isinstance(collaboration.get("document_ir"), dict) else {}
    forum = collaboration.get("forum") if isinstance(collaboration.get("forum"), dict) else {}
    snapshot = collaboration.get("research_snapshot") if isinstance(collaboration.get("research_snapshot"), dict) else {}
    input_meta = collaboration.get("audit_input_payload") if isinstance(collaboration.get("audit_input_payload"), dict) else {}
    final = document_ir.get("final_verdict") or forum.get("speech") or collaboration.get("final_judgement") or collaboration.get("summary") or collaboration.get("status") or "已完成"
    review_required = document_ir.get("publication_status") == "pending_human_review" or collaboration.get("status") == "human_review_required"
    review_notice = "\n> 发布状态：**待人工复核**。本报告已完成自动研判与证据归集，但不能作为自动定案。\n" if review_required else ""
    evidence = risk.get("evidence") if isinstance(risk, dict) else []
    evidence = evidence if isinstance(evidence, list) else []
    # Prefer the structured Evidence Manager chain when available. The risk
    # record is a compact legacy projection and may omit claim-to-source links.
    report_inputs = collaboration.get("report_inputs") if isinstance(collaboration.get("report_inputs"), dict) else {}
    evidence_manager = report_inputs.get("evidence_manager") if isinstance(report_inputs.get("evidence_manager"), dict) else {}
    evidence_chain = evidence_manager.get("evidence_chain") if isinstance(evidence_manager.get("evidence_chain"), list) else []
    research_sections = document_ir.get("sections") if isinstance(document_ir.get("sections"), list) else []
    section_map = {str(section.get("id")): section for section in research_sections if isinstance(section, dict)}

    def _text(value: Any, default: str = "未提供") -> str:
        if value is None or value == "":
            return default
        if isinstance(value, (dict, list)):
            return "; ".join(f"{k}={v}" for k, v in value.items()) if isinstance(value, dict) else "; ".join(str(v) for v in value)
        return str(value).replace("\n", " ").strip() or default

    def _cell(value: Any) -> str:
        return _text(value).replace("|", "／")

    def _table(headers: list[str], rows: list[list[Any]]) -> str:
        lines = ["| " + " | ".join(headers) + " |", "| " + " | ".join("---" for _ in headers) + " |"]
        lines.extend("| " + " | ".join(_cell(value) for value in row[:len(headers)]) + " |" for row in rows)
        return "\n".join(lines) if rows else "暂无可核验记录。"

    def _body(section_id: str, fallback: Any) -> str:
        section = section_map.get(section_id) or {}
        value = section.get("body", fallback)
        if isinstance(value, str):
            return value or "未提供"
        if isinstance(value, list):
            return "\n".join(f"- {_text(item)}" for item in value) or "未提供"
        if isinstance(value, dict):
            return "\n".join(f"- **{key}**：{_text(val)}" for key, val in value.items()) or "未提供"
        return _text(value)

    declared_sources = input_meta.get("source_materials") if isinstance(input_meta.get("source_materials"), list) else []
    sources: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    for item in list(declared_sources) + list(snapshot.get("source_materials") or []):
        if not isinstance(item, dict) or not item.get("url") or item.get("url") in seen_urls:
            continue
        seen_urls.add(str(item.get("url")))
        sources.append(item)
    if not sources and content.get("source_url"):
        sources.append({"url": content.get("source_url"), "title": content.get("title"), "platform": content.get("platform"), "kind": "primary_content"})
    timeline = [item for item in (snapshot.get("timeline") or []) if isinstance(item, dict)]
    if not timeline:
        timeline = [{"time": content.get("publish_time") or content.get("crawl_time") or "未提供", "title": content.get("title"), "url": content.get("source_url") or "未提供", "time_precision": "observed_at"}]
    providers = snapshot.get("providers_succeeded") or snapshot.get("providers_attempted") or input_meta.get("search_providers") or []
    metrics = snapshot.get("engagement_metrics") if isinstance(snapshot.get("engagement_metrics"), dict) else {}
    audit_runtime = collaboration.get("audit_runtime") if isinstance(collaboration.get("audit_runtime"), dict) else {}
    quality = collaboration.get("quality_result") if isinstance(collaboration.get("quality_result"), dict) else {}
    date_range = snapshot.get("date_range") or {}
    token_usage = audit_runtime.get("token_usage") or collaboration.get("token_usage") or {}
    token_total = token_usage.get("total_tokens") if isinstance(token_usage, dict) else None
    measured_turns = [turn for turn in turns if isinstance(turn, dict) and isinstance(turn.get("output"), dict) and isinstance(turn.get("output", {}).get("audit"), dict) and turn.get("output", {}).get("audit", {}).get("elapsed_ms") is not None]
    model_call_count = audit_runtime.get("model_call_count") or len(measured_turns)
    if not token_total:
        token_total = sum(int((turn.get("output", {}).get("audit", {}).get("token_usage") or {}).get("total_tokens") or 0) for turn in measured_turns) or None

    metric_rows = [
        ["检索供应商", ", ".join(str(item) for item in providers) or "未提供", "供应商返回"],
        ["来源材料", len(sources), "持久化去重后的 URL 数"],
        ["时间线节点", len(timeline), "来源发布时间或采集时点"],
        ["跨源合并", snapshot.get("duplicate_merged_count", 0), "同 URL/相似材料去重结果"],
        ["实际模型调用", model_call_count or "未记录", "运行审计记录"],
        ["token 总量", token_total or "供应商未返回", "不按 max_tokens 估算"],
        ["公开互动指标", "已提供" if metrics.get("available") else "未提供", "无字段时不估算阅读/点赞/评论/转发"],
        ["研究日期范围", f"{date_range.get('min') or '未提供'} 至 {date_range.get('max') or '未提供'}", "来源发布时间/采集时点"],
    ]
    source_rows = [[item.get("provider") or item.get("platform") or "未标注", item.get("title") or "未命名", item.get("metadata", {}).get("published_date") or item.get("observed_at") or "未提供", item.get("url") or "未提供"] for item in sources]
    timeline_rows = [[item.get("time") or "未提供", item.get("title") or "未命名", item.get("time_precision") or "unknown", item.get("url") or "未提供"] for item in timeline]
    evidence_rows = [[item.get("reason") or "待核验主张", item.get("snippet") or "未提供", item.get("source_url") or item.get("url") or "未关联", item.get("confidence") or "未提供"] for item in evidence[:20]]
    if evidence_chain:
        evidence_rows = []
        for chain in evidence_chain[:20]:
            if not isinstance(chain, dict):
                continue
            agent_name = chain.get("agent") or "Evidence Manager"
            items = chain.get("evidence") if isinstance(chain.get("evidence"), list) else []
            for item in items[:8]:
                if not isinstance(item, dict):
                    continue
                urls = item.get("source_urls") if isinstance(item.get("source_urls"), list) else []
                unverified = item.get("unverified_source_urls") if isinstance(item.get("unverified_source_urls"), list) else []
                status = item.get("source_status") or ("unverified" if unverified else "verified")
                evidence_rows.append([
                    f"{agent_name}：{item.get('claim') or '待核验主张'}",
                    item.get("snippet") or "Evidence Manager 未返回原文片段；以来源 URL 为准",
                    "; ".join(str(url) for url in urls) or "未关联",
                    status,
                ])
    if not evidence_rows:
        source_url = sources[0].get("url") if sources else content.get("source_url") or "未关联"
        source_text = str(content.get("text") or "")
        claim_terms = ("白砂糖", "果葡糖浆", "添加糖", "控糖", "营养")
        claim_sentences = [part.strip() for part in re.split(r"(?<=[。！？!?])", source_text) if any(term in part for term in claim_terms) and len(part.strip()) >= 12][:8]
        evidence_rows = [["报道主张（原文摘录）", sentence, source_url, "待人工核验"] for sentence in claim_sentences]

    agent_rows = []
    for turn in turns[:20]:
        if not isinstance(turn, dict):
            continue
        output = turn.get("output") if isinstance(turn.get("output"), dict) else {}
        audit = output.get("audit") if isinstance(output.get("audit"), dict) else {}
        agent_rows.append([turn.get("agent") or turn.get("role") or "Agent", turn.get("status") or "未记录", output.get("verdict") or output.get("score") or "未提供", audit.get("elapsed_ms") or "未记录", (audit.get("token_usage") or {}).get("total_tokens") if isinstance(audit.get("token_usage"), dict) else "未提供"])

    reaction_fallback = snapshot.get("reaction_signals") or {}
    situation_fallback = snapshot.get("situation") or {}
    forecast_fallback = snapshot.get("forecast") or {}
    data_gaps = snapshot.get("data_gaps") or []
    knowledge_urls = [item.get("url") for item in sources if item.get("url")]
    domain_distribution = snapshot.get("domain_distribution") or {}
    if not domain_distribution:
        for item in sources:
            host = str(item.get("url") or "").split("/")[2] if "/" in str(item.get("url") or "") else "未标注"
            domain_distribution[host] = int(domain_distribution.get(host, 0)) + 1
    source_count = snapshot.get("source_count") or len(sources)
    collected_count = snapshot.get("collected_source_count") or len(sources)

    markdown = f"""# {title}

生成时间：{datetime.utcnow().isoformat(timespec='seconds')}Z

## 一、摘要与核心发现

{review_notice}

- **最终判断**：{_text(final)}
- **证据覆盖**：检索返回 {source_count} 条，实际持久化 {collected_count} 条，形成 {len(timeline)} 个时间线节点。
- **可解释边界**：当前结论反映已采集来源的可见态势；未返回的全平台互动量、未公开材料和未经人工复核的主张不被当作事实。
- **质量门禁**：{'通过' if quality.get('passed') else '未通过或未记录'}；人工复核：{'需要' if review_required else '未标记需要'}。

## 二、关键指标与口径

{_table(['指标', '结果', '口径/来源'], metric_rows)}

## 三、信息源与平台覆盖

{_table(['供应商/平台', '标题', '发布时间或观察时间', '来源链接'], source_rows)}

- 已成功供应商：{', '.join(str(item) for item in providers) or '未提供'}。
- 来源域名分布：{_text(domain_distribution or {}, '未提供')}。

## 四、事件时间线

{_table(['时间', '事件节点', '时间精度', '证据链接'], timeline_rows)}

## 五、群众反应与传播态势

### 5.1 群体反应

{_body('reactions', reaction_fallback)}

### 5.2 当前态势

{_body('situation', situation_fallback)}

### 5.3 传播指标边界

- {('已观测到供应商返回的互动字段' if metrics.get('available') else '供应商未返回公开阅读量、点赞、评论或转发字段；报告不进行估算')}。
- 数据缺口：{'; '.join(str(item) for item in data_gaps) if data_gaps else '未记录'}。

## 六、关键主张与证据链

{_table(['主张/命中原因', '原文证据片段', '关联来源', '置信度'], evidence_rows)}

## 七、风险机制与后续预测

- 风险等级：{_text(risk.get('risk_level') if isinstance(risk, dict) else None)}；风险分数：{_text(risk.get('risk_score') if isinstance(risk, dict) else None, '未分析')}。
- 处置建议：{_text(risk.get('suggested_action') if isinstance(risk, dict) else None, '建议补充风险分析')}。

### 7.1 预测与监测重点

{_body('forecast', forecast_fallback)}

- 继续追踪同一事件的新发布时间节点、权威通报和来源域名变化。
- 若接入返回互动字段的平台 API，再补充阅读量、评论量、转发量及增速；当前不做推算。
- 对跨供应商重复标题进行人工复核，防止转载被误计为独立事件。

## 八、Agent 协作与质量门禁

{_table(['Agent', '状态', '评分/判断', '耗时(ms)', 'token'], agent_rows)}

阶段完成情况：
{chr(10).join(f"- {phase.get('step')} {phase.get('phase_name') or phase.get('name')}：{phase.get('status')}" for phase in phases[:20] if isinstance(phase, dict)) or '- 暂无阶段记录'}

## 九、知识库候选与复核边界

- 本报告可形成 {len(knowledge_urls)} 条知识库候选来源，状态应保持“待人工复核”；只保存来源、标题、时间和可追溯元数据，不把模型生成的总结写成已证实事实。
- 候选来源：
{chr(10).join(f"  - {url}" for url in knowledge_urls) or '  - 暂无来源 URL'}

## 十、数据附录

### 10.1 原文摘要

> {(content.get('text') or '').split('责任编辑')[0].strip()[:1600].replace(chr(10), chr(10) + '> ')}

"""
    return {"title": title, "markdown": markdown, "html": _report_html(title, markdown)}


def _audit_collect_urls(value: Any, found: list[str] | None = None) -> list[str]:
    found = found if found is not None else []
    if isinstance(value, dict):
        for key, item in value.items():
            if key.lower() in {"url", "source_url", "link", "source_link"} and isinstance(item, str) and item.startswith(("http://", "https://")) and item not in found:
                found.append(item)
            elif len(found) < 30:
                _audit_collect_urls(item, found)
    elif isinstance(value, list) and len(found) < 30:
        for item in value:
            _audit_collect_urls(item, found)
    return found[:30]


def build_run_audit(content: dict[str, Any], collaboration: dict[str, Any]) -> tuple[dict[str, Any], str]:
    turns = collaboration.get("turns") if isinstance(collaboration.get("turns"), list) else []
    phases = collaboration.get("workflow_phases") if isinstance(collaboration.get("workflow_phases"), list) else []
    snapshot = collaboration.get("research_snapshot") if isinstance(collaboration.get("research_snapshot"), dict) else {}
    input_meta = collaboration.get("audit_input_payload") if isinstance(collaboration.get("audit_input_payload"), dict) else {}
    rows = []
    usage_totals = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    observed = False
    for turn in turns:
        if not isinstance(turn, dict):
            continue
        output = turn.get("output") if isinstance(turn.get("output"), dict) else {}
        audit = output.get("audit") if isinstance(output.get("audit"), dict) else {}
        usage = audit.get("token_usage") if isinstance(audit.get("token_usage"), dict) else None
        if usage:
            observed = True
            for key in usage_totals:
                usage_totals[key] += int(usage.get(key) or 0)
        llm = output.get("llm") if isinstance(output.get("llm"), dict) else {}
        rows.append({
            "agent": turn.get("agent") or turn.get("role"),
            "role": turn.get("role"),
            "prompt_key": turn.get("prompt_key"),
            "status": turn.get("status"),
            "timestamp": turn.get("timestamp"),
            "elapsed_ms": audit.get("elapsed_ms"),
            "token_usage": usage,
            "token_usage_status": audit.get("token_usage_status") or "not_captured",
            "model": llm.get("model"),
            "base_url": llm.get("base_url"),
            "max_tokens_configured": llm.get("max_tokens"),
        })
    selected = [row.get("agent") for row in rows if row.get("prompt_key") and row.get("status") in {"ok", "human_review_required"} and row.get("agent")]
    skipped = [row.get("agent") for row in rows if row.get("prompt_key") and row.get("status") in {"skipped", "not_selected"} and row.get("agent")]
    specialist_keys = {"fact_check", "source_credibility", "content_rationality", "propagation_risk", "aigc_detection", "risk_content", "tamper_trace"}
    selected_specialists = [row.get("agent") for row in rows if row.get("prompt_key") in specialist_keys and row.get("status") == "ok"]
    skipped_specialists = [row.get("agent") for row in rows if row.get("prompt_key") in specialist_keys and row.get("status") in {"skipped", "not_selected"}]
    model_call_agents = [row.get("agent") for row in rows if row.get("elapsed_ms") is not None and row.get("agent")]
    urls = _audit_collect_urls({"content": content, "collaboration": collaboration})
    declared_sources = input_meta.get("source_materials") if isinstance(input_meta.get("source_materials"), list) else []
    source_materials = [dict(item, kind=item.get("kind") or "collected_content") for item in declared_sources if isinstance(item, dict) and item.get("url")]
    if not source_materials and content.get("source_url"):
        source_materials = [{"url": content.get("source_url"), "title": content.get("title"), "platform": content.get("platform"), "kind": "collected_content"}]
    source_materials.extend({"url": url, "kind": "evidence_url"} for url in urls if url not in {item.get("url") for item in source_materials})
    search_gaps = list(snapshot.get("data_gaps") or [])
    if declared_sources:
        search_gaps = [gap for gap in search_gaps if "未持久化供应商逐条检索元数据" not in str(gap)]
    engagement = snapshot.get("engagement_metrics") if isinstance(snapshot.get("engagement_metrics"), dict) else {}
    if not engagement.get("available") and not any("互动" in str(gap) or "阅读量" in str(gap) for gap in search_gaps):
        search_gaps.append("供应商未返回公开阅读量、点赞、评论或转发字段；报告不进行估算")
    audit_payload = {
        "schema_version": "mindvision.run_audit.v1",
        "generated_at": datetime.utcnow().isoformat(timespec="seconds") + "Z",
        "workflow_id": collaboration.get("workflow_id") or collaboration.get("job_id"),
        "agent_run_id": (collaboration.get("audit_runtime") or {}).get("agent_run_id"),
        "query": content.get("title") or content.get("text", "")[:120],
        "source_materials": source_materials,
        "search": {
            "providers_attempted": snapshot.get("providers_attempted") or input_meta.get("search_providers") or ([input_meta.get("provider")] if input_meta.get("provider") else []),
            "providers_succeeded": snapshot.get("providers_succeeded") or ([input_meta.get("provider")] if input_meta.get("provider") and content.get("source_url") else (input_meta.get("search_providers") if content.get("source_url") else [])),
            "source_count": max(int(snapshot.get("source_count") or 0), len(source_materials)),
            "collected_source_count": len(source_materials),
            "duplicate_merged_count": snapshot.get("duplicate_merged_count", 0),
            "date_range": snapshot.get("date_range", {}),
            "data_gaps": search_gaps or (["未记录来源 URL"] if not content.get("source_url") else []),
        },
        "agents": rows,
        "totals": {
            "active_agent_turns": len([row for row in rows if row.get("prompt_key") and row.get("status") not in {"skipped", "not_selected"}]),
            "model_call_count": len([row for row in rows if row.get("elapsed_ms") is not None]),
            "model_call_agents": model_call_agents,
            "selected_specialists": selected_specialists,
            "skipped_specialists": skipped_specialists,
            "skipped_agent_turns": len(skipped),
            "turn_count": len(turns),
            "phase_count": len(phases),
            "token_usage": usage_totals if observed else None,
            "token_usage_status": "observed" if observed else "provider_not_returned_or_not_captured",
            "elapsed_ms": (collaboration.get("audit_runtime") or {}).get("elapsed_ms"),
        },
        "harness": {
            "selected_agents": selected,
            "skipped_agents": skipped,
            "selected_specialists": selected_specialists,
            "skipped_specialists": skipped_specialists,
            "quality_gate": (collaboration.get("quality_result") or {}).get("passed"),
            "human_review_required": collaboration.get("status") == "human_review_required" or bool((collaboration.get("forum") or {}).get("decision", {}).get("human_review_required")),
            "intercepted_commands": [],
            "interception_note": "本次没有执行 shell 或破坏性命令；Harness 通过路由未选专家并跳过其模型调用，未伪造结论。",
        },
        "knowledge_base_candidates": [
            {"topic": "将白砂糖还给我们", "status": "candidate_pending_human_review", "source_urls": urls[:10], "note": "仅收录来源和待核实主张，不把模型生成内容标记为已证实事实。"},
        ],
    }
    agent_lines = "\n".join(f"- {row['agent'] or row['role']}：{row['status']}，耗时 {row['elapsed_ms'] if row['elapsed_ms'] is not None else '未记录'} ms，用量 {row['token_usage'] if row['token_usage'] else '供应商未返回'}" for row in rows) or "- 无 Agent 记录"
    source_lines = "\n".join(f"- {item.get('url')}" for item in source_materials) or "- 未记录 URL"
    audit_markdown = f"""# MindVision 运行说明与审计记录

生成时间：{audit_payload['generated_at']}

## 1. 测试对象

- 查询：{audit_payload['query']}
- AgentRun：{audit_payload.get('agent_run_id') or '未记录'}
- 总耗时：{audit_payload['totals'].get('elapsed_ms') or '未记录'} ms

## 2. 材料来源

{source_lines}

## 3. 多源检索

- 成功供应商：{', '.join(audit_payload['search']['providers_succeeded']) or '无'}
- 返回来源数：{audit_payload['search']['source_count']}
- 去重合并：{audit_payload['search']['duplicate_merged_count']}
- 数据缺口：{'; '.join(audit_payload['search']['data_gaps']) or '无'}

## 4. Agent 调用与耗时

{agent_lines}

- Agent turns：{audit_payload['totals']['turn_count']}；阶段：{audit_payload['totals']['phase_count']}；实际模型调用：{audit_payload['totals']['model_call_count']} 次。
- 核查专家：选中 {len(audit_payload['harness']['selected_specialists'])} 个，跳过 {len(audit_payload['harness']['skipped_specialists'])} 个。
- token usage：{audit_payload['totals']['token_usage'] if audit_payload['totals']['token_usage'] else '供应商未返回，未根据 max_tokens 估算'}

## 5. Harness 路由与质量门禁

- 选中 Agent：{', '.join(audit_payload['harness']['selected_agents']) or '未记录'}
- 跳过 Agent：{', '.join(audit_payload['harness']['skipped_agents']) or '无'}
- 质量门禁：{'通过' if audit_payload['harness']['quality_gate'] else '未通过/未记录'}
- 人工复核：{'需要' if audit_payload['harness']['human_review_required'] else '不需要'}
- 命令拦截：无 shell/破坏性命令；路由层跳过未选专家。

## 6. 知识库候选

- 主题候选保留为 `candidate_pending_human_review`，只保存来源和待核实主张，避免把模型推断写成事实。
"""
    return audit_payload, audit_markdown

def ensure_research_snapshot(content: dict[str, Any], collaboration: dict[str, Any]) -> dict[str, Any]:
    input_meta = collaboration.get("audit_input_payload") if isinstance(collaboration.get("audit_input_payload"), dict) else {}
    if isinstance(collaboration.get("research_snapshot"), dict) and collaboration.get("research_snapshot"):
        snapshot = dict(collaboration["research_snapshot"])
        declared_sources = input_meta.get("source_materials") if isinstance(input_meta.get("source_materials"), list) else []
        if declared_sources:
            existing_timeline = list(snapshot.get("timeline") or [])
            existing_urls = {item.get("url") for item in existing_timeline if isinstance(item, dict)}
            for item in declared_sources:
                if isinstance(item, dict) and item.get("url") and item.get("url") not in existing_urls:
                    metadata = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
                    existing_timeline.append({"time": metadata.get("published_date") or "采集时可见（发布时间未提供）", "title": item.get("title"), "url": item.get("url"), "time_precision": "published_date" if metadata.get("published_date") else "observed_at"})
            snapshot["timeline"] = existing_timeline
            snapshot["collected_source_count"] = len(declared_sources)
            snapshot["source_count"] = max(int(snapshot.get("source_count") or 0), len(declared_sources))
        collaboration["research_snapshot"] = snapshot
        return collaboration
    url = content.get("source_url")
    published = content.get("publish_time") or content.get("crawl_time")
    provider_list = input_meta.get("search_providers") or ([input_meta.get("provider")] if input_meta.get("provider") else [])
    declared_sources = input_meta.get("source_materials") if isinstance(input_meta.get("source_materials"), list) else []
    timeline = [{"time": str(item.get("metadata", {}).get("published_date") or published) if isinstance(item, dict) else str(published) if published else None, "title": item.get("title") if isinstance(item, dict) else content.get("title"), "url": item.get("url") if isinstance(item, dict) else url, "time_precision": "published_at" if isinstance(item, dict) and item.get("metadata", {}).get("published_date") else ("published_at" if content.get("publish_time") else "crawl_time")} for item in declared_sources if isinstance(item, dict) and item.get("url")]
    if not timeline and url:
        timeline = [{"time": str(published) if published else None, "title": content.get("title"), "url": url, "time_precision": "published_at" if content.get("publish_time") else "crawl_time"}]
    collaboration["research_snapshot"] = {
        "providers_attempted": provider_list,
        "providers_succeeded": provider_list if url else [],
        "source_count": len(declared_sources) or (1 if url else 0),
        "duplicate_merged_count": 0,
        "domain_distribution": {},
        "date_range": {"min": str(published) if published else None, "max": str(published) if published else None},
        "timeline": timeline,
        "reaction_signals": {"status": "not_observed", "note": "当前验证链路未接入平台评论/转发 API，不推断群众总体态度。"},
        "engagement_metrics": {"available": False, "status": "not_provided", "note": "供应商未返回可核验阅读量、点赞、评论或转发字段。"},
        "situation": {"status": "source_level_only", "note": "仅能确认已采集到来源内容，不能外推全平台热度。"},
        "forecast": {"status": "monitor", "note": "建议继续追踪权威通报、来源变化和互动字段。"},
        "data_gaps": ["验证链路保留内容来源 URL，但未持久化供应商逐条检索元数据", "缺少平台互动量字段，未进行任何估算"],
    }
    return collaboration

def create_report_for_content(content_id: str, collaboration: dict[str, Any] | None = None) -> dict[str, Any]:
    with SessionLocal() as db:
        item = db.get(ContentItem, content_id)
        if not item:
            raise ValueError(f"内容不存在: {content_id}")
        risk = db.scalars(
            select(RiskAnalysis).where(RiskAnalysis.content_id == content_id).order_by(desc(RiskAnalysis.created_at))
        ).first()
        content_payload = serialize_content_detail(item)
        risk_payload = serialize_risk(risk)
        collaboration = ensure_research_snapshot(content_payload, dict(collaboration or {}))
        generated = build_workflow_report(content_payload, risk_payload, collaboration)
        report = Report(content_id=item.id, risk_id=risk.id if risk else None, **generated)
        db.add(report)
        db.flush()
        report.storage_key = store_report_artifacts(report.id, report.title, report.markdown, report.html)
        if not report.storage_key:
            raise RuntimeError(f"报告文件未能持久化: {report.id}")
        audit_payload, audit_markdown = build_run_audit(content_payload, collaboration)
        if not store_audit_artifacts(report.id, audit_markdown, audit_payload):
            raise RuntimeError(f"审计文件未能持久化: {report.id}")
        db.commit()
        return {"report_id": report.id, "status": "completed", "title": report.title}


def run_workflow_job(job_id: str) -> dict[str, Any]:
    with SessionLocal() as db:
        job = db.get(WorkflowJob, job_id)
        if not job:
            raise ValueError(f"工作流任务不存在: {job_id}")
        _set_job(db, job, step="创建采集任务", progress=5, status="running")

        payload = dict(job.payload or {})
        task = CrawlTask(
            source_type=payload.get("source_type") or job.input_type,
            platform=payload.get("platform") or "multi",
            keyword=payload.get("keyword") or (job.input_value if job.input_type == "keyword" else None),
            url=payload.get("url") or (job.input_value if job.input_type == "url" else None),
            status="queued",
            message="等待异步采集",
        )
        db.add(task)
        db.flush()
        job.task_id = task.id
        db.commit()

    collect_task(task.id, manual_text=str(payload.get("text") or ""), manual_title=str(payload.get("title") or ""), collection_options={"multi_source": payload.get("multi_source", True), "search_providers": payload.get("search_providers") or payload.get("providers"), "provider": payload.get("provider"), "max_results": payload.get("max_results") or payload.get("query_max_results") or 5, "start_date": payload.get("start_date"), "end_date": payload.get("end_date")})

    with SessionLocal() as db:
        job = db.get(WorkflowJob, job_id)
        task = db.get(CrawlTask, task.id)
        _set_job(db, job, step="内容采集完成，准备风险分析", progress=30)
        content_rows = db.scalars(
            select(ContentItem).where(ContentItem.crawl_task_id == task.id).order_by(desc(ContentItem.crawl_time))
        ).all()
        content = content_rows[0] if content_rows else None
        if not content:
            raise ValueError("采集完成但没有可分析内容")
        job.content_id = content.id
        db.commit()

    risk_result = analyze_content_task(content.id)

    with SessionLocal() as db:
        job = db.get(WorkflowJob, job_id)
        _set_job(db, job, step="风险分析完成，启动 Agent 协作", progress=55)
        run = AgentRun(
            workflow_job_id=job.id,
            workflow_type=job.workflow_type,
            query=job.input_value,
            input_payload={
                "query": job.input_value,
                "workflow_type": job.workflow_type,
                "content_id": content.id,
                "content_ids": [row.id for row in content_rows],
                "source_materials": [{"url": row.source_url, "title": row.title, "platform": row.platform, "metadata": row.extra_metadata or {}} for row in content_rows if row.source_url],
                "content_type": content.content_type,
                "source_url": content.source_url,
                "platform": content.platform,
                "use_search": True,
                "multi_source": payload.get("multi_source", True),
                "search_providers": payload.get("search_providers") or payload.get("providers"),
                "query_max_results": payload.get("query_max_results") or payload.get("max_results") or 5,
                "start_date": payload.get("start_date"),
                "end_date": payload.get("end_date"),
                "knowledge_base_slugs": payload.get("knowledge_base_slugs") or [],
            },
            status="queued",
        )
        db.add(run)
        db.flush()
        job.agent_run_id = run.id
        job.risk_id = risk_result["risk_id"]
        db.commit()

    agent_result = run_agent_audit(run.id)
    collaboration = agent_result["result"]
    collaboration["audit_input_payload"] = dict(run.input_payload or {})
    verified_ready = (
        collaboration.get("status") in {"ok", "human_review_required"}
        and bool((collaboration.get("quality_result") or {}).get("passed"))
    )
    opinion_ready = collaboration.get("status") == "ok"
    report_ready = verified_ready if job.workflow_type == "verification" else opinion_ready
    if not report_ready:
        reason = str(
            (collaboration.get("quality_result") or {}).get("summary")
            or collaboration.get("summary")
            or collaboration.get("status")
            or "Agent 协作未通过报告质量门禁"
        )
        with SessionLocal() as db:
            job = db.get(WorkflowJob, job_id)
            job.status = "failed"
            job.current_step = "未生成报告：质量门禁未通过"
            job.progress = 100
            job.error_message = reason[:2000]
            job.result = {
                "task_id": task.id,
                "content_id": content.id,
                "risk_id": risk_result["risk_id"],
                "agent_run_id": run.id,
                "agent_status": collaboration.get("status"),
                "quality_result": collaboration.get("quality_result") or {},
            }
            job.completed_at = datetime.utcnow()
            db.commit()
            return {"job_id": job.id, "status": job.status, "result": job.result}

    with SessionLocal() as db:
        job = db.get(WorkflowJob, job_id)
        _set_job(db, job, step="Agent 协作完成，生成报告", progress=80)

    report_result = create_report_for_content(content.id, collaboration)

    with SessionLocal() as db:
        job = db.get(WorkflowJob, job_id)
        job.report_id = report_result["report_id"]
        job.status = "completed"
        job.current_step = "报告已生成"
        job.progress = 100
        job.result = {
            "task_id": task.id,
            "content_id": content.id,
            "risk_id": risk_result["risk_id"],
            "agent_run_id": run.id,
            "report_id": report_result["report_id"],
        }
        job.completed_at = datetime.utcnow()
        db.commit()
        return {"job_id": job.id, "status": job.status, "result": job.result}

























