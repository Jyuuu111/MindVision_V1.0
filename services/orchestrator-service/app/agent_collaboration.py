from __future__ import annotations

import os
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any

from agent_prompts import AGENT_PROMPTS, prompt_inventory
from forum_adapter import ForumEngineAdapter
from insight_adapter import InsightEngineAdapter
from knowledge_base import LocalKnowledgeBase
from langgraph_orchestrator import LangGraphAgentOrchestrator
from media_adapter import MediaEngineAdapter
from query_adapter import QueryEngineAdapter


@dataclass
class AgentTurn:
    agent: str
    role: str
    status: str
    summary: str
    prompt_key: str
    tools: list[str]
    output: dict[str, Any] = field(default_factory=dict)
    timestamp: str = field(default_factory=lambda: datetime.utcnow().isoformat(timespec="seconds") + "Z")


class AgentCollaborationOrchestrator:
    """MindVision multi-agent orchestrator.

    The preferred runtime is LangGraph. If LangGraph/LangChain packages are not
    installed yet, this class falls back to the previous adapter-based workflow
    while keeping the same response schema.
    """

    def __init__(self) -> None:
        self.backend = os.getenv("AGENT_ORCHESTRATOR_BACKEND", "langgraph").lower()
        self.max_reflections = int(os.getenv("AGENT_COLLABORATION_MAX_REFLECTIONS", "1"))
        self.context_result_limit = int(os.getenv("AGENT_CONTEXT_RESULT_LIMIT", "10"))
        self.knowledge_top_k = int(os.getenv("KNOWLEDGE_BASE_TOP_K", "5"))

    def run(
        self,
        payload: dict[str, Any],
        contents: list[dict[str, Any]] | None = None,
        risks: list[dict[str, Any]] | None = None,
        reports: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        if self.backend in {"langgraph", "auto"}:
            result = LangGraphAgentOrchestrator().run(payload, contents=contents, risks=risks, reports=reports)
            if result.get("status") != "dependency_missing" or self.backend == "langgraph":
                return result

        return self._run_adapter_fallback(payload, contents or [], risks or [], reports or [])

    def preview(self, query: str, workflow_type: str = "opinion") -> dict[str, Any]:
        if self.backend in {"langgraph", "auto"}:
            preview = LangGraphAgentOrchestrator().preview(query, workflow_type=workflow_type)
            available, reason = LangGraphAgentOrchestrator().available()
            preview["available"] = available
            preview["dependency_status"] = reason
            return preview
        return {
            "query": query or "舆情风险",
            "collaboration_mode": "adapter-fallback",
            "prompts": prompt_inventory(),
            "flow": [
                "用户提问",
                "Query/Media/Insight 并行初步分析",
                "知识库检索",
                "策略制定",
                "深度研究",
                "论坛协作",
                "结果整合",
                "IR 中间表示",
                "报告生成",
            ],
        }

    def _run_adapter_fallback(
        self,
        payload: dict[str, Any],
        contents: list[dict[str, Any]],
        risks: list[dict[str, Any]],
        reports: list[dict[str, Any]],
    ) -> dict[str, Any]:
        query = " ".join((payload.get("query") or "舆情风险").split())
        kb = LocalKnowledgeBase(contents, risks, reports)
        knowledge_context = kb.as_context(query, top_k=self.knowledge_top_k)
        phases = [
            self._phase("1", "用户提问", "FastAPI 主应用接收查询", ["FastAPI 主应用"], "done"),
            self._phase("KB", "知识库检索", "检索本地内容、风险分析和历史报告", ["LocalKnowledgeBase"], "done"),
            self._phase("2", "并行启动", "Query、Media、Insight 三个 Agent 启动", ["Query Agent", "Media Agent", "Insight Agent"], "running"),
        ]

        query_output = QueryEngineAdapter().run_agent(
            {
                "query": query,
                "max_results": int(payload.get("query_max_results") or 7),
                "use_search": bool(payload.get("use_search", True)),
                "provider": payload.get("provider"),
                "tool": payload.get("query_tool") or "basic_search_news",
            }
        )
        media_output = MediaEngineAdapter().search(
            {
                "query": query,
                "max_results": int(payload.get("media_max_results") or 10),
                "provider": payload.get("media_provider") or payload.get("provider"),
                "tool": payload.get("media_tool") or "comprehensive_search",
            }
        )
        insight_output = InsightEngineAdapter().summarize(contents, risks)

        turns = [
            self._turn("QUERY", "query", query_output),
            self._turn("MEDIA", "media", media_output),
            self._turn("INSIGHT", "insight", insight_output),
        ]
        phases.append(
            self._phase(
                "3",
                "初步分析",
                "各 Agent 使用专属工具完成概览搜索和态势分析",
                ["Agent Prompt", "Agent Tools"],
                self._phase_status(turns),
            )
        )

        strategy = self._build_strategy(query, turns)
        phases.append(self._phase("4", "策略制定", "基于初步结果制定分块研究策略", ["Routing Policy"], "done", {"strategy": strategy}))

        deep_output = QueryEngineAdapter().search(
            {
                "query": f"{query} 信息缺口 事实核验 争议点 {knowledge_context[:500]}",
                "max_results": int(payload.get("reflection_max_results") or 20),
                "provider": payload.get("provider"),
                "tool": "deep_search_news",
            }
        )
        deep_turn = self._turn("QUERY", "query", deep_output, role_override="深度研究与专项搜索")
        turns.append(deep_turn)
        phases.extend(
            [
                self._phase("5-N", "循环阶段", "论坛协作 + 深度研究", ["ForumEngine", "所有 Agent"], "running", cyclic=True),
                self._phase("5.1", "深度研究", "基于知识库和初步结论进行专项搜索", ["Query Agent", "KnowledgeBase"], deep_turn.status, cyclic=True),
            ]
        )

        turn_dicts = [asdict(turn) for turn in turns]
        forum = ForumEngineAdapter().host_discussion(turn_dicts, query=query)
        forum_log = ForumEngineAdapter().build_forum_log(turn_dicts, forum.get("speech"))
        phases.extend(
            [
                self._phase("5.2", "论坛协作", "Forum Host 识别共识、冲突和下一轮行动", ["ForumEngine"], str(forum.get("status") or "ok"), {"forum": forum}, cyclic=True),
                self._phase("5.3", "交流融合", "各 Agent 共享论坛结论并形成融合上下文", ["forum_reader"], "done", cyclic=True),
                self._phase("N+1", "结果整合", "Report Agent 收集所有分析结果、论坛内容和知识库上下文", ["Report Agent"], "done"),
            ]
        )

        report_inputs = self._build_report_inputs(query, turn_dicts, forum, forum_log, strategy, knowledge_context)
        document_ir = self._build_document_ir(query, turn_dicts, forum, forum_log, strategy, knowledge_context)
        phases.extend(
            [
                self._phase("N+2", "IR 中间表示", "动态选择模板并装订结构化报告 IR", ["Report Agent", "模板引擎"], "done", {"document_ir": document_ir}),
                self._phase("N+3", "报告生成", "基于 IR 执行质量检测并准备渲染 HTML/Markdown/PDF", ["Report Agent", "装订引擎"], "ready"),
            ]
        )

        return {
            "run_id": f"fallback_{datetime.utcnow().strftime('%Y%m%d_%H%M%S')}",
            "status": self._overall_status(turn_dicts, forum),
            "query": query,
            "collaboration_mode": "adapter-fallback",
            "workflow_phases": phases,
            "strategy": strategy,
            "turns": turn_dicts,
            "forum": forum,
            "forum_log": forum_log,
            "report_inputs": report_inputs,
            "document_ir": document_ir,
            "prompt_inventory": prompt_inventory(),
            "knowledge_context": knowledge_context,
        }

    def _turn(self, agent: str, prompt_key: str, output: dict[str, Any], role_override: str | None = None) -> AgentTurn:
        prompt = AGENT_PROMPTS[prompt_key]
        self._limit_results(output)
        return AgentTurn(
            agent=agent,
            role=role_override or prompt.role,
            status=str(output.get("status") or "ok"),
            summary=self._summarize_output(output),
            prompt_key=prompt_key,
            tools=prompt.tools,
            output=output,
        )

    def _limit_results(self, output: dict[str, Any]) -> None:
        for key in ("results", "webpages"):
            if isinstance(output.get(key), list):
                output[key] = output[key][: self.context_result_limit]

    @staticmethod
    def _phase(
        step: str,
        name: str,
        operation: str,
        components: list[str],
        status: str,
        data: dict[str, Any] | None = None,
        cyclic: bool = False,
    ) -> dict[str, Any]:
        return {
            "step": step,
            "phase_name": name,
            "name": name,
            "operation": operation,
            "components": components,
            "status": status,
            "cyclic": cyclic,
            "data": data or {},
            "timestamp": datetime.utcnow().isoformat(timespec="seconds") + "Z",
        }

    @staticmethod
    def _phase_status(turns: list[AgentTurn]) -> str:
        statuses = {turn.status for turn in turns}
        if "error" in statuses:
            return "error"
        if "config_required" in statuses or "dependency_missing" in statuses:
            return "config_required"
        return "done"

    @staticmethod
    def _build_strategy(query: str, turns: list[AgentTurn]) -> dict[str, Any]:
        return {
            "topic": query,
            "backend": "adapter-fallback",
            "research_blocks": [
                {"name": "事实核验", "owner": "Query Agent", "tools": ["news_search", "knowledge_base_retriever"]},
                {"name": "媒体取证", "owner": "Media Agent", "tools": ["multimodal_search", "media_metadata_inspector"]},
                {"name": "态势研判", "owner": "Insight Agent", "tools": ["local_content_stats", "risk_stats"]},
                {"name": "论坛裁决", "owner": "Forum Host Agent", "tools": ["forum_reader", "routing_policy"]},
            ],
            "basis": [f"{turn.agent}: {turn.summary[:180]}" for turn in turns],
        }

    @staticmethod
    def _build_report_inputs(
        query: str,
        turns: list[dict[str, Any]],
        forum: dict[str, Any],
        forum_log: str,
        strategy: dict[str, Any],
        knowledge_context: str,
    ) -> dict[str, Any]:
        return {
            "query": query,
            "strategy": strategy,
            "reports": turns,
            "forum_logs": forum_log,
            "forum_host_speech": forum.get("speech"),
            "knowledge_context": knowledge_context,
        }

    @staticmethod
    def _build_document_ir(
        query: str,
        turns: list[dict[str, Any]],
        forum: dict[str, Any],
        forum_log: str,
        strategy: dict[str, Any],
        knowledge_context: str,
    ) -> dict[str, Any]:
        return {
            "metadata": {
                "title": f"{query} 智能体协作分析报告",
                "topic": query,
                "template": "mindvision_agent_report",
                "generated_at": datetime.utcnow().isoformat(timespec="seconds") + "Z",
            },
            "sections": [
                {"id": "summary", "title": "综合结论", "body": forum.get("speech") or "Forum Host 已完成多 Agent 结论汇总。"},
                {"id": "knowledge", "title": "知识库参考", "body": knowledge_context},
                {"id": "strategy", "title": "研究策略", "body": strategy},
                {"id": "agent_turns", "title": "Agent 工作记录", "body": turns},
                {"id": "forum_log", "title": "论坛协作日志", "body": forum_log},
            ],
            "quality_checks": [
                {"name": "证据来源可追溯", "status": "pending_review"},
                {"name": "风险等级一致性", "status": "pending_review"},
                {"name": "报告结构完整性", "status": "passed"},
            ],
        }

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
        statuses = {str(turn.get("status")) for turn in turns}
        if statuses == {"ok"} and forum.get("status") == "ok":
            return "ok"
        if "error" in statuses or forum.get("status") == "error":
            return "partial_error"
        if "config_required" in statuses or forum.get("status") == "config_required":
            return "config_required"
        return "partial"
