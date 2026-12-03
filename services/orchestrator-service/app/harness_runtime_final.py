"""Production-oriented V2 Harness/MCP orchestration runtime.

It provides explicit routing, checkpointed events, idempotency, bounded
retries, context budgets, MCP calls and local trace spans.  Search/knowledge/
report routes are MCP-only; the legacy Celery/AgentCollaboration path is not a
runtime fallback.
"""
from __future__ import annotations

import asyncio
import copy
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4
from urllib.parse import urlparse

from pydantic import BaseModel, Field
from tenacity import AsyncRetrying, retry_if_exception_type, stop_after_attempt, wait_random_exponential

APP_DIR = Path(__file__).resolve().parent
# app/ -> orchestrator-service/ -> services/ -> repository root.  Keeping
# this at parents[2] makes local runs and the Docker image resolve to the same
# project root (`MindVision_V1.0` / `/workspace`).
ROOT = APP_DIR.parents[2]
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))
from harness_context_final import ContextBudget, compact_context  # noqa: E402
from mcp_runtime import MCPToolRuntime  # noqa: E402
from otel_runtime import start_trace  # noqa: E402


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

    def as_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "run_id": self.run_id,
            "seq": self.seq,
            "event": self.event,
            "node": self.node,
            "payload": self.payload,
            "timestamp": self.timestamp,
        }


class HarnessRuntime:
    TERMINAL = {"completed", "failed"}

    def __init__(self, checkpoint_dir: Path | None = None):
        self.runs: dict[str, dict[str, Any]] = {}
        self.events: dict[str, list[Event]] = {}
        self.queues: dict[str, list[asyncio.Queue]] = {}
        self.lock = asyncio.Lock()
        self.checkpoint_dir = checkpoint_dir or ROOT / "data" / "runtime-checkpoints"
        self.checkpoint_dir.mkdir(parents=True, exist_ok=True)
        # MCP is the V2 production boundary.  The URLs are resolved inside
        # the API container, so callers only need to opt into V2 and never
        # need to know the Docker service names.
        self.default_mcp_servers = {
            "search": os.getenv("MINDVISION_SEARCH_MCP_URL", "http://search-mcp:8101/mcp"),
            "knowledge": os.getenv("MINDVISION_KNOWLEDGE_MCP_URL", "http://knowledge-mcp:8102/mcp"),
            "report": os.getenv("MINDVISION_REPORT_MCP_URL", "http://report-mcp:8103/mcp"),
        }
        self._load_checkpoints()

    @staticmethod
    def route(payload: dict[str, Any]) -> TaskRoute:
        requested = payload.get("task_type") or payload.get("route")
        kind = requested if requested in {"direct", "knowledge", "search_verify", "multi_agent"} else (
            "multi_agent" if payload.get("workflow_type") == "verification" else
            ("search_verify" if payload.get("use_search", True) else "knowledge")
        )
        tools = {
            "direct": [],
            "knowledge": ["hybrid_search"],
            # Both user-facing workflows end in the Report MCP.  Keeping
            # report persistence in the route contract prevents a successful
            # sentiment/search run from finishing without PDF/HTML artifacts.
            "search_verify": ["web_search", "hybrid_search", "save_report"],
            "multi_agent": ["web_search", "hybrid_search", "save_report"],
        }[kind]
        return TaskRoute(task_type=kind, required_tools=tools, reason="explicit route" if requested else "payload policy")

    @staticmethod
    def _safe_payload(payload: dict[str, Any]) -> dict[str, Any]:
        def clean(value: Any) -> Any:
            if isinstance(value, dict):
                return {k: ("[REDACTED]" if any(word in str(k).lower() for word in ("api_key", "apikey", "token", "secret", "authorization")) else clean(v)) for k, v in value.items()}
            if isinstance(value, list):
                return [clean(v) for v in value]
            return value
        return clean(payload)

    def _load_checkpoints(self) -> None:
        for path in self.checkpoint_dir.glob("*.json"):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                run_id = data["run_id"]
                self.runs[run_id] = data
                self.events[run_id] = [Event(run_id, item["seq"], item["event"], item.get("payload"), item.get("node")) for item in data.get("events", [])]
            except (OSError, ValueError, KeyError, TypeError):
                continue

    async def _persist(self, run_id: str) -> None:
        data = self.snapshot(run_id)
        data["events"] = [event.as_dict() for event in self.events.get(run_id, [])]
        await asyncio.to_thread((self.checkpoint_dir / f"{run_id}.json").write_text, json.dumps(data, ensure_ascii=False, indent=2), "utf-8")

    async def emit(self, run_id: str, name: str, payload: dict[str, Any] | None = None, node: str | None = None) -> Event:
        async with self.lock:
            event = Event(run_id, len(self.events.setdefault(run_id, [])) + 1, name, payload, node)
            self.events[run_id].append(event)
            record = self.runs.get(run_id)
            if record is not None:
                record["last_event"] = name
                record["last_event_at"] = event.timestamp
                if name == "run.completed":
                    record["current_node"] = "complete"
                elif name == "run.failed":
                    record["current_node"] = "failed"
                elif name == "run.interrupted":
                    record["current_node"] = "human_review"
                elif node:
                    record["current_node"] = node
            for queue in self.queues.get(run_id, []):
                queue.put_nowait(event)
        await self._persist(run_id)
        return event

    async def create(self, payload: dict[str, Any]) -> dict[str, Any]:
        # Normalize every V2 request to the Harness/MCP contract.  Legacy
        # Celery/LangGraph execution is intentionally not selected here.
        payload = copy.deepcopy(payload)
        payload.setdefault("mcp_enabled", os.getenv("MINDVISION_MCP_ENABLED", "true").lower() not in {"0", "false", "no"})
        payload.setdefault("mcp_servers", copy.deepcopy(self.default_mcp_servers))
        idempotency_key = str(payload.get("idempotency_key") or "").strip()
        if idempotency_key:
            for record in self.runs.values():
                if record.get("idempotency_key") == idempotency_key:
                    return self.snapshot(record["run_id"])
        run_id, trace_id = f"run_{uuid4().hex}", f"trace_{uuid4().hex}"
        route = self.route(payload)
        record: dict[str, Any] = {
            "run_id": run_id,
            "trace_id": trace_id,
            "status": "queued",
            "route": route.model_dump(),
            "payload": copy.deepcopy(payload),
            "payload_safe": self._safe_payload(payload),
            "idempotency_key": idempotency_key or None,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "result": None,
            "metrics": {"attempts": 0, "mcp_calls": 0},
        }
        self.runs[run_id] = record
        self.events[run_id] = []
        await self.emit(run_id, "run.started", {"route": route.model_dump()})
        asyncio.create_task(self.execute(run_id))
        return self.snapshot(run_id)

    async def execute(self, run_id: str) -> None:
        record = self.runs[run_id]
        route = TaskRoute.model_validate(record["route"])
        payload = record["payload"]
        record["status"] = "running"
        trace = start_trace(run_id, record["trace_id"], route=route.task_type)
        started = time.perf_counter()
        await self.emit(run_id, "planning.completed", {"route": route.model_dump()}, "router")
        try:
            if payload.get("require_human_review") and not record.get("human_decision"):
                record["status"] = "interrupted"
                record["interrupt"] = [{"type": "human_review", "message": "Approve this run to continue.", "run_id": run_id}]
                await self.emit(run_id, "run.interrupted", {"interrupt": record["interrupt"]})
                return
            with trace.span("context.compact"):
                evidence = payload.get("evidence") or payload.get("contents") or []
                context = compact_context(
                    system=str(payload.get("system_prompt") or "MindVision V2 orchestration"),
                    working=str(payload.get("query") or ""),
                    evidence=evidence if isinstance(evidence, list) else [],
                    budget=ContextBudget(max_chars=int(payload.get("context_max_chars") or 12_000)),
                )
            record["context"] = {k: context[k] for k in ("chars", "estimated_tokens", "budget_tokens", "content_hash")}
            record["metrics"]["context_tokens"] = context["estimated_tokens"]
            await self.emit(run_id, "context.compacted", record["context"], "context")
            await self.emit(run_id, "node.started", {"route": route.task_type}, "runtime")
            result: dict[str, Any]
            attempts = 0
            with trace.span("route.execute", task_type=route.task_type):
                async def invoke() -> dict[str, Any]:
                    if route.task_type == "direct":
                        return {"status": "completed", "summary": payload.get("query", ""), "route_history": ["router", "direct"], "tool_history": []}
                    servers = payload.get("mcp_servers") or self.default_mcp_servers
                    if route.required_tools and not payload.get("mcp_enabled", True):
                        raise RuntimeError("V2 Harness requires MCP for this route; set mcp_enabled=true")
                    if not route.required_tools:
                        return {"status": "completed", "summary": payload.get("query", ""), "route_history": ["router", "direct"], "tool_history": []}

                    # Search/knowledge calls run first.  The report tool is
                    # called afterwards with the evidence envelope, run ID and
                    # idempotency key, making report persistence a first-class
                    # MCP side effect rather than a legacy post-processing job.
                    async def on_mcp_event(name: str, event_payload: dict[str, Any], node: str) -> None:
                        await self.emit(run_id, name, event_payload, node)

                    search_tools = [tool for tool in route.required_tools if tool != "save_report"]
                    with trace.span("mcp.call", tools=len(route.required_tools)):
                        calls = await MCPToolRuntime().call_for_route(
                            servers,
                            search_tools,
                            {**payload, "run_id": run_id},
                            float(payload.get("timeout_seconds") or 20),
                            event_callback=on_mcp_event,
                            attempt=attempts,
                        )
                        failed_search_calls = [call for call in calls if call.get("is_error")]
                        if failed_search_calls:
                            details = "; ".join(
                                f"{call.get('tool')}: {call.get('error') or 'tool returned an error'}"
                                for call in failed_search_calls
                            )
                            raise RuntimeError(f"MCP tool failed: {details}")
                        if "save_report" in route.required_tools:
                            report = self._build_report(run_id, route, payload, calls)
                            report_calls = await MCPToolRuntime().call_for_route(
                                servers,
                                ["save_report"],
                                {
                                    **payload,
                                    "run_id": run_id,
                                    "report": report,
                                    "idempotency_key": payload.get("idempotency_key") or f"{run_id}:save_report",
                                },
                                float(payload.get("timeout_seconds") or 20),
                                event_callback=on_mcp_event,
                                attempt=attempts,
                            )
                            calls.extend(report_calls)
                    failed_calls = [
                        call for call in calls if call.get("is_error")
                    ]
                    if failed_calls:
                        details = "; ".join(
                            f"{call.get('tool')}: {call.get('error') or 'tool returned an error'}"
                            for call in failed_calls
                        )
                        raise RuntimeError(f"MCP tool failed: {details}")
                    record["metrics"]["mcp_calls"] = len(calls)
                    return {
                        "status": "completed",
                        "summary": payload.get("query", ""),
                        "route_history": ["router", route.task_type, "mcp"],
                        "tool_history": calls,
                        "report": self._build_report(run_id, route, payload, calls),
                    }

                max_attempts = max(1, int(payload.get("max_attempts") or 1))
                async for attempt in AsyncRetrying(
                    stop=stop_after_attempt(max_attempts),
                    wait=wait_random_exponential(multiplier=0.1, max=2),
                    retry=retry_if_exception_type((TimeoutError, asyncio.TimeoutError)),
                    reraise=True,
                ):
                    with attempt:
                        attempts += 1
                        result = await asyncio.wait_for(invoke(), timeout=float(payload.get("timeout_seconds") or 120))
            record["metrics"]["attempts"] = attempts
            record["metrics"]["latency_ms"] = round((time.perf_counter() - started) * 1000, 3)
            record["trace"] = {"attributes": trace.attributes, "spans": trace.spans}
            record["result"], record["status"] = result, str(result.get("status") or "completed")
            await self.emit(run_id, "node.finished", {"status": record["status"], "metrics": record["metrics"]}, "runtime")
            await self.emit(run_id, "run.completed", {"status": record["status"], "trace_id": record["trace_id"]})
        except Exception as exc:
            record["metrics"]["latency_ms"] = round((time.perf_counter() - started) * 1000, 3)
            record["trace"] = {"attributes": trace.attributes, "spans": trace.spans}
            record["status"] = "failed"
            record["result"] = {"status": "failed", "error_type": type(exc).__name__, "error": str(exc)}
            await self.emit(run_id, "run.failed", record["result"])

    async def resume(self, run_id: str, decision: Any) -> dict[str, Any]:
        record = self.runs.get(run_id)
        if not record:
            raise KeyError(run_id)
        if record.get("status") != "interrupted":
            raise ValueError("run is not waiting for human review")
        record["human_decision"] = decision
        record["status"] = "completed"
        record["result"] = {"status": "completed", "human_decision": decision}
        await self.emit(run_id, "run.resumed", {"decision": decision})
        await self.emit(run_id, "run.completed", {"status": "completed", "resumed": True})
        return self.snapshot(run_id)

    @staticmethod
    def _build_report(run_id: str, route: TaskRoute, payload: dict[str, Any], calls: list[dict[str, Any]]) -> dict[str, Any]:
        """Create a grounded, reader-facing report envelope for Report MCP.

        The MCP tool history remains available for audit, but the report also
        normalizes the actual search payload into source cards, full captured
        text, a timeline, claim/source links, and explicit data gaps.  This
        keeps the PDF useful to a reviewer without inventing social metrics.
        """
        query = str(payload.get("query") or payload.get("input") or "").strip()

        def decoded(call: dict[str, Any]) -> list[Any]:
            values: list[Any] = []
            if call.get("structured_content") is not None:
                values.append(call.get("structured_content"))
            for item in call.get("content") or []:
                if isinstance(item, str):
                    try:
                        values.append(json.loads(item))
                    except (TypeError, ValueError):
                        continue
                elif isinstance(item, dict):
                    embedded = item.get("text")
                    if isinstance(embedded, str):
                        try:
                            values.append(json.loads(embedded))
                            continue
                        except (TypeError, ValueError):
                            pass
                    values.append(item)
                elif isinstance(item, list):
                    values.append(item)
            return values

        def text(value: Any, limit: int = 16000) -> str:
            value = "" if value is None else str(value)
            if len(value) <= limit:
                return value
            return value[:limit] + f"\n\n[原文超过 {limit} 字符，剩余内容保留在 JSON tool_history 中]"

        def domain(value: Any) -> str:
            try:
                return urlparse(str(value)).netloc.lower().split(":", 1)[0]
            except (TypeError, ValueError):
                return ""

        def query_terms(value: str) -> tuple[set[str], set[str]]:
            normalized = re.sub(r"\s+", "", value or "").lower()
            entities = {
                token
                for token in re.findall(r"[a-z0-9][a-z0-9_-]{2,}", normalized)
                # Years are temporal context, not discriminative entities;
                # numeric identifiers such as 12306 remain usable.
                if not (token.isdigit() and len(token) == 4 and 1900 <= int(token) <= 2100)
            }
            cjk = "".join(re.findall(r"[\u4e00-\u9fff]", normalized))
            generic = {"消息", "新闻", "最新", "分析", "平台", "关于", "能够", "可以", "是否", "这个", "如何", "什么"}
            phrases = {cjk[index:index + 2] for index in range(len(cjk) - 1)} - generic
            return entities, phrases

        query_entities, query_phrases = query_terms(query)

        def relevance(value: Any, score: Any = None) -> tuple[bool, int, str]:
            haystack = re.sub(r"\s+", "", str(value or "")).lower()
            entity_hits = sorted(token for token in query_entities if token in haystack)
            phrase_hits = sorted(token for token in query_phrases if token in haystack)
            passed = bool(entity_hits) or len(phrase_hits) >= 2
            basis = f"实体命中={','.join(entity_hits) or '无'}；短语命中={','.join(phrase_hits[:8]) or '无'}；score={score if score is not None else '未记录'}"
            return passed, len(entity_hits) + len(phrase_hits), basis

        evidence_items: list[dict[str, Any]] = []
        knowledge_items: list[dict[str, Any]] = []
        excluded_knowledge_items: list[dict[str, Any]] = []
        seen_urls: set[str] = set()
        for call in calls:
            tool = str(call.get("tool") or "")
            for value in decoded(call):
                if not isinstance(value, dict):
                    continue
                rows = value.get("results") if isinstance(value.get("results"), list) else []
                if tool in {"web_search", "search_news"}:
                    for row in rows:
                        if not isinstance(row, dict):
                            continue
                        url = str(row.get("url") or row.get("source_url") or row.get("link") or "").strip()
                        if not url or url in seen_urls:
                            continue
                        seen_urls.add(url)
                        raw = row.get("raw") if isinstance(row.get("raw"), dict) else {}
                        evidence_items.append({
                            "title": str(row.get("title") or raw.get("title") or "未命名来源"),
                            "url": url,
                            "domain": domain(url),
                            "published_date": row.get("published_date") or row.get("date") or raw.get("date"),
                            "published_date_source": row.get("published_date_source") or "provider_declared",
                            "provider": value.get("provider") or call.get("server") or "未记录",
                            "source_type": row.get("source_type") or "webpage",
                            "score": row.get("score"),
                            "content": text(row.get("content") or raw.get("content") or ""),
                            "evidence_basis": "Search MCP 实际返回的网页原文",
                        })
                if tool in {"hybrid_search", "get_evidence", "get_document"} or value.get("document_id"):
                    if value.get("document_id") or value.get("text"):
                        item = {
                            "document_id": value.get("document_id"),
                            "chunk_id": value.get("chunk_id"),
                            "source": value.get("source") or "knowledge_base",
                            "score": value.get("score"),
                            "rank": value.get("rank"),
                            "retrieval_stage": value.get("retrieval_stage"),
                            "text": text(value.get("text") or "", 8000),
                        }
                        matched, relevance_score, relevance_basis = relevance(item["text"], item.get("score"))
                        item["relevance_status"] = "matched" if matched else "excluded"
                        item["relevance_score"] = relevance_score
                        item["relevance_basis"] = relevance_basis
                        if matched:
                            knowledge_items.append(item)
                        else:
                            item["exclusion_reason"] = "未通过主题相关性门槛；原始响应仍保留在 tool_history"
                            excluded_knowledge_items.append(item)

        source_urls = [item["url"] for item in evidence_items]
        domains = sorted({item["domain"] for item in evidence_items if item.get("domain")})
        government_domains = [item for item in domains if item.endswith(".gov.cn") or ".gov." in item]
        # A host name alone does not prove that the page is first-party: a
        # government-domain relay may quote an official account.  Only
        # explicit provider metadata may establish first-party status.
        explicit_official_items = [
            item for item in evidence_items
            if item.get("is_official") is True
            or item.get("official") is True
            or str(item.get("source_type") or "").lower() in {"official", "first_party", "government_primary"}
        ]
        official_domains = sorted({item.get("domain") for item in explicit_official_items if item.get("domain")})
        retrieved_dates = sorted({str(item["published_date"]) for item in evidence_items if item.get("published_date")})
        verification_terms = ("辟谣", "不实", "错误消息", "谣言", "无法", "不存在")
        risk_terms = ("第三方", "收费", "诈骗", "个人信息", "诱导", "加速包")
        relevant_segments: list[str] = []
        for item in evidence_items:
            title = str(item.get("title") or "")
            content = str(item.get("content") or "")
            matched, relevance_score, relevance_basis = relevance(f"{title}\n{content}")
            item["relevance_status"] = "matched" if matched else "excluded"
            item["relevance_score"] = relevance_score
            item["relevance_basis"] = relevance_basis
            if matched:
                segments = [title] + [segment for segment in re.split(r"[。！？；\n]", content) if relevance(segment)[0]]
                item["verification_signal"] = any(term in segment for segment in segments for term in verification_terms)
                relevant_segments.extend(segments)
            else:
                item["verification_signal"] = False
        verification_signal = any(term in segment for segment in relevant_segments for term in verification_terms)
        risk_signals = [term for term in risk_terms if any(term in segment for segment in relevant_segments)]
        relevant_evidence = [item for item in evidence_items if relevance(f"{item.get('title', '')}\n{item.get('content', '')}")[0]]
        relevant_domains = sorted({item["domain"] for item in relevant_evidence if item.get("domain")})
        dates = sorted({str(item["published_date"]) for item in relevant_evidence if item.get("published_date")})
        relevant_explicit_official_items = [
            item for item in relevant_evidence
            if item.get("is_official") is True
            or item.get("official") is True
            or str(item.get("source_type") or "").lower() in {"official", "first_party", "government_primary"}
        ]
        relevant_official_domains = sorted({item.get("domain") for item in relevant_explicit_official_items if item.get("domain")})
        source_signals = [item for item in relevant_evidence if item.get("verification_signal") is True]
        signal_domains = sorted({item["domain"] for item in source_signals if item.get("domain")})
        requested_workflow = str(payload.get("workflow_type") or "").strip().lower()
        # The explicit user-facing workflow wins over the internal route name:
        # sentiment also uses search_verify for collection, but must not be
        # presented as a truth-verification report.
        is_verification = requested_workflow == "verification" or (
            not requested_workflow and route.task_type in {"multi_agent", "search_verify"}
        )
        report_kind = "verification" if is_verification else "opinion"
        if is_verification and verification_signal:
            verdict = (
                "检索到相关来源包含辟谣或否定表述；单一来源不足以形成自动真假裁决，仍需一手官方原文或人工复核。"
                if len(signal_domains) < 2
                else "至少两个独立相关来源均包含辟谣或否定表述；这只是来源层面的方向信号，不构成自动真假裁决，仍需一手官方原文或人工复核。"
            )
        elif is_verification:
            verdict = "当前来源不足以形成确定真假结论，建议补充官方来源和原始发布页面。"
        else:
            verdict = "已完成多源检索与证据整理；当前数据包未包含平台互动量，不能据此估算完整声量或情绪占比。"
        cross_source = "至少两个独立域名来源均含相关辟谣/否定表述" if len(signal_domains) >= 2 else "单一来源、无相关方向信号或方向不一致，需人工复核"
        relevant_urls = [item["url"] for item in relevant_evidence]
        claim_sources = [{"claim": query or "用户输入主张", "source_urls": relevant_urls, "coverage": 1.0 if relevant_urls else 0.0, "coverage_basis": "仅统计通过主题相关性门槛的实际 URL；不代表事实已被证实", "coverage_type": "retrieval_relevance", "source_relation": "标题/正文与主张相关；是否一手来源仍需人工核验"}]
        timeline = [
            {"time": item.get("published_date") or "未记录发布时间", "event": item.get("title"), "source_url": item.get("url"), "note": "检索结果声明的发布时间；未做独立时间校验"}
            for item in relevant_evidence if item.get("published_date")
        ]
        timeline.sort(key=lambda item: str(item.get("time")))
        source_stats = {
            "source_count": len(relevant_evidence),
            "retrieved_source_count": len(evidence_items),
            "relevant_source_count": len(relevant_evidence),
            "unique_domain_count": len(relevant_domains),
            "domains": relevant_domains,
            "retrieved_unique_domain_count": len(domains),
            "retrieved_domains": domains,
            "relevant_unique_domain_count": len(relevant_domains),
            "relevant_domains": relevant_domains,
            "government_domain_count": len([item for item in government_domains if item in relevant_domains]),
            "government_domain_ratio": round(len([item for item in government_domains if item in relevant_domains]) / len(relevant_domains), 3) if relevant_domains else 0.0,
            "retrieved_government_domain_ratio": round(len(government_domains) / len(domains), 3) if domains else 0.0,
            "official_domain_count": len(relevant_official_domains),
            "official_source_ratio": round(len(relevant_official_domains) / len(relevant_domains), 3) if relevant_domains and relevant_explicit_official_items else None,
            "official_source_ratio_basis": "仅统计供应商明确标记的一手来源；域名规则和政府转载/转述页面不等同于一手官方来源",
            "published_dates": dates,
            "retrieved_published_dates": retrieved_dates,
            "cross_source_consistency": cross_source,
        }
        propagation = {
            "status": "not_collected",
            "message": "当前 Search MCP 没有返回点赞、评论、转发、阅读量或平台传播链路字段，报告不进行估算。",
            "available": {"source_count": len(relevant_evidence), "retrieved_source_count": len(evidence_items), "domain_count": len(relevant_domains), "published_dates": dates},
        }
        sentiment = {
            "status": "not_collected",
            "message": "当前证据包不含可审计的评论样本，不能生成情绪比例或人群画像。",
        }
        forecast = {
            "horizon": "未来 24-72 小时（定性）",
            "assessment": "若原始内容仍在社交平台扩散，相关机构应持续发布可核验说明并提醒用户使用官方渠道；由于缺少传播量序列，本预测不包含概率或阅读量数值。",
            "risk_signals": risk_signals,
        }
        report_pending = "save_report" in route.required_tools and not any(call.get("tool") == "save_report" for call in calls)
        tool_call_count = len(calls) + (1 if report_pending else 0)
        title = "真假研判报告" if is_verification else "舆情分析报告"
        generated_at = datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M")
        # Markdown/HTML/PDF are management deliverables.  Runtime identifiers,
        # MCP calls and internal routing remain in JSON tool_history/audit data,
        # but are deliberately not shown in the reader-facing report.
        lines = [
            f"# MindVision V2 {title}", "",
            "> 本报告面向管理层，聚焦事实判断、舆情态势、证据边界与处置建议。系统运行记录保留在审计 JSON 中，不写入本报告。", "",
            "## 一、管理摘要", "",
            f"- 分析主题/核验主张：{query or '未提供'}",
            f"- 生成时间：{generated_at}",
            f"- 可核验相关来源：{len(relevant_evidence)} 个网页来源，覆盖 {len(relevant_domains)} 个域名",
            f"- 初步结论：{verdict}", "",
            "## 二、核心结论与处置判断", "", f"**初步结论：** {verdict}", "",
            f"**来源一致性：** {cross_source}。",
            f"**风险信号：** {', '.join(risk_signals) if risk_signals else '当前证据未识别到预设风险词，仍需结合原始页面复核。'}", "",
            "## 三、关键事实与证据", "",
        ]
        if relevant_evidence:
            for index, item in enumerate(relevant_evidence, 1):
                lines.extend([f"### 3.{index} {item['title']}", f"- 来源：{item.get('domain') or '未解析'}", f"- 发布时间：{item.get('published_date') or '未记录'}", f"- 原文链接：{item['url']}", "", "**原文摘录：**", item.get("content") or "来源未返回正文", ""])
        else:
            lines.extend(["当前 Search MCP 未返回可展示的网页正文。", ""])
        official_ratio_line = (f"- 一手官方来源占比：{source_stats['official_source_ratio']:.1%}" if source_stats['official_source_ratio'] is not None else "- 一手官方来源占比：未判定（政府转载/转述页面不等同于一手官方来源）")
        lines.extend(["## 四、来源画像与交叉印证", "", f"- 相关唯一域名：{len(relevant_domains)} 个（{', '.join(relevant_domains) if relevant_domains else '未记录'}）", f"- 相关来源中的政府域名占比：{source_stats['government_domain_ratio']:.1%}", official_ratio_line, f"- 来源发布时间：{', '.join(dates) if dates else '未记录'}", f"- 交叉印证判断：{cross_source}", ""])
        lines.extend(["## 五、事件时间线（基于来源发布时间）", ""])
        lines.extend([f"- {item['time']}：{item['event']}（{item.get('source_url') or '无 URL'}；{item['note']}）" for item in timeline] or ["- 未获得可排序的发布时间。"])
        lines.extend(["", "## 六、传播态势与公众反应", "", f"- 传播数据：{propagation['message']}", f"- 当前可确认范围：{len(relevant_evidence)} 个相关来源、{len(relevant_domains)} 个域名。", f"- 情绪与人群：{sentiment['message']}", ""])
        lines.extend(["## 七、主张—来源对应", ""])
        for claim in claim_sources:
            lines.extend([f"- 主张：{claim['claim']}", f"  - 检索关联覆盖率：{claim['coverage']:.0%}（不代表事实已被证实）", f"  - 绑定来源：{', '.join(claim['source_urls']) if claim['source_urls'] else '无'}", ""])
        if knowledge_items:
            lines.extend(["## 八、补充背景资料", ""])
            lines.extend([f"- {item.get('text') or '无正文'}" for item in knowledge_items[:12]])
            lines.append("")
        lines.extend(["## 九、风险态势、预测与管理建议", "", f"- 预测窗口：{forecast['horizon']}", f"- 趋势判断：{forecast['assessment']}", f"- 重点风险信号：{', '.join(forecast['risk_signals']) if forecast['risk_signals'] else '未记录'}", "", "**建议动作：**", "- 优先核对并引用一手官方原文，统一对外解释口径。", "- 若话题仍在扩散，持续跟踪平台传播量与评论样本，避免仅凭单条报道判断整体态势。", "- 对涉及收费、个人信息或购票服务的内容，及时提示公众使用官方渠道并保留可核验链接。", ""])
        lines.extend(["## 十、数据边界", "", "- 本报告不会用占位数据补齐阅读量、评论量、转发量或情绪比例。", "- 发布时间来自供应商声明字段，重要结论应回到原始 URL 复核。", "- 系统运行轨迹、工具调用耗时和完整原始响应不在管理报告中展示，留存于内部审计 JSON。"])
        return {
            "schema_version": "mindvision.report.v2.rich",
            "run_id": run_id, "route": route.task_type, "query": query,
            "workflow_type": report_kind, "report_kind": report_kind,
            "title": title, "summary": verdict, "verdict": verdict, "source_urls": source_urls,
            "evidence_items": evidence_items, "knowledge_evidence": knowledge_items, "excluded_knowledge_evidence": excluded_knowledge_items,
            "evidence_scope": (
                "multi_source_directional_signal" if len(signal_domains) >= 2
                else "multi_source_relevant" if len(relevant_domains) >= 2
                else "single_source_preliminary" if relevant_evidence
                else "no_relevant_source"
            ),
            "timeline_kind": "source_publication",
            "officiality": "first_party_domain" if relevant_official_domains else ("government_domain_relay" if any(item in relevant_domains for item in government_domains) else "unknown"),
            "source_stats": source_stats, "timeline": timeline, "claim_sources": claim_sources,
            "propagation": propagation, "sentiment": sentiment, "forecast": forecast,
            "tool_call_count": tool_call_count, "tool_history": calls, "markdown": "\n".join(lines), "generated_at": datetime.now(timezone.utc).isoformat(),
        }

    def snapshot(self, run_id: str) -> dict[str, Any]:
        if run_id not in self.runs:
            raise KeyError(run_id)
        record = self.runs[run_id]
        data = {k: copy.deepcopy(v) for k, v in record.items() if k not in {"payload"}}
        data["payload"] = copy.deepcopy(record.get("payload_safe") or {})
        # Include the safe event envelope so a disconnected UI can rebuild the
        # run graph without relying on a live SSE connection.  Tool content is
        # never copied into events; only status/latency/source counts are kept.
        data["events"] = [event.as_dict() for event in self.events.get(run_id, [])]
        return data

    def metrics(self) -> dict[str, Any]:
        records = list(self.runs.values())
        latencies = sorted(float(item.get("metrics", {}).get("latency_ms", 0)) for item in records if item.get("metrics", {}).get("latency_ms") is not None)
        completed = sum(item.get("status") == "completed" for item in records)
        p95_index = max(0, int(len(latencies) * 0.95) - 1) if latencies else 0
        return {
            "runs": len(records),
            "task_success_rate": round(completed / len(records), 4) if records else 0.0,
            "p50_latency_ms": round(latencies[(len(latencies) - 1) // 2], 3) if latencies else 0.0,
            "p95_latency_ms": round(latencies[p95_index], 3) if latencies else 0.0,
            "retry_attempts": sum(int(item.get("metrics", {}).get("attempts", 0)) for item in records),
            "mcp_calls": sum(int(item.get("metrics", {}).get("mcp_calls", 0)) for item in records),
        }
