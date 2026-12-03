from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime


@dataclass
class RuntimeApp:
    name: str
    source_script: str
    target_port: int
    status: str
    description: str


class OrchestratorAdapter:
    """Facade for the migrated BettaFish controller and single-engine apps."""

    def runtime_apps(self) -> list[dict]:
        apps = [
            RuntimeApp("query", "services/query-service/app/query_engine", 0, "adapter_ready", "网页搜索、证据归一化与 LLM 研究 Agent"),
            RuntimeApp("media", "services/media-service/app/media_engine", 0, "adapter_ready", "媒体 URL 解析、多模态搜索和媒体证据适配"),
            RuntimeApp("insight", "services/insight-service/app/insight_engine", 0, "adapter_ready", "舆情聚合、关键词优化和情感洞察"),
            RuntimeApp("forum", "services/forum-service/app/forum_engine", 0, "adapter_ready", "多 Agent 发言监控与主持人会审建议"),
            RuntimeApp("report", "services/report-service/app/report_engine", 0, "adapter_ready", "Document IR、HTML、Markdown、PDF 报告导出"),
        ]
        return [asdict(app) for app in apps]

    def config_schema(self) -> dict:
        return {
            "llm": [
                "QUERY_ENGINE_API_KEY",
                "QUERY_ENGINE_BASE_URL",
                "QUERY_ENGINE_MODEL_NAME",
                "MEDIA_ENGINE_API_KEY",
                "MEDIA_ENGINE_BASE_URL",
                "MEDIA_ENGINE_MODEL_NAME",
                "INSIGHT_ENGINE_API_KEY",
                "INSIGHT_ENGINE_BASE_URL",
                "INSIGHT_ENGINE_MODEL_NAME",
                "REPORT_ENGINE_API_KEY",
                "REPORT_ENGINE_BASE_URL",
                "REPORT_ENGINE_MODEL_NAME",
                "FORUM_HOST_API_KEY",
                "FORUM_HOST_BASE_URL",
                "FORUM_HOST_MODEL_NAME",
            ],
            "search": [
                "SEARCH_TOOL_TYPE",
                "TAVILY_API_KEY",
                "BOCHA_WEB_SEARCH_API_KEY",
                "BOCHA_BASE_URL",
                "ANSPIRE_API_KEY",
                "ANSPIRE_BASE_URL",
                "SEARCH_TIMEOUT",
                "SEARCH_MAX_RETRIES",
            ],
            "agent_collaboration": [
                "AGENT_COLLABORATION_MAX_REFLECTIONS",
                "AGENT_CONTEXT_MAX_CHARS",
                "FORUM_HOST_TRIGGER_TURNS",
            ],
            "sentiment_models": [
                "SENTIMENT_MODEL_BACKEND",
                "SENTIMENT_MODEL_TYPE",
                "SENTIMENT_MODEL_CACHE_DIR",
                "SENTIMENT_MODEL_AUTO_DOWNLOAD",
                "SENTIMENT_TRANSFORMER_MODEL",
                "QWEN3_SENTIMENT_MODEL_TYPE",
                "QWEN3_SENTIMENT_MODEL_SIZE",
            ],
            "database": ["DB_DIALECT", "DB_HOST", "DB_PORT", "DB_USER", "DB_PASSWORD", "DB_NAME"],
            "source_reference": "services/orchestrator-service/app",
        }

    def workflow_preview(self, query: str) -> dict:
        topic = query or "舆情风险"
        return {
            "workflow_id": "bettafish_full_pipeline",
            "topic": topic,
            "status": "adapter_ready",
            "created_at": datetime.utcnow().isoformat(timespec="seconds") + "Z",
            "steps": [
                {"id": "query", "label": "QueryEngine 搜索与研究 Agent", "state": "real_adapter"},
                {"id": "media", "label": "MediaEngine 媒体解析与搜索", "state": "real_adapter"},
                {"id": "insight", "label": "InsightEngine 聚合洞察与情感分析", "state": "adapter_ready"},
                {"id": "forum", "label": "ForumEngine 多 Agent 会审建议", "state": "adapter_ready"},
                {"id": "collaboration", "label": "AgentCollaboration 共享上下文与主持人编排", "state": "active"},
                {"id": "report", "label": "ReportEngine 生成 IR/HTML/PDF/Markdown", "state": "real_adapter"},
                {"id": "mindvision", "label": "MindVision 内容、风险和报告入库", "state": "active"},
            ],
            "source_reference": "services/orchestrator-service/app",
        }

    def capabilities(self) -> dict:
        return {
            "name": "BettaFish Orchestrator",
            "source_path": "services/orchestrator-service/app",
            "features": [
                "BettaFish pipeline facade",
                "runtime app inventory",
                "configuration schema",
                "workflow preview",
                "multi-agent collaboration orchestration",
                "FastAPI integration",
            ],
            "mvp_mode": "adapter-ready",
        }
