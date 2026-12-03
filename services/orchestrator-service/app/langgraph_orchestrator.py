from __future__ import annotations

import json
import operator
import os
import re
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Annotated, Any, TypedDict
from urllib.parse import urlsplit

from agent_prompts import AGENT_PROMPTS, build_langchain_prompt, prompt_inventory, prompt_keys_by_group
from forum_adapter import ForumEngineAdapter
from insight_adapter import InsightEngineAdapter
from knowledge_base import LocalKnowledgeBase, build_knowledge_tool
from media_adapter import MediaEngineAdapter
from query_adapter import QueryEngineAdapter


@dataclass
class GraphTurn:
    agent: str
    role: str
    status: str
    summary: str
    prompt_key: str
    tools: list[str]
    output: dict[str, Any] = field(default_factory=dict)
    timestamp: str = field(default_factory=lambda: datetime.utcnow().isoformat(timespec="seconds") + "Z")


class AgentGraphState(TypedDict, total=False):
    query: str
    workflow_type: str
    payload: dict[str, Any]
    contents: list[dict[str, Any]]
    risks: list[dict[str, Any]]
    reports: list[dict[str, Any]]
    knowledge_context: str
    research_snapshot: dict[str, Any]
    turns: Annotated[list[dict[str, Any]], operator.add]
    workflow_phases: Annotated[list[dict[str, Any]], operator.add]
    verification_scores: Annotated[list[dict[str, Any]], operator.add]
    strategy: dict[str, Any]
    forum: dict[str, Any]
    forum_log: str
    report_inputs: dict[str, Any]
    document_ir: dict[str, Any]
    human_review: dict[str, Any]
    quality_result: dict[str, Any]
    quality_retry_count: int
    final_status: str



def _canonical_source_url(value: Any) -> str:
    raw = str(value or "").strip()
    try:
        parsed = urlsplit(raw)
        host = (parsed.hostname or parsed.netloc).lower()
        if host.startswith("www."):
            host = host[4:]
        path = parsed.path.rstrip("/") or "/"
        return f"{parsed.scheme.lower()}://{host}{path}{('?' + parsed.query) if parsed.query else ''}"
    except Exception:
        return raw.rstrip("/").lower()

class LangGraphAgentOrchestrator:
    """LangGraph state-machine orchestration for MindVision agents."""

    def __init__(self) -> None:
        self.max_reflections = int(os.getenv("AGENT_COLLABORATION_MAX_REFLECTIONS", "1"))
        self.context_result_limit = int(os.getenv("AGENT_CONTEXT_RESULT_LIMIT", "10"))
        self.knowledge_top_k = int(os.getenv("KNOWLEDGE_BASE_TOP_K", "5"))
        try:
            self.llm_max_concurrency = max(1, int(os.getenv("AGENT_LLM_MAX_CONCURRENCY", "4")))
        except ValueError:
            self.llm_max_concurrency = 4
        try:
            self.json_retry_attempts = max(0, int(os.getenv("AGENT_JSON_REPAIR_RETRIES", "1")))
        except ValueError:
            self.json_retry_attempts = 1
        try:
            self.json_retry_max_tokens = max(128, int(os.getenv("AGENT_JSON_RETRY_MAX_TOKENS", "768")))
        except ValueError:
            self.json_retry_max_tokens = 768

    def available(self) -> tuple[bool, str]:
        try:
            import langchain_core  # noqa: F401
            import langgraph  # noqa: F401
        except Exception as exc:
            return False, str(exc)
        return True, "available"

    def run(
        self,
        payload: dict[str, Any],
        contents: list[dict[str, Any]] | None = None,
        risks: list[dict[str, Any]] | None = None,
        reports: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        available, reason = self.available()
        if not available:
            return {
                "status": "dependency_missing",
                "collaboration_mode": "langgraph-unavailable",
                "missing_dependency": reason,
                "required_packages": ["langgraph", "langchain-core", "langchain", "langchain-openai"],
            }

        workflow_type = self._normalize_workflow_type(payload)
        if workflow_type == "verification":
            return self._run_verification_graph(payload, contents or [], risks or [], reports or [])
        return self._run_opinion_graph(payload, contents or [], risks or [], reports or [])

    def preview(self, query: str, workflow_type: str = "opinion") -> dict[str, Any]:
        normalized = self._normalize_workflow_type({"workflow_type": workflow_type})
        nodes = (
            [
                "prepare_context",
                "task_planner",
                "fact_check_agent",
                "content_rationality_agent",
                "source_credibility_agent",
                "tamper_trace_agent",
                "aigc_detection_agent",
                "risk_content_agent",
                "propagation_risk_agent",
                "evidence_manager",
                "host_discussion",
                "human_review",
                "verification_document_ir",
                "report_quality_check",
                "report_ready",
            ]
            if normalized == "verification"
            else [
                "prepare_context",
                "query_agent",
                "media_agent",
                "insight_agent",
                "strategy",
                "deep_research",
                "forum",
                "integrate",
                "document_ir",
                "report_ready",
            ]
        )
        return {
            "query": query or "舆情风险",
            "workflow_type": normalized,
            "collaboration_mode": "langgraph",
            "nodes": nodes,
            "prompts": prompt_inventory(),
        }

    def _run_opinion_graph(
        self,
        payload: dict[str, Any],
        contents: list[dict[str, Any]],
        risks: list[dict[str, Any]],
        reports: list[dict[str, Any]],
    ) -> dict[str, Any]:
        from langgraph.graph import END, START, StateGraph

        query = self._clean_query(payload, "舆情风险")
        initial_state: AgentGraphState = {
            "query": query,
            "workflow_type": "opinion",
            "payload": payload,
            "contents": contents,
            "risks": risks,
            "reports": reports,
            "turns": [],
            "verification_scores": [],
            "quality_retry_count": 0,
            "workflow_phases": [
                self._phase("1", "用户提问", "FastAPI 主应用接收查询", ["FastAPI 主应用"], "done"),
                self._phase("2", "并行启动", "Query、Media、Insight 三个核心 Agent 进入图编排", ["LangGraph", "舆情分析核心 Agent"], "running"),
            ],
        }

        graph = StateGraph(AgentGraphState)
        graph.add_node("prepare_context", self._prepare_context)
        graph.add_node("query_agent", self._query_agent)
        graph.add_node("media_agent", self._media_agent)
        graph.add_node("insight_agent", self._insight_agent)
        graph.add_node("strategy", self._opinion_strategy)
        graph.add_node("deep_research", self._deep_research)
        graph.add_node("forum", self._forum)
        graph.add_node("integrate", self._integrate)
        graph.add_node("document_ir", self._opinion_document_ir)
        graph.add_node("report_ready", self._report_ready)

        graph.add_edge(START, "prepare_context")
        graph.add_edge("prepare_context", "query_agent")
        graph.add_edge("prepare_context", "media_agent")
        graph.add_edge("prepare_context", "insight_agent")
        graph.add_edge(["query_agent", "media_agent", "insight_agent"], "strategy")
        graph.add_edge("strategy", "deep_research")
        graph.add_edge("deep_research", "forum")
        graph.add_edge("forum", "integrate")
        graph.add_edge("integrate", "document_ir")
        graph.add_edge("document_ir", "report_ready")
        graph.add_edge("report_ready", END)

        state = graph.compile().invoke(initial_state, config={"max_concurrency": self.llm_max_concurrency})
        return self._build_response(state, query, "opinion")

    def _run_verification_graph(
        self,
        payload: dict[str, Any],
        contents: list[dict[str, Any]],
        risks: list[dict[str, Any]],
        reports: list[dict[str, Any]],
    ) -> dict[str, Any]:
        from langgraph.graph import END, START, StateGraph

        query = self._clean_query(payload, "待研判内容")
        initial_state: AgentGraphState = {
            "query": query,
            "workflow_type": "verification",
            "payload": payload,
            "contents": contents,
            "risks": risks,
            "reports": reports,
            "turns": [],
            "verification_scores": [],
            "quality_retry_count": 0,
            "workflow_phases": [
                self._phase("1", "用户提问", "接收新闻、链接、图片线索或待研判主题", ["FastAPI 主应用"], "done"),
                self._phase("2", "任务编排", "根据输入媒介、来源和风险信号选择必要的专业 Agent", ["Harness Routing Policy", "LangGraph"], "running"),
            ],
        }

        graph = StateGraph(AgentGraphState)
        graph.add_node("prepare_context", self._prepare_context)
        graph.add_node("task_planner", self._task_planner)
        graph.add_node("fact_check_agent", lambda state: self._verification_agent(state, "fact_check", "3.1"))
        graph.add_node("content_rationality_agent", lambda state: self._verification_agent(state, "content_rationality", "3.2"))
        graph.add_node("source_credibility_agent", lambda state: self._verification_agent(state, "source_credibility", "3.3"))
        graph.add_node("tamper_trace_agent", lambda state: self._verification_agent(state, "tamper_trace", "3.4"))
        graph.add_node("aigc_detection_agent", lambda state: self._verification_agent(state, "aigc_detection", "3.5"))
        graph.add_node("risk_content_agent", lambda state: self._verification_agent(state, "risk_content", "3.6"))
        graph.add_node("propagation_risk_agent", lambda state: self._verification_agent(state, "propagation_risk", "3.7"))
        graph.add_node("evidence_manager", self._evidence_manager)
        graph.add_node("host_discussion", self._verification_host_discussion)
        graph.add_node("human_review", self._human_review)
        graph.add_node("verification_document_ir", self._verification_document_ir)
        graph.add_node("report_quality_check", self._report_quality_check)
        graph.add_node("report_ready", self._report_ready)

        graph.add_edge(START, "prepare_context")
        graph.add_edge("prepare_context", "task_planner")
        verification_nodes = [
            "fact_check_agent",
            "content_rationality_agent",
            "source_credibility_agent",
            "tamper_trace_agent",
            "aigc_detection_agent",
            "risk_content_agent",
            "propagation_risk_agent",
        ]
        graph.add_conditional_edges(
            "task_planner",
            self._route_verification_specialists,
            {node: node for node in verification_nodes},
        )
        graph.add_edge(verification_nodes, "evidence_manager")
        graph.add_conditional_edges(
            "evidence_manager",
            self._route_after_evidence,
            {"host_discussion": "host_discussion", "report_ready": "report_ready"},
        )
        graph.add_conditional_edges(
            "host_discussion",
            self._route_after_host,
            {"human_review": "human_review", "verification_document_ir": "verification_document_ir"},
        )
        graph.add_edge("human_review", "verification_document_ir")
        graph.add_edge("verification_document_ir", "report_quality_check")
        graph.add_conditional_edges(
            "report_quality_check",
            self._route_after_quality,
            {
                "evidence_manager": "evidence_manager",
                "verification_document_ir": "verification_document_ir",
                "report_ready": "report_ready",
            },
        )
        graph.add_edge("report_ready", END)

        state = graph.compile().invoke(initial_state, config={"max_concurrency": self.llm_max_concurrency})
        return self._build_response(state, query, "verification")

    def _prepare_context(self, state: AgentGraphState) -> dict[str, Any]:
        kb = LocalKnowledgeBase(state.get("contents", []), state.get("risks", []), state.get("reports", []))
        build_knowledge_tool(kb)
        return {
            "knowledge_context": kb.as_context(state["query"], top_k=self.knowledge_top_k),
            "workflow_phases": [
                self._phase(
                    "KB",
                    "知识库检索",
                    "从本地内容、风险分析和历史报告中检索相似上下文",
                    ["LocalKnowledgeBase", "LangChain Tool Adapter"],
                    "done",
                )
            ],
        }

    def _query_agent(self, state: AgentGraphState) -> dict[str, Any]:
        payload = state.get("payload", {})
        use_search = bool(payload.get("use_search", True))
        if use_search and bool(payload.get("multi_source", True)):
            output = QueryEngineAdapter().search_multi({"query": state["query"], "max_results": int(payload.get("query_max_results") or payload.get("max_results") or 5), "providers": payload.get("search_providers") or payload.get("providers"), "tool": payload.get("query_tool") or "comprehensive_search", "start_date": payload.get("start_date"), "end_date": payload.get("end_date")})
        else:
            output = QueryEngineAdapter().search({"query": state["query"], "max_results": int(payload.get("max_results") or 7), "provider": payload.get("provider"), "tool": payload.get("query_tool") or "basic_search_news"})
        turn = self._turn("Query Agent", "query", output, state)
        return {"research_snapshot": self._research_snapshot(output, state["query"]), "turns": [asdict(turn)], "workflow_phases": [self._phase("3.1", "多源信息采集", "并行调用已配置搜索供应商，合并同一事件的重复报道并记录覆盖缺口", ["Query Agent", "Tavily", "Bocha", "Anspire"], turn.status)]}

    @staticmethod
    def _research_snapshot(output: dict[str, Any], query: str) -> dict[str, Any]:
        results = output.get("results") or []
        timeline = []
        reactions = {"basis": "source_text_proxy", "positive": 0, "negative": 0, "neutral": 0, "note": "未采集到平台评论或互动明细，情绪不能等同于全体群众态度"}
        for item in results:
            date = item.get("published_date") or "采集时可见（发布时间未提供）"
            text = f"{item.get('title') or ''} {item.get('content') or ''}"
            if any(term in text for term in ("质疑", "争议", "投诉", "担忧", "造假", "风险", "反对")):
                reactions["negative"] += 1
            elif any(term in text for term in ("支持", "回应", "澄清", "获悉", "认可")):
                reactions["positive"] += 1
            else:
                reactions["neutral"] += 1
            timeline.append({"time": date, "title": item.get("title"), "url": item.get("url"), "providers": item.get("providers") or [], "time_precision": "published_date" if item.get("published_date") else "observed_at"})
        timeline.sort(key=lambda row: str(row.get("time")))
        metric = output.get("engagement_metrics") or {"available": False, "status": "not_provided"}
        return {"query": query, "source_count": output.get("source_count", len(results)), "duplicate_merged_count": output.get("duplicate_merged_count", 0), "providers_attempted": output.get("providers_attempted", []), "providers_succeeded": output.get("providers_succeeded", []), "domain_distribution": output.get("domain_distribution", {}), "date_range": output.get("date_range", {}), "timeline": timeline, "reaction_signals": reactions, "engagement_metrics": metric, "situation": {"level": "初步观察", "basis": "多源报道数量、来源覆盖和文本信号", "evidence_count": len(results)}, "forecast": {"horizon": "未来24-72小时", "confidence": "低-中", "method": "基于当前可见报道与时间线外推；不是平台热度预测"}, "data_gaps": output.get("data_gaps", [])}
    def _media_agent(self, state: AgentGraphState) -> dict[str, Any]:
        payload = state.get("payload", {})
        output = MediaEngineAdapter().search(
            {
                "query": state["query"],
                "max_results": int(payload.get("media_max_results") or 10),
                "provider": payload.get("media_provider") or payload.get("provider"),
                "tool": payload.get("media_tool") or "comprehensive_search",
            }
        )
        turn = self._turn("Media Agent", "media", output, state)
        return {"turns": [asdict(turn)], "workflow_phases": [self._phase("3.2", "Media 初步分析", "检索图片、视频、链接与多模态证据", ["Media Agent"], turn.status)]}

    def _insight_agent(self, state: AgentGraphState) -> dict[str, Any]:
        output = InsightEngineAdapter().summarize(state.get("contents", []), state.get("risks", []))
        snapshot = state.get("research_snapshot") or {}
        output = {**output, "research_metrics": {"source_count": snapshot.get("source_count", 0), "domain_distribution": snapshot.get("domain_distribution", {}), "engagement_metrics": snapshot.get("engagement_metrics", {})}, "data_gaps": snapshot.get("data_gaps", [])}
        turn = self._turn("Insight Agent", "insight", output, state)
        return {"turns": [asdict(turn)], "workflow_phases": [self._phase("3.3", "Insight 初步分析", "把来源覆盖、时间线、传播信号和指标缺口转成可审计统计", ["Insight Agent", "Research Snapshot"], turn.status)]}

    def _opinion_strategy(self, state: AgentGraphState) -> dict[str, Any]:
        turns = state.get("turns", [])
        strategy = {
            "topic": state["query"],
            "workflow_type": "opinion",
            "backend": "langgraph",
            "research_blocks": [
                {"name": "多源事实检索", "owner": "Query Agent", "tools": ["Tavily", "Bocha", "Anspire", "deduplicator"]},
                {"name": "媒体取证", "owner": "Media Agent", "tools": ["multimodal_search", "media_metadata_inspector"]},
                {"name": "态势研判", "owner": "Insight Agent", "tools": ["local_content_stats", "risk_stats"]},
                {"name": "论坛裁决", "owner": "Forum Host Agent", "tools": ["forum_reader", "routing_policy"]},
                {"name": "报告生成", "owner": "Report Agent", "tools": ["document_ir_builder", "report_quality_checker"]},
            ],
            "basis": [f"{turn.get('agent')}: {turn.get('summary', '')[:180]}" for turn in turns],
        }
        return {"strategy": strategy, "workflow_phases": [self._phase("4", "策略制定", "基于初步结果制定分块研究策略", ["LangGraph State", "Routing Policy"], "done", {"strategy": strategy})]}

    def _deep_research(self, state: AgentGraphState) -> dict[str, Any]:
        payload = state.get("payload", {})
        context = state.get("knowledge_context", "")
        deep_query = f"{state['query']} 信息缺口 事实核验 争议点 {context[:500]}"
        if bool(payload.get("use_search", True)):
            output = QueryEngineAdapter().search(
                {
                    "query": deep_query,
                    "max_results": int(payload.get("reflection_max_results") or 20),
                    "provider": payload.get("provider"),
                    "tool": "deep_search_news",
                }
            )
        else:
            output = {"status": "ok", "summary": "已按请求跳过外部深度搜索，改用本地知识库上下文进行补充研判。", "query": deep_query, "results": [], "knowledge_context": context}
        turn = self._turn("Query Agent", "query", output, state, role_override="深度研究与专项搜索")
        return {
            "turns": [asdict(turn)],
            "workflow_phases": [
                self._phase("5-N", "循环阶段", "论坛协作 + 深度研究", ["ForumEngine", "所有舆情核心 Agent"], "running", cyclic=True),
                self._phase("5.1", "深度研究", "基于知识库与初步结论进行专项搜索", ["Query Agent", "知识库检索"], turn.status, cyclic=True),
            ],
        }

    def _forum(self, state: AgentGraphState) -> dict[str, Any]:
        forum = ForumEngineAdapter().host_discussion(state.get("turns", []), query=state["query"])
        forum_log = ForumEngineAdapter().build_forum_log(state.get("turns", []), forum.get("speech"))
        return {
            "forum": forum,
            "forum_log": forum_log,
            "workflow_phases": [
                self._phase("5.2", "论坛协作", "Forum Host 识别共识、冲突和下一轮行动", ["ForumEngine", "Forum Host Agent"], str(forum.get("status") or "ok"), {"forum": forum}, cyclic=True),
                self._phase("5.3", "交流融合", "各 Agent 共享论坛结论并形成融合上下文", ["forum_reader", "Agent State"], "done", cyclic=True),
            ],
        }

    def _integrate(self, state: AgentGraphState) -> dict[str, Any]:
        report_inputs = {
            "query": state["query"],
            "workflow_type": "opinion",
            "strategy": state.get("strategy", {}),
            "reports": state.get("turns", []),
            "forum_logs": state.get("forum_log", ""),
            "forum_host_speech": state.get("forum", {}).get("speech"),
            "knowledge_context": knowledge_context,
            "research_snapshot": research_context,
        }
        return {"report_inputs": report_inputs, "workflow_phases": [self._phase("N+1", "结果整合", "Report Agent 收集所有分析结果、论坛内容和知识库上下文", ["Report Agent"], "done")]}

    def _opinion_document_ir(self, state: AgentGraphState) -> dict[str, Any]:
        document_ir = {
            "metadata": {"title": f"{state['query']} 智能体协作分析报告", "topic": state["query"], "workflow_type": "opinion", "template": "mindvision_langgraph_opinion_report", "generated_at": self._now()},
            "sections": [
                {"id": "summary", "title": "综合结论", "body": state.get("forum", {}).get("speech") or "Forum Host 已完成多 Agent 结论汇总。"},
                {"id": "knowledge", "title": "知识库参考", "body": state.get("knowledge_context", "")},
                {"id": "strategy", "title": "研究策略", "body": state.get("strategy", {})},
                {"id": "agent_turns", "title": "Agent 工作记录", "body": state.get("turns", [])},
                {"id": "forum_log", "title": "论坛协作日志", "body": state.get("forum_log", "")},
            ],
            "quality_checks": [
                {"name": "证据来源可追溯", "status": "pending_review"},
                {"name": "风险等级一致性", "status": "pending_review"},
                {"name": "报告结构完整性", "status": "passed"},
            ],
        }
        return {"document_ir": document_ir, "workflow_phases": [self._phase("N+2", "IR 中间表示", "动态选择模板并装订结构化报告 IR", ["Report Agent", "模板引擎"], "done")]}

    def _task_planner(self, state: AgentGraphState) -> dict[str, Any]:
        """Use deterministic Harness policy for routing; reserve LLM calls for analysis."""
        payload = state.get("payload", {})
        text = " ".join(
            str(payload.get(key) or "")
            for key in ("query", "title", "text", "input_value", "source_url", "platform")
        ).lower()
        media_keys = ("assets", "media", "media_urls", "image_url", "image_urls", "video_url", "video_urls", "attachments")
        has_media = (
            any(payload.get(key) for key in media_keys)
            or str(payload.get("content_type") or "").lower() in {"image", "video", "media"}
        )
        has_source_signal = bool(payload.get("source_url") or payload.get("url") or payload.get("platform"))
        risk_terms = ("谣言", "造谣", "紧急", "爆炸", "疫情", "灾害", "死亡", "诈骗", "煽动", "恐慌")
        selected = ["fact_check", "source_credibility", "content_rationality"]
        if has_media:
            selected.extend(["tamper_trace", "aigc_detection"])
        if has_source_signal:
            selected.append("propagation_risk")
        if any(term in text for term in risk_terms):
            selected.append("risk_content")
        plan = [
            "事实主张与权威来源交叉核验",
            "来源链与文本逻辑独立评估",
            "证据管理节点去重并记录分歧",
            "主持人基于结构化证据给出裁决",
            "质量门禁通过后才生成可发布报告",
        ]
        output = {
            "status": "ok",
            "summary": f"Harness 已按输入特征选择 {len(selected)} 个研判专家：{', '.join(selected)}。",
            "task_type": "verification",
            "selected_agents": selected,
            "plan": plan,
            "routing_signals": {
                "has_media": has_media,
                "has_source_signal": has_source_signal,
                "has_risk_signal": any(term in text for term in risk_terms),
            },
        }
        turn = self._turn("Harness 路由", "task_planner", output, state)
        strategy = {
            "topic": state["query"],
            "workflow_type": "verification",
            "selected_agents": selected,
            "plan": plan,
        }
        return {
            "strategy": strategy,
            "turns": [asdict(turn)],
            "workflow_phases": [self._phase("2.1", "Harness 路由", "按输入特征选择最小必要专家集合；路由决策可审计", ["Harness Routing Policy"], turn.status, {"strategy": strategy})],
        }

    @staticmethod
    def _route_verification_specialists(state: AgentGraphState) -> list[str]:
        node_by_key = {
            "fact_check": "fact_check_agent",
            "content_rationality": "content_rationality_agent",
            "source_credibility": "source_credibility_agent",
            "tamper_trace": "tamper_trace_agent",
            "aigc_detection": "aigc_detection_agent",
            "risk_content": "risk_content_agent",
            "propagation_risk": "propagation_risk_agent",
        }
        # The graph joins every specialist node before evidence aggregation. Route
        # all nodes through that join, while _verification_agent marks unselected
        # specialists as skipped without making an LLM request. Returning only a
        # dynamic subset here leaves the join unresolved and silently skips the
        # evidence, report and quality-gate stages.
        return list(node_by_key.values())

    def _verification_agent(self, state: AgentGraphState, prompt_key: str, step: str) -> dict[str, Any]:
        prompt_spec = AGENT_PROMPTS[prompt_key]
        selected = set(state.get("strategy", {}).get("selected_agents", []))
        if prompt_key not in selected:
            output = {
                "status": "skipped",
                "summary": "Harness 未选择该专家；未发起模型调用。",
                "agent_key": prompt_key,
            }
            turn = self._turn(prompt_spec.name, prompt_key, output, state)
            return {
                "turns": [asdict(turn)],
                "workflow_phases": [
                    self._phase(
                        step,
                        prompt_spec.name,
                        "Harness 未选择该专家，跳过执行且不产生模型调用",
                        [prompt_spec.name],
                        "skipped",
                        {"reason": output["summary"]},
                    )
                ],
            }
        prompt = (
            "请作为当前研判Agent，对待研判内容进行独立分析。必须只返回 JSON："
            '{"summary": "...", "score": 0-100, "risk_level": "低风险/中风险/较高风险/高风险", '
            '"verdict": "support/refute/uncertain/high_risk", "evidence": ["..."], '
            '"dimension_scores": {"维度": 0-100}, "reasoning": "..."}'
        )
        result = self._call_agent_llm(prompt_key, state, prompt)
        output = self._normalize_verification_output(prompt_key, result)
        turn = self._turn(prompt_spec.name, prompt_key, output, state)
        updates: dict[str, Any] = {
            "turns": [asdict(turn)],
            "workflow_phases": [
                self._phase(
                    step,
                    prompt_spec.name,
                    f"{prompt_spec.name}调用大模型完成独立研判与评分",
                    [prompt_spec.name, "LLM"] + prompt_spec.tools,
                    turn.status,
                    {"score": output.get("score_card"), "error": output.get("error")},
                )
            ],
        }
        if output.get("score_card"):
            updates["verification_scores"] = [output["score_card"]]
        return updates

    def _evidence_manager(self, state: AgentGraphState) -> dict[str, Any]:
        scores = state.get("verification_scores", [])
        source_urls = [
            str(item.get("url") or "").strip()
            for item in (state.get("payload", {}).get("source_materials", []) if isinstance(state.get("payload", {}).get("source_materials", []), list) else [])
            if isinstance(item, dict) and item.get("url")
        ]
        required_count = len(state.get("strategy", {}).get("selected_agents", [])) or 1
        if len(scores) < required_count:
            output = self._blocked_output("evidence_manager", f"Harness 已选择 {required_count} 个研判专家，但只收到 {len(scores)} 个有效评分；不会生成最终裁决。")
        else:
            prompt = (
                f"请作为证据管理Agent，归集 Harness 已选择的 {required_count} 个研判Agent的评分、证据和分歧。必须只返回 JSON；证据必须绑定输入上下文中的原始 source_materials URL，禁止凭空创造 URL："
                '{"summary": "...", "final_score": 0-100, "risk_level": "...", '
                '"evidence_chain": [{"agent": "...", "evidence": [{"claim": "不超过60字", "source_urls": ["输入上下文中的完整原始 URL"]}]}], "conflicts": ["最多3条"], "audit_notes": "不超过100字"}；最多输出4个证据项，每项最多2个 URL，只引用上下文 URL。'
            )
            prompt += "\n可使用的完整 URL 白名单：" + json.dumps(source_urls, ensure_ascii=False) + "。无法由白名单支持的主张放入 unsupported_claims，不得创造或引用其他 URL。"
            compact_scores = [
                {
                    "agent_key": item.get("agent_key"),
                    "agent": item.get("agent"),
                    "score": item.get("score"),
                    "risk_level": item.get("risk_level"),
                    "verdict": item.get("verdict"),
                    "evidence": (item.get("evidence") or [])[:3],
                }
                for item in scores
                if isinstance(item, dict)
            ]
            result = self._call_agent_llm(
                "evidence_manager",
                state,
                prompt,
                extra_context={"verification_scores": compact_scores, "_compact_context": True},
            )
            output = self._normalize_evidence_output(result, scores, source_urls)
        turn = self._turn("证据管理Agent", "evidence_manager", output, state)
        return {
            "turns": [asdict(turn)],
            "report_inputs": {
                "query": state["query"],
                "workflow_type": "verification",
                "strategy": state.get("strategy", {}),
                "scores": scores,
                "evidence_manager": output,
                "knowledge_context": state.get("knowledge_context", ""),
            "research_snapshot": state.get("research_snapshot", {}),
            },
            "workflow_phases": [self._phase("4", "证据管理", "证据管理Agent调用大模型归集评分、证据链和冲突点", ["证据管理Agent", "LLM"], turn.status, output)],
        }

    def _verification_host_discussion(self, state: AgentGraphState) -> dict[str, Any]:
        report_inputs = state.get("report_inputs", {})
        evidence_output = report_inputs.get("evidence_manager", {})
        if evidence_output.get("status") != "ok":
            output = self._blocked_output("host", "证据管理Agent尚未产出有效证据链，主持人Agent不会生成最终研判。")
            forum = {"status": output["status"], "speech": output["summary"], "decision": {}}
        else:
            prompt = (
                "请作为主持人Agent，基于证据管理结果组织总结讨论并给出最终裁决。必须只返回 JSON："
                '{"summary": "...", "consensus": "...", "disagreements": ["..."], '
                '"decision": {"final_score": 0-100, "risk_level": "...", "verdict": "...", "human_review_required": true}}'
            )
            result = self._call_agent_llm("host", state, prompt, extra_context={"evidence_manager": evidence_output, "verification_scores": report_inputs.get("scores", [])})
            output = self._normalize_host_output(result, evidence_output)
            forum = {
                "status": output.get("status"),
                "speech": output.get("summary"),
                "consensus": output.get("consensus"),
                "disagreements": output.get("disagreements", []),
                "decision": output.get("decision", {}),
            }
        forum_log = ForumEngineAdapter().build_forum_log(state.get("turns", []), forum.get("speech"))
        turn = self._turn("主持人Agent", "host", output, state)
        return {
            "turns": [asdict(turn)],
            "forum": forum,
            "forum_log": forum_log,
            "workflow_phases": [self._phase("5", "双智能体总结讨论", "证据管理Agent完成证据汇总后，主持人Agent调用大模型讨论裁决", ["证据管理Agent", "主持人Agent", "LLM"], turn.status, {"forum": forum})],
        }

    def _human_review(self, state: AgentGraphState) -> dict[str, Any]:
        forum = state.get("forum", {})
        decision = forum.get("decision", {}) if isinstance(forum.get("decision"), dict) else {}
        output = {
            "status": "human_review_required",
            "summary": "主持人Agent判定该任务需要人工复核。系统已生成复核节点记录，报告会标记为待人工确认。",
            "reason": {
                "final_score": decision.get("final_score"),
                "risk_level": decision.get("risk_level"),
                "verdict": decision.get("verdict"),
                "disagreements": forum.get("disagreements", []),
            },
            "required_actions": [
                "人工确认关键证据来源",
                "人工复核分歧最高的 Agent 结论",
                "确认报告是否可对外发布",
            ],
        }
        turn = self._turn("人工复核节点", "host", output, state)
        return {
            "turns": [asdict(turn)],
            "human_review": output,
            "workflow_phases": [
                self._phase("5.5", "人工复核", "高风险、低可信或分歧较大的任务进入人工复核节点", ["HumanReview", "主持人Agent"], "human_review_required", output)
            ],
        }

    def _verification_document_ir(self, state: AgentGraphState) -> dict[str, Any]:
        forum = state.get("forum", {})
        report_inputs = state.get("report_inputs", {})
        if forum.get("status") != "ok":
            output = self._blocked_output("report_generator", "主持人Agent尚未产出有效裁决，报告生成Agent不会生成最终报告。")
            document_ir = {
                "metadata": {"title": f"{state['query']} 真假研判报告", "topic": state["query"], "workflow_type": "verification", "template": "mindvision_verification_report", "generated_at": self._now()},
                "status": output["status"],
                "blocking_reason": output["summary"],
                "agent_scores": state.get("verification_scores", []),
            }
        else:
            prompt = (
                "请作为最终汇总报告Agent，根据评分、证据链和主持人裁决生成报告IR；PDF 将由确定性渲染器从该 IR 导出。必须只返回 JSON，控制长度：summary不超过120字，sections最多6个，每个section正文不超过160字，evidence每条不超过80字，quality_checks最多6项，不复制原始全文或审计日志："
                '{"summary": "...", "document_ir": {"metadata": {}, "final_verdict": "...", "final_score": 0-100, '
                '"risk_level": "...", "agent_scores": [], "sections": [], "quality_checks": []}}'
            )
            compact_scores = [
                {
                    "agent": item.get("agent"),
                    "score": item.get("score"),
                    "risk_level": item.get("risk_level"),
                    "verdict": item.get("verdict"),
                    "evidence": (item.get("evidence") or [])[:2],
                }
                for item in (report_inputs.get("scores") or [])
                if isinstance(item, dict)
            ]
            evidence_manager = report_inputs.get("evidence_manager") or {}
            compact_evidence = {
                "summary": evidence_manager.get("summary"),
                "final_score": evidence_manager.get("final_score"),
                "risk_level": evidence_manager.get("risk_level"),
                "evidence_chain": (evidence_manager.get("evidence_chain") or [])[:4],
                "source_urls": (evidence_manager.get("source_urls") or [])[:8],
                "conflicts": (evidence_manager.get("conflicts") or [])[:3],
            }
            compact_report_inputs = {
                "query": report_inputs.get("query"),
                "workflow_type": report_inputs.get("workflow_type"),
                "scores": compact_scores,
                "evidence_manager": compact_evidence,
                "knowledge_context": str(report_inputs.get("knowledge_context") or "")[:2400],
            }
            compact_forum = {
                "status": forum.get("status"),
                "speech": str(forum.get("speech") or "")[:800],
                "consensus": forum.get("consensus"),
                "disagreements": (forum.get("disagreements") or [])[:3],
                "decision": forum.get("decision") or {},
            }
            result = self._call_agent_llm(
                "report_generator",
                state,
                prompt,
                extra_context={"forum": compact_forum, "report_inputs": compact_report_inputs, "_compact_context": True},
            )
            output, document_ir = self._normalize_report_output(result, state, forum, report_inputs)
        if state.get("human_review"):
            document_ir["publication_status"] = "pending_human_review"
            document_ir["human_review"] = state["human_review"]
        turn = self._turn("最终汇总报告Agent", "report_generator", output, state)
        return {
            "turns": [asdict(turn)],
            "document_ir": document_ir,
            "workflow_phases": [self._phase("6", "报告生成", "最终汇总报告Agent输出真假研判报告 IR，随后由 PDF 渲染器导出", ["最终汇总报告Agent", "LLM", "PDFRenderer", "template"], turn.status)],
        }

    def _report_quality_check(self, state: AgentGraphState) -> dict[str, Any]:
        document_ir = state.get("document_ir", {})
        if not document_ir or document_ir.get("status") == "config_required":
            output = {
                "status": "config_required",
                "summary": "报告 IR 尚未生成，质量检测节点无法执行。",
                "passed": False,
                "rework_target": "report_ready",
                "issues": ["missing_document_ir"],
            }
        else:
            selected_count = len(state.get("strategy", {}).get("selected_agents", [])) or 1
            agent_scores = document_ir.get("agent_scores") if isinstance(document_ir.get("agent_scores"), list) else []
            evidence_manager = state.get("report_inputs", {}).get("evidence_manager", {}) if isinstance(state.get("report_inputs"), dict) else {}
            evidence_validation = evidence_manager.get("evidence_url_validation", {}) if isinstance(evidence_manager, dict) else {}
            sections = document_ir.get("sections") if isinstance(document_ir.get("sections"), list) else []
            metadata = document_ir.get("metadata") if isinstance(document_ir.get("metadata"), dict) else {}
            checks = [
                {"name": "报告标题", "status": "passed" if metadata.get("title") else "failed"},
                {"name": "最终裁决", "status": "passed" if document_ir.get("final_verdict") else "failed"},
                {"name": "风险等级与评分", "status": "passed" if document_ir.get("risk_level") and isinstance(document_ir.get("final_score"), (int, float)) else "failed"},
                {"name": "报告章节", "status": "passed" if sections else "failed"},
                {"name": "专家评分覆盖", "status": "passed" if len(agent_scores) >= selected_count else "failed"},
                {"name": "Claim-to-source URL 覆盖", "status": "passed" if evidence_validation.get("coverage_gate") in {None, "passed"} else "failed", "unverified_url_count": evidence_validation.get("unverified_url_count", 0)},
            ]
            issues = [check["name"] for check in checks if check["status"] != "passed"]
            passed = not issues
            output = {
                "status": "ok" if passed else "quality_failed",
                "summary": "报告结构与选中专家证据链完整，可生成可审计报告。" if passed else f"报告质量门禁未通过：缺少{'、'.join(issues)}。",
                "passed": passed,
                "issues": issues,
                "quality_checks": checks,
                "rework_target": "none" if passed else "verification_document_ir",
            }
            if issues == ["Claim-to-source URL 覆盖"]:
                output["status"] = "human_review_required"
                output["rework_target"] = "report_ready"
                output["publication_status"] = "pending_human_review"
                output["summary"] = "报告可生成，但存在未绑定已抓取来源的主张；已标记待人工复核。"
        retry_count = int(state.get("quality_retry_count") or 0) + (0 if output.get("passed") else 1)
        turn = self._turn("报告质量检测节点", "report_generator", output, state)
        return {
            "turns": [asdict(turn)],
            "quality_result": output,
            "quality_retry_count": retry_count,
            "workflow_phases": [
                self._phase("7", "报告质量检测", "独立质量检测节点检查证据完整性、风险等级一致性和报告结构", ["ReportQualityCheck", "LLM"], turn.status, output)
            ],
        }

    def _report_ready(self, state: AgentGraphState) -> dict[str, Any]:
        status = self._overall_status(state.get("turns", []), state.get("forum", {}))
        return {"final_status": status, "workflow_phases": [self._phase("N", "报告就绪", "结构化 IR 已准备，可进入 Markdown/HTML/PDF 渲染", ["Report Agent", "报告生成Agent"], "ready" if status == "ok" else status)]}

    def _route_after_evidence(self, state: AgentGraphState) -> str:
        evidence_output = state.get("report_inputs", {}).get("evidence_manager", {})
        if evidence_output.get("status") == "ok":
            return "host_discussion"
        return "report_ready"

    def _route_after_host(self, state: AgentGraphState) -> str:
        forum = state.get("forum", {})
        decision = forum.get("decision", {}) if isinstance(forum.get("decision"), dict) else {}
        if forum.get("status") != "ok":
            return "verification_document_ir"
        if decision.get("human_review_required"):
            return "human_review"
        return "verification_document_ir"

    def _route_after_quality(self, state: AgentGraphState) -> str:
        quality = state.get("quality_result", {})
        if quality.get("passed"):
            return "report_ready"
        if int(state.get("quality_retry_count") or 0) >= 2:
            return "report_ready"
        target = quality.get("rework_target")
        if target in {"evidence_manager", "verification_document_ir"}:
            return str(target)
        return "report_ready"

    def _call_agent_llm(self, prompt_key: str, state: AgentGraphState, instruction: str, extra_context: dict[str, Any] | None = None) -> dict[str, Any]:
        """Invoke one agent with provider-native JSON mode and a bounded parse retry.

        A malformed response is a failure of this agent only.  It never becomes
        a fabricated fallback conclusion or a report-generation signal.
        """
        started = time.perf_counter()
        config = self._llm_config_for_agent(prompt_key)
        def audit(status: str, usage: dict[str, int] | None = None) -> dict[str, Any]:
            return {
                "elapsed_ms": round((time.perf_counter() - started) * 1000, 1),
                "token_usage": usage,
                "token_usage_status": "observed" if usage else "provider_not_returned",
                "status": status,
            }
        if not config.get("api_key"):
            return {
                "status": "config_required",
                "summary": f"{AGENT_PROMPTS[prompt_key].name} 需要配置大模型 API Key 后才能执行。",
                "error": f"missing API key. Set {config['api_key_env']} or VERIFICATION_AGENT_API_KEY.",
                "required_env": config,
                "audit": audit("config_required"),
            }
        if not config.get("model"):
            return {
                "status": "config_required",
                "summary": f"{AGENT_PROMPTS[prompt_key].name} 需要配置模型名称后才能执行。",
                "error": f"missing model name. Set {config['model_env']} or VERIFICATION_AGENT_MODEL_NAME.",
                "required_env": config,
                "audit": audit("config_required"),
            }

        try:
            from langchain_openai import ChatOpenAI
        except Exception as exc:
            return {
                "status": "dependency_missing",
                "summary": "缺少 langchain-openai，无法调用 OpenAI-compatible 大模型。",
                "error": str(exc),
                "audit": audit("dependency_missing"),
            }

        spec = AGENT_PROMPTS[prompt_key]
        compact_context = bool((extra_context or {}).get("_compact_context"))
        payload_context = state.get("payload", {})
        contents_context = state.get("contents", [])[:5]
        turns_context = state.get("turns", [])[-8:]
        knowledge_context = state.get("knowledge_context", "")
        research_context = state.get("research_snapshot", {})
        risks_context = state.get("risks", [])[:5]
        reports_context = state.get("reports", [])[:5]
        if compact_context:
            knowledge_context = str(knowledge_context)[:2000]
            research_context = {}
            risks_context = []
            reports_context = []
            if isinstance(payload_context, dict):
                payload_context = dict(payload_context)
                materials = payload_context.get("source_materials")
                if isinstance(materials, list):
                    payload_context["source_materials"] = [
                        {key: item.get(key) for key in ("title", "url", "published_date", "provider", "domain") if item.get(key)}
                        for item in materials if isinstance(item, dict)
                    ]
            contents_context = [
                {key: item.get(key) for key in ("id", "title", "source_url", "publish_time", "platform") if item.get(key)}
                for item in contents_context if isinstance(item, dict)
            ]
            turns_context = [
                {key: item.get(key) for key in ("agent", "status", "summary", "prompt_key") if item.get(key)}
                for item in turns_context if isinstance(item, dict)
            ]
        context_payload = {
            "query": state.get("query"),
            "workflow_type": state.get("workflow_type"),
            "knowledge_context": knowledge_context,
            "research_snapshot": research_context,
            "payload": payload_context,
            "contents": contents_context,
            "risks": risks_context,
            "reports": reports_context,
            "previous_turns": turns_context,
            "extra_context": extra_context or {},
            "output_contract": spec.output_contract,
            "scoring_dimensions": spec.scoring_dimensions,
        }
        system_message = (
            f"{spec.system_prompt}\n\n"
            f"你正在 MindVision LangGraph 编排中作为一个真实 Agent 工作。当前系统日期为 {datetime.utcnow().date().isoformat()}；不得把该日期之后或之前的新闻误判为未来或过期，除非输入证据明确冲突。"
            "必须输出一个符合任务契约的 JSON 对象；不要输出 Markdown、代码围栏或解释文字。"
        )
        user_message = f"{instruction}\n\n上下文 JSON：\n{json.dumps(context_payload, ensure_ascii=False, default=str)}"
        messages: list[Any] = [("system", system_message), ("user", user_message)]
        parse_errors: list[str] = []
        last_raw = ""
        last_tools: list[dict[str, Any]] = []

        for attempt in range(self.json_retry_attempts + 1):
            try:
                llm_kwargs: dict[str, Any] = {
                    "api_key": config["api_key"],
                    "base_url": config.get("base_url") or None,
                    "model": config["model"],
                    "temperature": config.get("temperature", 0.1),
                    "timeout": config.get("timeout", 180),
                    "model_kwargs": {"response_format": {"type": "json_object"}},
                }
                requested_max_tokens = config.get("max_tokens")
                if attempt:
                    requested_max_tokens = max(int(requested_max_tokens or 0), self.json_retry_max_tokens)
                if requested_max_tokens:
                    llm_kwargs["max_tokens"] = requested_max_tokens
                if self._is_dashscope_base_url(config.get("base_url")):
                    llm_kwargs["extra_body"] = {"enable_thinking": False}

                llm = ChatOpenAI(**llm_kwargs)
                response, last_tools = self._invoke_llm_with_tools(llm, messages, state, structured_output=True)
                last_raw = self._response_text(response)
                data = self._parse_llm_json(last_raw)
                return {
                    "status": "ok",
                    "data": data,
                    "raw_response": last_raw,
                    "llm": {
                        "model": config["model"],
                        "base_url": config.get("base_url"),
                        "agent_key": prompt_key,
                        "temperature": config.get("temperature"),
                        "max_tokens": requested_max_tokens,
                        "response_format": "json_object",
                        "json_parse_attempts": attempt + 1,
                    },
                    "tools_used": last_tools,
                    "audit": audit("ok", self._extract_usage(response)),
                }
            except json.JSONDecodeError as exc:
                parse_errors.append(str(exc))
                if attempt >= self.json_retry_attempts:
                    break
                messages = [
                    ("system", system_message),
                    ("user", user_message),
                    ("user", "上一次响应不是完整可解析 JSON。请重新完成同一任务，只返回一个完整 JSON 对象；字段必须满足 output_contract，内容要简洁。"),
                ]
            except Exception as exc:
                if self._is_structured_parse_error(exc):
                    parse_errors.append(str(exc))
                    if attempt < self.json_retry_attempts:
                        messages = [
                            ("system", system_message),
                            ("user", user_message),
                            ("user", "上一次响应在 JSON 完成前达到长度限制。请压缩为完整 JSON：summary 不超过 120 字，evidence 最多 3 条，每条不超过 80 字。"),
                        ]
                        continue
                    break
                return {
                    "status": "error",
                    "summary": f"{spec.name} 调用大模型失败。",
                    "error": str(exc),
                    "llm": {"model": config.get("model"), "base_url": config.get("base_url"), "agent_key": prompt_key},
                    "audit": audit("error"),
                }

        return {
            "status": "structured_output_invalid",
            "summary": f"{spec.name} 连续 {len(parse_errors)} 次未返回完整 JSON；该 Agent 结果已拒绝。",
            "error": "; ".join(parse_errors[-2:]),
            "raw_response": last_raw,
            "parse_attempts": len(parse_errors),
            "tools_used": last_tools,
            "llm": {"model": config.get("model"), "base_url": config.get("base_url"), "agent_key": prompt_key, "response_format": "json_object"},
            "audit": audit("structured_output_invalid"),
        }

    @staticmethod
    def _extract_usage(response: Any) -> dict[str, int] | None:
        candidates = [getattr(response, "usage_metadata", None)]
        metadata = getattr(response, "response_metadata", None)
        if isinstance(metadata, dict):
            candidates.extend([metadata.get("token_usage"), metadata.get("usage")])
        for item in candidates:
            if not isinstance(item, dict):
                continue
            prompt = item.get("prompt_tokens", item.get("input_tokens"))
            completion = item.get("completion_tokens", item.get("output_tokens"))
            total = item.get("total_tokens")
            if any(value is not None for value in (prompt, completion, total)):
                return {
                    "prompt_tokens": int(prompt or 0),
                    "completion_tokens": int(completion or 0),
                    "total_tokens": int(total if total is not None else (prompt or 0) + (completion or 0)),
                }
        return None
    @staticmethod
    def _is_structured_parse_error(exc: Exception) -> bool:
        message = str(exc).lower()
        return "could not parse response content" in message or "length limit was reached" in message

    @staticmethod
    def _is_dashscope_base_url(base_url: str | None) -> bool:
        value = (base_url or "").lower()
        return "dashscope.aliyuncs.com" in value or ".maas.aliyuncs.com" in value

    @staticmethod
    def _response_text(response: Any) -> str:
        content = getattr(response, "content", response)
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            parts = []
            for item in content:
                if isinstance(item, dict):
                    parts.append(str(item.get("text") or item.get("content") or ""))
                else:
                    parts.append(str(item))
            return "".join(parts)
        return str(content)
    def _invoke_llm_with_tools(self, llm: Any, messages: list[Any], state: AgentGraphState, structured_output: bool = False) -> tuple[Any, list[dict[str, Any]]]:
        # JSON mode rejects this non-strict tool on OpenAI-compatible providers. The bounded knowledge context is already present in the prompt.
        if structured_output or str(os.getenv("AGENT_ENABLE_TOOL_CALLING", "true")).lower() in {"0", "false", "no"}:
            return llm.invoke(messages), []
        try:
            from langchain_core.messages import ToolMessage
        except Exception:
            return llm.invoke(messages), []

        kb = LocalKnowledgeBase(
            contents=state.get("contents", []),
            risks=state.get("risks", []),
            reports=state.get("reports", []),
        )
        tool = build_knowledge_tool(kb)
        if not hasattr(llm, "bind_tools") or not hasattr(tool, "invoke"):
            return llm.invoke(messages), []

        llm_with_tools = llm.bind_tools([tool])
        first_response = llm_with_tools.invoke(messages)
        tool_calls = getattr(first_response, "tool_calls", None) or []
        if not tool_calls:
            return first_response, []

        tool_messages = []
        tools_used: list[dict[str, Any]] = []
        for call in tool_calls:
            args = call.get("args") if isinstance(call, dict) else getattr(call, "args", {})
            query = args.get("query") if isinstance(args, dict) else str(args or state.get("query") or "")
            result = tool.invoke(query or str(state.get("query") or ""))
            call_id = call.get("id") if isinstance(call, dict) else getattr(call, "id", "knowledge_call")
            name = call.get("name") if isinstance(call, dict) else getattr(call, "name", "mindvision_knowledge_retriever")
            tool_messages.append(ToolMessage(content=str(result), tool_call_id=str(call_id or "knowledge_call")))
            tools_used.append({"name": name, "args": args, "result_preview": str(result)[:300]})

        final_response = llm_with_tools.invoke([*messages, first_response, *tool_messages])
        return final_response, tools_used

    def _llm_config_for_agent(self, prompt_key: str) -> dict[str, Any]:
        specific = {
            "fact_check": "FACT_CHECK_AGENT",
            "content_rationality": "CONTENT_RATIONALITY_AGENT",
            "source_credibility": "SOURCE_CREDIBILITY_AGENT",
            "tamper_trace": "TAMPER_TRACE_AGENT",
            "aigc_detection": "AIGC_DETECTION_AGENT",
            "risk_content": "RISK_CONTENT_AGENT",
            "propagation_risk": "PROPAGATION_RISK_AGENT",
            "task_planner": "TASK_PLANNER_AGENT",
            "evidence_manager": "EVIDENCE_MANAGER_AGENT",
            "host": "HOST_AGENT",
            "report_generator": "REPORT_GENERATOR_AGENT",
        }.get(prompt_key, prompt_key.upper())
        fallback = "REPORT_ENGINE" if prompt_key == "report_generator" else "FORUM_HOST" if prompt_key in {"host", "task_planner", "evidence_manager"} else "QUERY_ENGINE"
        api_key_envs = [f"{specific}_API_KEY", "VERIFICATION_AGENT_API_KEY", f"{fallback}_API_KEY"]
        base_url_envs = [f"{specific}_BASE_URL", "VERIFICATION_AGENT_BASE_URL", f"{fallback}_BASE_URL"]
        model_envs = [f"{specific}_MODEL_NAME", "VERIFICATION_AGENT_MODEL_NAME", f"{fallback}_MODEL_NAME"]
        api_key_env, api_key = self._first_env(api_key_envs)
        if not api_key:
            try:
                from provider_auth import resolve_api_key
                api_key, api_key_env = resolve_api_key(api_key_envs[0])
            except Exception:
                api_key, api_key_env = None, api_key_envs[0]
        base_url_env, base_url = self._first_env(base_url_envs)
        model_env, model = self._first_env(model_envs)
        temperature_env, temperature = self._first_env([f"{specific}_TEMPERATURE", "VERIFICATION_AGENT_TEMPERATURE"])
        max_tokens_env, max_tokens = self._first_env([f"{specific}_MAX_TOKENS", "VERIFICATION_AGENT_MAX_TOKENS"])
        timeout_env, timeout = self._first_env([f"{specific}_REQUEST_TIMEOUT", "LLM_REQUEST_TIMEOUT", "VERIFICATION_AGENT_REQUEST_TIMEOUT"])
        return {
            "api_key": api_key,
            "base_url": base_url,
            "model": model,
            "temperature": self._float_config(temperature, 0.1),
            "max_tokens": self._int_config(max_tokens, None),
            "timeout": self._int_config(timeout, 180),
            "api_key_env": api_key_env,
            "base_url_env": base_url_env,
            "model_env": model_env,
            "temperature_env": temperature_env,
            "max_tokens_env": max_tokens_env,
            "timeout_env": timeout_env,
            "candidate_api_key_envs": api_key_envs,
            "candidate_base_url_envs": base_url_envs,
            "candidate_model_envs": model_envs,
        }

    @staticmethod
    def _first_env(names: list[str]) -> tuple[str, str | None]:
        for name in names:
            try:
                from provider_auth import env_value
                value = env_value(name)
            except Exception:
                value = os.getenv(name)
            if value:
                return name, value
        return names[0], None

    @staticmethod
    def _float_config(value: str | None, default: float) -> float:
        try:
            return float(value) if value not in (None, "") else default
        except Exception:
            return default

    @staticmethod
    def _int_config(value: str | None, default: int | None) -> int | None:
        try:
            return int(value) if value not in (None, "") else default
        except Exception:
            return default

    @staticmethod
    def _parse_llm_json(raw: str) -> dict[str, Any]:
        text = raw.strip()
        text = re.sub(r"^```(?:json)?", "", text, flags=re.IGNORECASE).strip()
        text = re.sub(r"```$", "", text).strip()
        try:
            parsed = json.loads(text)
            return parsed if isinstance(parsed, dict) else {"items": parsed}
        except json.JSONDecodeError:
            match = re.search(r"\{.*\}", text, flags=re.DOTALL)
            if not match:
                raise
            parsed = json.loads(match.group(0))
            return parsed if isinstance(parsed, dict) else {"items": parsed}

    def _normalize_verification_output(self, prompt_key: str, result: dict[str, Any]) -> dict[str, Any]:
        spec = AGENT_PROMPTS[prompt_key]
        if result["status"] != "ok":
            return result
        data = result["data"]
        score = self._bounded_score(data.get("score") or data.get("risk_score") or data.get("credibility_score") or data.get("aigc_score"))
        dimensions = data.get("dimension_scores") if isinstance(data.get("dimension_scores"), dict) else {}
        evidence = data.get("evidence") if isinstance(data.get("evidence"), list) else []
        score_card = {
            "agent_key": prompt_key,
            "agent": spec.name,
            "score": score,
            "risk_level": str(data.get("risk_level") or self._risk_level(score)),
            "verdict": str(data.get("verdict") or "uncertain"),
            "dimensions": dimensions,
            "evidence": evidence,
            "reasoning": data.get("reasoning"),
            "llm": result.get("llm"),
        }
        return {
            "status": "ok",
            "summary": str(data.get("summary") or f"{spec.name} 已完成大模型研判。"),
            "score_card": score_card,
            "score": score,
            "risk_level": score_card["risk_level"],
            "verdict": score_card["verdict"],
            "evidence": evidence,
            "dimension_scores": dimensions,
            "llm": result.get("llm"),
            "raw_response": result.get("raw_response"),
            "audit": result.get("audit"),
        }

    def _normalize_evidence_output(self, result: dict[str, Any], scores: list[dict[str, Any]], source_urls: list[str] | None = None) -> dict[str, Any]:
        if result["status"] != "ok":
            return result
        data = result["data"]
        final_score = self._bounded_score(data.get("final_score") or self._weighted_verification_score(scores))
        chain = data.get("evidence_chain") if isinstance(data.get("evidence_chain"), list) else []
        allowed = {_canonical_source_url(url): str(url).strip() for url in (source_urls or []) if str(url).strip()}
        normalized_chain = []
        unverified_count = 0
        claim_count = 0
        covered_count = 0
        for item in chain:
            if not isinstance(item, dict):
                continue
            evidence_items = item.get("evidence") if isinstance(item.get("evidence"), list) else []
            normalized_evidence = []
            for evidence in evidence_items:
                if isinstance(evidence, dict):
                    raw_urls = [str(url).strip() for url in (evidence.get("source_urls") or []) if str(url).strip()]
                    verified_urls = [allowed[_canonical_source_url(url)] for url in raw_urls if _canonical_source_url(url) in allowed]
                    unverified_urls = [url for url in raw_urls if _canonical_source_url(url) not in allowed]
                    unverified_count += len(unverified_urls)
                    claim_count += 1
                    covered_count += int(bool(verified_urls))
                    normalized_evidence.append({"claim": str(evidence.get("claim") or evidence.get("text") or ""), "source_urls": verified_urls, "unverified_source_urls": unverified_urls, "source_status": "verified" if verified_urls and not unverified_urls else ("partial" if verified_urls else "unverified")})
                elif str(evidence).strip():
                    unverified_count += 1
                    claim_count += 1
                    normalized_evidence.append({"claim": str(evidence), "source_urls": [], "unverified_source_urls": [], "source_status": "unverified"})
            normalized_chain.append({"agent": str(item.get("agent") or ""), "evidence": normalized_evidence})
        return {
            "status": "ok",
            "summary": str(data.get("summary") or f"证据管理Agent已归集 {len(scores)} 个研判结果。"),
            "final_score": final_score,
            "risk_level": str(data.get("risk_level") or self._risk_level(final_score)),
            "evidence_chain": normalized_chain,
            "source_urls": [str(url).strip() for url in (source_urls or []) if str(url).strip()],
            "evidence_url_validation": {"allowed_source_count": len(allowed), "unverified_url_count": unverified_count, "claim_count": claim_count, "covered_claims": covered_count, "coverage_gate": "passed" if claim_count and covered_count == claim_count and unverified_count == 0 else "failed"},
            "conflicts": data.get("conflicts") if isinstance(data.get("conflicts"), list) else [],
            "audit_notes": data.get("audit_notes") or "",
            "llm": result.get("llm"),
            "raw_response": result.get("raw_response"),
            "audit": result.get("audit"),
        }
    def _normalize_host_output(self, result: dict[str, Any], evidence_output: dict[str, Any]) -> dict[str, Any]:
        if result["status"] != "ok":
            return result
        data = result["data"]
        decision = data.get("decision") if isinstance(data.get("decision"), dict) else {}
        final_score = self._bounded_score(decision.get("final_score") or evidence_output.get("final_score") or 0)
        decision.setdefault("final_score", final_score)
        decision.setdefault("risk_level", evidence_output.get("risk_level") or self._risk_level(final_score))
        decision.setdefault("verdict", data.get("consensus") or self._final_verdict(final_score))
        decision.setdefault("human_review_required", final_score < 70)
        return {
            "status": "ok",
            "summary": str(data.get("summary") or "主持人Agent已完成最终讨论裁决。"),
            "consensus": data.get("consensus") or decision["verdict"],
            "disagreements": data.get("disagreements") if isinstance(data.get("disagreements"), list) else [],
            "decision": decision,
            "llm": result.get("llm"),
            "raw_response": result.get("raw_response"),
            "audit": result.get("audit"),
        }

    def _normalize_report_output(
        self,
        result: dict[str, Any],
        state: AgentGraphState,
        forum: dict[str, Any],
        report_inputs: dict[str, Any],
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        if result["status"] != "ok":
            document_ir = {
                "metadata": {"title": f"{state['query']} 真假研判报告", "topic": state["query"], "workflow_type": "verification", "template": "mindvision_verification_report", "generated_at": self._now()},
                "status": result["status"],
                "blocking_reason": result.get("summary") or result.get("error"),
                "agent_scores": state.get("verification_scores", []),
            }
            return result, document_ir
        data = result["data"]
        document_ir = data.get("document_ir") if isinstance(data.get("document_ir"), dict) else {}
        if not document_ir:
            document_ir = {
                "metadata": {"title": f"{state['query']} 真假研判报告", "topic": state["query"], "workflow_type": "verification", "template": "mindvision_verification_report", "generated_at": self._now()},
                "final_verdict": forum.get("decision", {}).get("verdict"),
                "final_score": forum.get("decision", {}).get("final_score"),
                "risk_level": forum.get("decision", {}).get("risk_level"),
                "agent_scores": report_inputs.get("scores", []),
                "sections": [{"id": "summary", "title": "最终研判", "body": forum.get("speech", "")}],
                "quality_checks": [{"name": "大模型报告生成", "status": "passed"}],
            }
        metadata = document_ir.get("metadata") if isinstance(document_ir.get("metadata"), dict) else {}
        document_ir["metadata"] = {
            "title": f"{state['query']} 真假研判报告",
            "topic": state["query"],
            "workflow_type": "verification",
            "template": "mindvision_verification_report",
            "generated_at": self._now(),
            **metadata,
        }
        if not document_ir["metadata"].get("title"):
            document_ir["metadata"]["title"] = f"{state['query']} 真假研判报告"
        if not isinstance(document_ir.get("agent_scores"), list) or len(document_ir["agent_scores"]) < len(report_inputs.get("scores", [])):
            document_ir["agent_scores"] = report_inputs.get("scores", [])
        if not isinstance(document_ir.get("sections"), list) or not document_ir["sections"]:
            document_ir["sections"] = [{"id": "summary", "title": "最终研判", "body": forum.get("speech", "")} ]
        document_ir.setdefault("final_verdict", forum.get("decision", {}).get("verdict"))
        document_ir.setdefault("final_score", forum.get("decision", {}).get("final_score"))
        document_ir.setdefault("risk_level", forum.get("decision", {}).get("risk_level"))

        output = {
            "status": "ok",
            "summary": str(data.get("summary") or "报告生成Agent已形成真假研判报告 IR。"),
            "document_ir": document_ir,
            "llm": result.get("llm"),
            "raw_response": result.get("raw_response"),
            "audit": result.get("audit"),
        }
        return output, document_ir

    def _normalize_quality_output(self, result: dict[str, Any]) -> dict[str, Any]:
        if result.get("status") != "ok":
            output = dict(result)
            output.setdefault("passed", False)
            output.setdefault("rework_target", "report_ready")
            output.setdefault("issues", [result.get("error") or result.get("summary") or "quality_check_failed"])
            return output

        data = result.get("data", {})
        issues = data.get("issues") if isinstance(data.get("issues"), list) else []
        checks = data.get("quality_checks") if isinstance(data.get("quality_checks"), list) else []
        passed = bool(data.get("passed"))
        rework_target = str(data.get("rework_target") or ("none" if passed else "verification_document_ir"))
        if rework_target not in {"none", "evidence_manager", "verification_document_ir", "report_ready"}:
            rework_target = "verification_document_ir"

        return {
            "status": "ok" if passed else "quality_failed",
            "summary": str(data.get("summary") or ("Report quality check passed." if passed else "Report quality check requires rework.")),
            "passed": passed,
            "issues": issues,
            "quality_checks": checks,
            "rework_target": "none" if passed else rework_target,
            "llm": result.get("llm"),
            "raw_response": result.get("raw_response"),
            "audit": result.get("audit"),
        }

    @staticmethod
    def _blocked_output(prompt_key: str, message: str) -> dict[str, Any]:
        return {"status": "config_required", "summary": message, "error": message, "agent_key": prompt_key}

    @staticmethod
    def _bounded_score(value: Any) -> int:
        try:
            return max(0, min(100, int(round(float(value)))))
        except Exception:
            return 50

    def _turn(self, agent: str, prompt_key: str, output: dict[str, Any], state: AgentGraphState, role_override: str | None = None) -> GraphTurn:
        prompt = AGENT_PROMPTS[prompt_key]
        self._render_prompt(prompt_key, state)
        self._limit_results(output)
        return GraphTurn(
            agent=agent,
            role=role_override or prompt.role,
            status=str(output.get("status") or "ok"),
            summary=self._summarize_output(output),
            prompt_key=prompt_key,
            tools=prompt.tools,
            output=output,
        )

    @staticmethod
    def _render_prompt(prompt_key: str, state: AgentGraphState) -> str:
        prompt = build_langchain_prompt(prompt_key)
        if prompt is None:
            return AGENT_PROMPTS[prompt_key].system_prompt
        rendered = prompt.format(query=state.get("query", ""), context=state.get("knowledge_context", ""), output_contract=AGENT_PROMPTS[prompt_key].output_contract)
        return str(rendered)

    def _limit_results(self, output: dict[str, Any]) -> None:
        for key in ("results", "webpages"):
            if isinstance(output.get(key), list):
                output[key] = output[key][: self.context_result_limit]

    def _build_response(self, state: AgentGraphState, query: str, workflow_type: str) -> dict[str, Any]:
        return {
            "run_id": f"lg_{workflow_type}_{datetime.utcnow().strftime('%Y%m%d_%H%M%S')}",
            "status": state.get("final_status") or self._overall_status(state.get("turns", []), state.get("forum", {})),
            "query": query,
            "workflow_type": workflow_type,
            "collaboration_mode": "langgraph",
            "workflow_phases": state.get("workflow_phases", []),
            "strategy": state.get("strategy", {}),
            "turns": state.get("turns", []),
            "verification_scores": state.get("verification_scores", []),
            "forum": state.get("forum", {}),
            "forum_log": state.get("forum_log", ""),
            "report_inputs": state.get("report_inputs", {}),
            "document_ir": state.get("document_ir", {}),
            "human_review": state.get("human_review", {}),
            "quality_result": state.get("quality_result", {}),
            "quality_retry_count": state.get("quality_retry_count", 0),
            "prompt_inventory": prompt_inventory(),
            "knowledge_context": state.get("knowledge_context", ""),
            "research_snapshot": state.get("research_snapshot", {}),
        }

    @staticmethod
    def _phase(step: str, name: str, operation: str, components: list[str], status: str, data: dict[str, Any] | None = None, cyclic: bool = False) -> dict[str, Any]:
        return {"step": step, "phase_name": name, "name": name, "operation": operation, "components": components, "status": status, "cyclic": cyclic, "data": data or {}, "timestamp": datetime.utcnow().isoformat(timespec="seconds") + "Z"}

    @staticmethod
    def _normalize_workflow_type(payload: dict[str, Any]) -> str:
        raw = str(payload.get("workflow_type") or payload.get("analysis_type") or payload.get("task_type") or payload.get("type") or "opinion").lower()
        if raw in {"verification", "verify", "truth", "fake_news", "fact_check", "真假研判", "真伪研判", "研判"}:
            return "verification"
        return "opinion"

    @staticmethod
    def _clean_query(payload: dict[str, Any], default: str) -> str:
        return " ".join(str(payload.get("query") or payload.get("title") or default).split())

    @staticmethod
    def _summarize_output(output: dict[str, Any]) -> str:
        for key in ("report", "answer", "summary"):
            if output.get(key):
                return str(output[key])[:1500]
        if output.get("error"):
            return f"{output.get('status')}: {output.get('error')}"
        results = output.get("results") or output.get("webpages") or []
        if results:
            titles = [str(item.get("title") or item.get("name") or item.get("url") or "") for item in results[:5]]
            return "搜索结果：" + "；".join(title for title in titles if title)
        return str(output.get("message") or output.get("status") or output)[:1200]

    @staticmethod
    def _overall_status(turns: list[dict[str, Any]], forum: dict[str, Any]) -> str:
        statuses = {str(turn.get("status")) for turn in turns if str(turn.get("status")) != "skipped"}
        if "dependency_missing" in statuses:
            return "dependency_missing"
        if "config_required" in statuses or forum.get("status") == "config_required":
            return "config_required"
        if "human_review_required" in statuses:
            return "human_review_required"
        if "quality_failed" in statuses:
            return "partial_error"
        if statuses.intersection({"error", "structured_output_invalid"}) or forum.get("status") in {"error", "structured_output_invalid"}:
            return "partial_error"
        if statuses == {"ok"} and (not forum or forum.get("status") == "ok"):
            return "ok"
        return "partial"

    @staticmethod
    def _weighted_verification_score(scores: list[dict[str, Any]]) -> int:
        if not scores:
            return 50
        weights = {"fact_check": 1.35, "source_credibility": 1.2, "content_rationality": 1.0, "tamper_trace": 1.0, "aigc_detection": 0.9, "risk_content": 1.0, "propagation_risk": 0.85}
        weighted_sum = 0.0
        weight_total = 0.0
        for score in scores:
            weight = weights.get(score.get("agent_key"), 1.0)
            weighted_sum += float(score.get("score", 50)) * weight
            weight_total += weight
        return int(round(weighted_sum / max(weight_total, 1.0)))

    @staticmethod
    def _risk_level(score: int | float) -> str:
        score = int(score)
        if score >= 80:
            return "低风险"
        if score >= 65:
            return "中风险"
        if score >= 45:
            return "较高风险"
        return "高风险"

    @staticmethod
    def _final_verdict(final_score: int | float) -> str:
        final_score = int(final_score)
        if final_score >= 80:
            return "可信度较高"
        if final_score >= 65:
            return "部分可信，建议持续观察"
        if final_score >= 45:
            return "存疑，建议人工复核"
        return "高风险不可信"

    @staticmethod
    def _now() -> str:
        return datetime.utcnow().isoformat(timespec="seconds") + "Z"












