from __future__ import annotations

import sys
import uuid
from io import BytesIO
import hashlib
import json
import os
import secrets
from tempfile import NamedTemporaryFile
import time
from html import escape
from pathlib import Path
from datetime import datetime, timedelta
from types import SimpleNamespace

from celery import Celery
from fastapi import APIRouter, Body, Depends, File, Form, HTTPException, Query, Response, UploadFile
from sqlalchemy import delete, desc, func, or_, select, text
from sqlalchemy.orm import Session, selectinload

from app.core.config import get_settings
from app.core.auth import bearer, current_user, require_admin
from app.db.models import (
    AdminUser,
    LoginSession,
    AgentRun,
    AnnotationSession,
    Base,
    ContentItem,
    CrawlTask,
    KnowledgeBaseCollection,
    KnowledgeDocumentRecord,
    Report,
    RiskAnalysis,
    UiPageSnapshot,
    WorkflowJob,
)
from app.db.session import engine, get_db
from app.schemas.api import (
    ContentDetailOut,
    ContentOut,
    CrawlTaskCreate,
    CrawlTaskOut,
    Page,
    ReportDetailOut,
    ReportOut,
    RiskDetailOut,
    RiskOut,
)

ROOT = Path(__file__).resolve().parents[4]
V2_CHECKPOINT_DIR = ROOT / "data" / "runtime-checkpoints"
V2_REPORT_DIR = ROOT / "data" / "mcp-reports"
sys.path.insert(0, str(ROOT / "services" / "collector-service" / "app"))
sys.path.insert(0, str(ROOT / "services" / "risk-engine" / "app"))
sys.path.insert(0, str(ROOT / "services" / "report-service" / "app"))
sys.path.insert(0, str(ROOT / "services" / "query-service" / "app"))
sys.path.insert(0, str(ROOT / "services" / "media-service" / "app"))
sys.path.insert(0, str(ROOT / "services" / "insight-service" / "app"))
sys.path.insert(0, str(ROOT / "services" / "forum-service" / "app"))
sys.path.insert(0, str(ROOT / "services" / "sentiment-service" / "app"))
sys.path.insert(0, str(ROOT / "services" / "orchestrator-service" / "app"))
sys.path.insert(0, str(ROOT / "services" / "export-service" / "app"))

from agent_collaboration import AgentCollaborationOrchestrator  # noqa: E402
from agent_prompts import prompt_inventory, workbench_catalog  # noqa: E402
from collector import MindSpiderCollector  # noqa: E402
from export_adapter import ExportAdapter  # noqa: E402
from forum_adapter import ForumEngineAdapter  # noqa: E402
from generator import generate_content_risk_report  # noqa: E402
from insight_adapter import InsightEngineAdapter  # noqa: E402
from media_adapter import MediaEngineAdapter  # noqa: E402
from orchestrator_adapter import OrchestratorAdapter  # noqa: E402
from query_adapter import QueryEngineAdapter  # noqa: E402
from provider_auth import resolve_api_key  # noqa: E402
from rules import analyze_text  # noqa: E402
from sentiment_adapter import SentimentAdapter  # noqa: E402
from app.services.report_pdf import render_report_pdf, store_report_artifacts


router = APIRouter()

ANNOTATION_PACK_CANDIDATES = (
    ROOT / "output" / "annotations" / "pack.json",
    ROOT / "apps" / "api-server" / "static" / "annotations" / "pack.json",
    Path("/workspace/output/annotations/pack.json"),
)
ANNOTATION_WORKBENCH = (
    ROOT / "apps" / "api-server" / "static" / "annotation-workbench.html",
    Path("/workspace/apps/api-server/static/annotation-workbench.html"),
)


def _annotation_pack() -> dict:
    for path in ANNOTATION_PACK_CANDIDATES:
        try:
            if path.exists():
                return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
    raise HTTPException(status_code=503, detail="标注数据包尚未生成，请先准备冻结语料")


def _annotation_state(db: Session, pack_id: str) -> AnnotationSession:
    row = db.get(AnnotationSession, pack_id)
    if row:
        return row
    row = AnnotationSession(pack_id=pack_id, revision=0, annotations={})
    db.add(row)
    db.flush()
    return row


def _celery_client() -> Celery:
    settings = get_settings()
    return Celery("mindvision_api_client", broker=settings.celery_broker_url, backend=settings.celery_result_backend)


def _enqueue_task(name: str, *args):
    try:
        return _celery_client().send_task(name, args=list(args))
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"异步任务队列不可用：{exc}") from exc

ENV_FILE = ROOT / ".env"
UI_PAGE_CACHE_TTL_SECONDS = 60
_ui_page_cache: dict[str, tuple[float, dict]] = {}
# Version the key so a page cached before the V2 read-through was deployed
# cannot mask newly available Harness checkpoints or MCP report artifacts.
# Bump the UI payload namespace when card composition changes so a browser
# never keeps rendering an older dashboard shape from Redis.
UI_PAGE_REDIS_PREFIX = "mindvision:v2.1:ui_page:"
AGENT_STATUS_CACHE_TTL_SECONDS = 120
KNOWLEDGE_BUCKET = "mindvision-knowledge"

DEFAULT_KNOWLEDGE_BASES = [
    {
        "slug": "public_opinion",
        "name": "舆情分析知识库",
        "domain": "opinion",
        "description": "用于热点事件识别、情绪态势、传播路径、群体画像和处置建议。",
    },
    {
        "slug": "fact_check",
        "name": "事实核查知识库",
        "domain": "verification",
        "description": "用于事实主张拆解、权威来源比对、证据链校验和真假研判。",
    },
    {
        "slug": "media_forensics",
        "name": "多媒体取证知识库",
        "domain": "verification",
        "description": "用于图片、视频、截图、AIGC 痕迹、篡改痕迹和反向检索线索。",
    },
    {
        "slug": "policy_regulation",
        "name": "政策法规知识库",
        "domain": "support",
        "description": "用于风险内容识别、合规边界、政策条款和平台治理依据。",
    },
    {
        "slug": "risk_taxonomy",
        "name": "风险类型与处置知识库",
        "domain": "support",
        "description": "用于风险等级、风险类型、预警阈值、人工复核和处置流程。",
    },
    {
        "slug": "platform_patterns",
        "name": "平台传播规律知识库",
        "domain": "opinion",
        "description": "用于微博、抖音、小红书、B站、新闻媒体等平台的传播机制和账号行为特征。",
    },
]

AGENT_RUNTIME_SPECS = [
    {"key": "query", "name": "Query Agent", "group": "舆情分析智能体", "domain": "舆情分析", "input": "文本/网页/社媒", "capability": "事实线索检索、权威来源识别、信息缺口发现", "tools": "LLM、搜索 API、知识库", "env_prefix": "QUERY_ENGINE", "requires_search": True},
    {"key": "media", "name": "Media Agent", "group": "舆情分析智能体", "domain": "舆情分析", "input": "图片/视频/链接", "capability": "多模态线索检索、媒体疑点识别", "tools": "搜索 API、媒体元数据", "env_prefix": "MEDIA_ENGINE", "requires_search": True},
    {"key": "insight", "name": "Insight Agent", "group": "舆情分析智能体", "domain": "舆情分析", "input": "本地内容/风险结果", "capability": "态势聚合、情绪趋势、风险分布", "tools": "PostgreSQL、统计聚合", "local": True},
    {"key": "forum", "name": "Forum Host Agent", "group": "舆情分析智能体", "domain": "舆情分析", "input": "多 Agent 结论", "capability": "共识归纳、冲突识别、下一轮调度", "tools": "LLM、论坛日志、记忆", "env_prefix": "FORUM_HOST"},
    {"key": "report", "name": "Report Agent", "group": "舆情分析智能体", "domain": "舆情分析", "input": "Agent 结论/论坛日志", "capability": "报告 IR、质量检测、最终报告生成", "tools": "模板、MinIO、知识库", "env_prefix": "REPORT_ENGINE"},
    {"key": "fact_check", "name": "事实核查Agent", "group": "真假研判智能体", "domain": "真假研判", "input": "文本/网页/社媒", "capability": "事实主张拆解、证据验证、结论识别", "tools": "LLM、搜索、Qdrant", "env_prefix": "FACT_CHECK_AGENT", "fallback_prefix": "VERIFICATION_AGENT"},
    {"key": "content_rationality", "name": "内容合理性Agent", "group": "真假研判智能体", "domain": "真假研判", "input": "文本/标题/评论", "capability": "逻辑一致性、时间线、极端表述识别", "tools": "LLM、规则引擎、知识库", "env_prefix": "CONTENT_RATIONALITY_AGENT", "fallback_prefix": "VERIFICATION_AGENT"},
    {"key": "source_credibility", "name": "来源可信度Agent", "group": "真假研判智能体", "domain": "真假研判", "input": "链接/账号/来源链", "capability": "来源主体、原始出处、交叉来源支持", "tools": "LLM、搜索、知识库", "env_prefix": "SOURCE_CREDIBILITY_AGENT", "fallback_prefix": "VERIFICATION_AGENT"},
    {"key": "tamper_trace", "name": "篡改痕迹Agent", "group": "真假研判智能体", "domain": "真假研判", "input": "图片/视频/截图", "capability": "拼接、改字、旧图新传、上下文裁剪识别", "tools": "LLM、媒体取证、反向搜索", "env_prefix": "TAMPER_TRACE_AGENT", "fallback_prefix": "VERIFICATION_AGENT"},
    {"key": "aigc_detection", "name": "AIGC检测Agent", "group": "真假研判智能体", "domain": "真假研判", "input": "文本/图片/视频", "capability": "AI 生成识别、模板化识别、置信度评分", "tools": "LLM、检测规则、搜索", "env_prefix": "AIGC_DETECTION_AGENT", "fallback_prefix": "VERIFICATION_AGENT"},
    {"key": "risk_content", "name": "风险内容Agent", "group": "真假研判智能体", "domain": "真假研判", "input": "文本/社媒/评论", "capability": "谣言、煽动、不良内容与公共安全风险识别", "tools": "LLM、风险规则、知识库", "env_prefix": "RISK_CONTENT_AGENT", "fallback_prefix": "VERIFICATION_AGENT"},
    {"key": "propagation_risk", "name": "传播风险Agent", "group": "真假研判智能体", "domain": "真假研判", "input": "社媒/关系数据", "capability": "传播速度、平台覆盖、关键节点放大风险", "tools": "LLM、传播图谱、时序分析", "env_prefix": "PROPAGATION_RISK_AGENT", "fallback_prefix": "VERIFICATION_AGENT"},
    {"key": "task_planner", "name": "任务编排Agent", "group": "通用支持智能体", "domain": "通用支撑", "input": "任务参数", "capability": "任务分解、链路选择、执行调度", "tools": "LangGraph、状态管理、路由", "env_prefix": "TASK_PLANNER_AGENT", "fallback_prefix": "VERIFICATION_AGENT"},
    {"key": "host", "name": "主持人Agent", "group": "通用支持智能体", "domain": "通用支撑", "input": "多 Agent 结论", "capability": "多智能体讨论、分歧裁决、最终建议", "tools": "LLM、条件边、记忆", "env_prefix": "HOST_AGENT", "fallback_prefix": "VERIFICATION_AGENT"},
    {"key": "evidence_manager", "name": "证据管理Agent", "group": "通用支持智能体", "domain": "通用支撑", "input": "证据/评分/引用", "capability": "证据归集、冲突检查、版本追踪", "tools": "LLM、Qdrant、PostgreSQL", "env_prefix": "EVIDENCE_MANAGER_AGENT", "fallback_prefix": "VERIFICATION_AGENT"},
    {"key": "report_generator", "name": "报告生成Agent", "group": "通用支持智能体", "domain": "通用支撑", "input": "IR/评分/证据链", "capability": "报告生成、模板渲染、质量检测", "tools": "LLM、模板、MinIO", "env_prefix": "REPORT_GENERATOR_AGENT", "fallback_prefix": "VERIFICATION_AGENT"},
]

SETTING_GROUPS = [
    {
        "id": "llm_agents",
        "title": "LLM Agent 模型与 API",
        "description": "为不同 Agent 设置 OpenAI-compatible API、模型名称和 Base URL。",
        "fields": [
            {"key": "QUERY_ENGINE_API_KEY", "label": "Query Agent API Key", "type": "secret"},
            {"key": "QUERY_ENGINE_BASE_URL", "label": "Query Agent Base URL", "type": "text"},
            {"key": "QUERY_ENGINE_MODEL_NAME", "label": "Query Agent 模型", "type": "model"},
            {"key": "MEDIA_ENGINE_API_KEY", "label": "Media Agent API Key", "type": "secret"},
            {"key": "MEDIA_ENGINE_BASE_URL", "label": "Media Agent Base URL", "type": "text"},
            {"key": "MEDIA_ENGINE_MODEL_NAME", "label": "Media Agent 模型", "type": "model"},
            {"key": "INSIGHT_ENGINE_API_KEY", "label": "Insight Agent API Key", "type": "secret"},
            {"key": "INSIGHT_ENGINE_BASE_URL", "label": "Insight Agent Base URL", "type": "text"},
            {"key": "INSIGHT_ENGINE_MODEL_NAME", "label": "Insight Agent 模型", "type": "model"},
            {"key": "REPORT_ENGINE_API_KEY", "label": "Report Agent API Key", "type": "secret"},
            {"key": "REPORT_ENGINE_BASE_URL", "label": "Report Agent Base URL", "type": "text"},
            {"key": "REPORT_ENGINE_MODEL_NAME", "label": "Report Agent 模型", "type": "model"},
            {"key": "FORUM_HOST_API_KEY", "label": "Review/Host Agent API Key", "type": "secret"},
            {"key": "FORUM_HOST_BASE_URL", "label": "Review/Host Agent Base URL", "type": "text"},
            {"key": "FORUM_HOST_MODEL_NAME", "label": "Review/Host Agent 模型", "type": "model"},
            {"key": "VERIFICATION_AGENT_API_KEY", "label": "真假研判统一 API Key", "type": "secret"},
            {"key": "VERIFICATION_AGENT_BASE_URL", "label": "真假研判统一 Base URL", "type": "text"},
            {"key": "VERIFICATION_AGENT_MODEL_NAME", "label": "真假研判统一模型", "type": "model"},
            {"key": "VERIFICATION_AGENT_TEMPERATURE", "label": "真假研判 temperature", "type": "number"},
            {"key": "VERIFICATION_AGENT_MAX_TOKENS", "label": "真假研判 max tokens", "type": "number"},
            {"key": "VERIFICATION_AGENT_REQUEST_TIMEOUT", "label": "真假研判超时秒数", "type": "number"},
            {"key": "FACT_CHECK_AGENT_MODEL_NAME", "label": "事实核查 Agent 模型", "type": "model"},
            {"key": "FACT_CHECK_AGENT_TEMPERATURE", "label": "事实核查 temperature", "type": "number"},
            {"key": "FACT_CHECK_AGENT_MAX_TOKENS", "label": "事实核查 max tokens", "type": "number"},
            {"key": "CONTENT_RATIONALITY_AGENT_MODEL_NAME", "label": "内容合理性 Agent 模型", "type": "model"},
            {"key": "CONTENT_RATIONALITY_AGENT_TEMPERATURE", "label": "内容合理性 temperature", "type": "number"},
            {"key": "CONTENT_RATIONALITY_AGENT_MAX_TOKENS", "label": "内容合理性 max tokens", "type": "number"},
            {"key": "SOURCE_CREDIBILITY_AGENT_MODEL_NAME", "label": "来源可信度 Agent 模型", "type": "model"},
            {"key": "SOURCE_CREDIBILITY_AGENT_TEMPERATURE", "label": "来源可信度 temperature", "type": "number"},
            {"key": "SOURCE_CREDIBILITY_AGENT_MAX_TOKENS", "label": "来源可信度 max tokens", "type": "number"},
            {"key": "TAMPER_TRACE_AGENT_MODEL_NAME", "label": "篡改痕迹 Agent 模型", "type": "model"},
            {"key": "TAMPER_TRACE_AGENT_TEMPERATURE", "label": "篡改痕迹 temperature", "type": "number"},
            {"key": "TAMPER_TRACE_AGENT_MAX_TOKENS", "label": "篡改痕迹 max tokens", "type": "number"},
            {"key": "AIGC_DETECTION_AGENT_MODEL_NAME", "label": "AIGC 检测 Agent 模型", "type": "model"},
            {"key": "AIGC_DETECTION_AGENT_TEMPERATURE", "label": "AIGC 检测 temperature", "type": "number"},
            {"key": "AIGC_DETECTION_AGENT_MAX_TOKENS", "label": "AIGC 检测 max tokens", "type": "number"},
            {"key": "RISK_CONTENT_AGENT_MODEL_NAME", "label": "风险内容 Agent 模型", "type": "model"},
            {"key": "RISK_CONTENT_AGENT_TEMPERATURE", "label": "风险内容 temperature", "type": "number"},
            {"key": "RISK_CONTENT_AGENT_MAX_TOKENS", "label": "风险内容 max tokens", "type": "number"},
            {"key": "PROPAGATION_RISK_AGENT_MODEL_NAME", "label": "传播风险 Agent 模型", "type": "model"},
            {"key": "PROPAGATION_RISK_AGENT_TEMPERATURE", "label": "传播风险 temperature", "type": "number"},
            {"key": "PROPAGATION_RISK_AGENT_MAX_TOKENS", "label": "传播风险 max tokens", "type": "number"},
            {"key": "TASK_PLANNER_AGENT_MODEL_NAME", "label": "任务编排 Agent 模型", "type": "model"},
            {"key": "EVIDENCE_MANAGER_AGENT_MODEL_NAME", "label": "证据管理 Agent 模型", "type": "model"},
            {"key": "HOST_AGENT_MODEL_NAME", "label": "主持人 Agent 模型", "type": "model"},
            {"key": "REPORT_GENERATOR_AGENT_MODEL_NAME", "label": "报告生成 Agent 模型", "type": "model"},
        ],
    },
    {
        "id": "search",
        "title": "真实搜索 API",
        "description": "配置 Tavily、Bocha 或 Anspire 搜索源，以及超时和失败重试策略。",
        "fields": [
            {"key": "SEARCH_TOOL_TYPE", "label": "搜索工具", "type": "select", "options": ["tavily", "bocha", "anspire"]},
            {"key": "TAVILY_API_KEY", "label": "Tavily API Key", "type": "secret"},
            {"key": "BOCHA_WEB_SEARCH_API_KEY", "label": "Bocha Web Search API Key", "type": "secret"},
            {"key": "BOCHA_BASE_URL", "label": "Bocha Base URL", "type": "text"},
            {"key": "ANSPIRE_API_KEY", "label": "Anspire API Key", "type": "secret"},
            {"key": "ANSPIRE_BASE_URL", "label": "Anspire Base URL", "type": "text"},
            {"key": "SEARCH_TIMEOUT", "label": "搜索超时秒数", "type": "number"},
            {"key": "SEARCH_MAX_RETRIES", "label": "失败重试次数", "type": "number"},
        ],
    },
    {
        "id": "crawler",
        "title": "爬虫与采集方式",
        "description": "设置手动导入、关键词检索和网页链接采集。",
        "fields": [
            {
                "key": "CRAWLER_MODE",
                "label": "采集模式",
                "type": "select",
                "options": ["multi_platform_adapter", "manual_adapter", "keyword_adapter", "url_adapter"],
            },
            {"key": "CRAWLER_PLATFORM", "label": "默认平台", "type": "select", "options": ["multi", "weibo", "xhs", "douyin", "bilibili", "web"]},
            {"key": "CRAWLER_MAX_ITEMS", "label": "单次最大采集量", "type": "number"},
        ],
    },
    {
        "id": "agent_runtime",
        "title": "Agent 协作策略",
        "description": "控制上下文长度、反思轮次和主持 Agent 介入时机。",
        "fields": [
            {"key": "AGENT_COLLABORATION_MAX_REFLECTIONS", "label": "最大反思轮次", "type": "number"},
            {"key": "AGENT_CONTEXT_MAX_CHARS", "label": "上下文最大字符数", "type": "number"},
            {"key": "AGENT_JSON_REPAIR_RETRIES", "label": "JSON 解析重试次数", "type": "number"},
            {"key": "AGENT_JSON_RETRY_MAX_TOKENS", "label": "JSON 重试最大 tokens", "type": "number"},
            {"key": "KNOWLEDGE_BASE_BACKEND", "label": "知识库后端", "type": "select", "options": ["qdrant", "local"]},
            {"key": "KNOWLEDGE_BASE_TOP_K", "label": "知识库召回数量", "type": "number"},
            {"key": "KNOWLEDGE_EMBEDDING_API_KEY", "label": "知识库 Embedding API Key", "type": "secret"},
            {"key": "KNOWLEDGE_EMBEDDING_BASE_URL", "label": "知识库 Embedding Base URL", "type": "text"},
            {"key": "KNOWLEDGE_EMBEDDING_MODEL", "label": "知识库 Embedding 模型", "type": "model"},
            {"key": "KNOWLEDGE_EMBEDDING_DIM", "label": "Embedding 维度", "type": "number"},
            {"key": "QDRANT_COLLECTION", "label": "Qdrant Collection", "type": "text"},
            {"key": "QDRANT_TIMEOUT", "label": "Qdrant 超时秒数", "type": "number"},
            {"key": "FORUM_HOST_TRIGGER_TURNS", "label": "主持 Agent 触发轮次", "type": "number"},
        ],
    },
    {
        "id": "local_models",
        "title": "情感模型与本地推理",
        "description": "配置词典模型、传统机器学习模型、Transformer 或 Qwen3 本地模型。",
        "fields": [
            {
                "key": "SENTIMENT_MODEL_BACKEND",
                "label": "情感分析后端",
                "type": "select",
                "options": ["lexicon", "machine_learning", "multilingual_transformer", "qwen3"],
            },
            {"key": "SENTIMENT_MODEL_TYPE", "label": "传统模型类型", "type": "select", "options": ["bayes", "svm", "random_forest"]},
            {"key": "SENTIMENT_MODEL_CACHE_DIR", "label": "模型缓存路径", "type": "text"},
            {"key": "SENTIMENT_MODEL_AUTO_DOWNLOAD", "label": "允许自动下载模型", "type": "boolean"},
            {"key": "SENTIMENT_TRANSFORMER_MODEL", "label": "Transformer 模型名", "type": "text"},
            {"key": "QWEN3_SENTIMENT_MODEL_TYPE", "label": "Qwen3 模型类型", "type": "select", "options": ["embedding", "causal_lm"]},
            {"key": "QWEN3_SENTIMENT_MODEL_SIZE", "label": "Qwen3 模型大小", "type": "select", "options": ["0.6B", "1.7B", "4B", "8B"]},
        ],
    },
]

SECRET_SETTING_KEYS = {
    field["key"]
    for group in SETTING_GROUPS
    for field in group["fields"]
    if field["type"] == "secret"
}

SETTING_KEYS = {
    field["key"]
    for group in SETTING_GROUPS
    for field in group["fields"]
}
SETTING_KEYS.update(
    {
        "AGENT_ORCHESTRATOR_BACKEND",
        "KNOWLEDGE_BASE_ENABLED",
        "KNOWLEDGE_BASE_TOP_K",
    }
)


def _settings_values() -> dict:
    settings = get_settings()
    raw = settings.model_dump()
    values = {}
    for key in SETTING_KEYS:
        value = raw.get(key.lower())
        values[key] = {
            "value": "" if key in SECRET_SETTING_KEYS else value,
            "configured": bool(value) if key in SECRET_SETTING_KEYS else None,
        }
    return values


def _redis_client():
    try:
        import redis

        return redis.Redis.from_url(get_settings().redis_url, decode_responses=True, socket_connect_timeout=1)
    except Exception:
        return None


def _cache_get_json(key: str) -> dict | None:
    client = _redis_client()
    if client:
        try:
            cached = client.get(key)
            return json.loads(cached) if cached else None
        except Exception:
            pass
    memory_key = key.removeprefix(UI_PAGE_REDIS_PREFIX)
    cached = _ui_page_cache.get(memory_key)
    if cached and time.time() - cached[0] <= UI_PAGE_CACHE_TTL_SECONDS:
        return cached[1]
    return None


def _cache_set_json(key: str, value: dict, ttl_seconds: int = UI_PAGE_CACHE_TTL_SECONDS) -> None:
    client = _redis_client()
    if client:
        try:
            client.setex(key, ttl_seconds, json.dumps(value, ensure_ascii=False, default=str))
            return
        except Exception:
            pass
    memory_key = key.removeprefix(UI_PAGE_REDIS_PREFIX)
    _ui_page_cache[memory_key] = (time.time(), value)


def _clear_ui_page_cache() -> None:
    _ui_page_cache.clear()
    client = _redis_client()
    if not client:
        return
    try:
        for key in client.scan_iter(f"{UI_PAGE_REDIS_PREFIX}*"):
            client.delete(key)
    except Exception:
        return


def _clear_agent_status_cache() -> None:
    client = _redis_client()
    if not client:
        return
    try:
        for key in client.scan_iter("mindvision:agent_provider:*"):
            client.delete(key)
    except Exception:
        return


def _minio_client():
    try:
        import boto3
        from botocore.config import Config

        settings = get_settings()
        return boto3.client(
            "s3",
            endpoint_url=settings.minio_endpoint,
            aws_access_key_id=settings.minio_access_key,
            aws_secret_access_key=settings.minio_secret_key,
            region_name="us-east-1",
            config=Config(connect_timeout=1, read_timeout=1, retries={"max_attempts": 1}),
        )
    except Exception:
        return None


def _store_report_files(report_id: str, generated: dict) -> str | None:
    return store_report_artifacts(
        report_id,
        str(generated.get("title") or "MindVision 报告"),
        str(generated.get("markdown") or ""),
        str(generated.get("html") or ""),
    )

def _ensure_bucket(client, bucket: str) -> None:
    buckets = {item["Name"] for item in client.list_buckets().get("Buckets", [])}
    if bucket not in buckets:
        client.create_bucket(Bucket=bucket)


def _store_knowledge_file(document_id: str, filename: str, content: bytes, content_type: str) -> str | None:
    client = _minio_client()
    if not client:
        return None
    key = f"knowledge/{document_id}/{Path(filename).name}"
    try:
        _ensure_bucket(client, KNOWLEDGE_BUCKET)
        client.put_object(
            Bucket=KNOWLEDGE_BUCKET,
            Key=key,
            Body=content,
            ContentType=content_type or "application/octet-stream",
        )
        return key
    except Exception:
        return None


def _decode_text_upload(content: bytes) -> str:
    for encoding in ("utf-8", "utf-8-sig", "gb18030"):
        try:
            return content.decode(encoding)
        except UnicodeDecodeError:
            continue
    return content.decode("utf-8", errors="ignore")


def _extract_upload_text(filename: str, content_type: str, content: bytes) -> str:
    suffix = Path(filename).suffix.lower()
    normalized_type = (content_type or "").lower()
    if suffix in {".txt", ".md", ".csv", ".json", ".yaml", ".yml"} or normalized_type.startswith("text/"):
        return _decode_text_upload(content)
    if suffix == ".pdf" or normalized_type == "application/pdf":
        try:
            from pypdf import PdfReader
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"PDF text extraction requires pypdf: {exc}") from exc
        reader = PdfReader(BytesIO(content))
        pages = [(page.extract_text() or "") for page in reader.pages]
        return "\n\n".join(page for page in pages if page.strip())
    raise HTTPException(status_code=400, detail="only text, markdown, csv, json, yaml and pdf files are supported")


def _qdrant_upsert_knowledge_document(collection: KnowledgeBaseCollection, document: KnowledgeDocumentRecord) -> str:
    settings = get_settings()
    # Resolve embeddings with the same provider/key-file policy as Agent calls.
    # A blank API_KEY in Settings is expected when credentials live in
    # MINDVISION_API_KEY_FILE; do not silently downgrade to an unindexed KB.
    api_key = _setting_value("KNOWLEDGE_EMBEDDING_API_KEY") or _setting_value("OPENAI_API_KEY") or _setting_value("QUERY_ENGINE_API_KEY")
    if not api_key:
        api_key, _ = resolve_api_key("KNOWLEDGE_EMBEDDING_API_KEY")
    if not api_key:
        api_key, _ = resolve_api_key("QUERY_ENGINE_API_KEY")
    if not api_key:
        return "config_required"
    base_url = _setting_value("KNOWLEDGE_EMBEDDING_BASE_URL") or _setting_value("OPENAI_BASE_URL") or _setting_value("QUERY_ENGINE_BASE_URL") or settings.knowledge_embedding_base_url
    model = _setting_value("KNOWLEDGE_EMBEDDING_MODEL") or settings.knowledge_embedding_model
    qdrant_url = settings.qdrant_url.rstrip("/")
    qdrant_collection = collection.qdrant_collection or f"mindvision_kb_{collection.slug}"
    timeout = float(_setting_value("QDRANT_TIMEOUT") or "20")

    try:
        import requests
        from openai import OpenAI

        exists = requests.get(f"{qdrant_url}/collections/{qdrant_collection}", timeout=timeout)
        if exists.status_code != 200:
            created = requests.put(
                f"{qdrant_url}/collections/{qdrant_collection}",
                json={"vectors": {"size": settings.knowledge_embedding_dim, "distance": "Cosine"}},
                timeout=timeout,
            )
            created.raise_for_status()

        client = OpenAI(api_key=api_key, base_url=base_url)
        chunks = _chunk_text(f"{document.title}\n{document.text}", max_chars=1800)
        points = []
        for index, chunk in enumerate(chunks):
            embedding = client.embeddings.create(model=model, input=chunk or " ")
            points.append(
                {
                    "id": str(uuid.uuid5(uuid.NAMESPACE_URL, f"{document.id}:{index}")),
                    "vector": list(embedding.data[0].embedding),
                    "payload": {
                        "id": document.id,
                        "collection_id": collection.id,
                        "collection_slug": collection.slug,
                        "title": document.title,
                        "filename": document.filename,
                        "text": chunk,
                        "source": "uploaded_knowledge",
                        "metadata": document.extra_metadata or {},
                    },
                }
            )
        if not points:
            return "empty_text"
        response = requests.put(
            f"{qdrant_url}/collections/{qdrant_collection}/points?wait=true",
            json={"points": points},
            timeout=max(timeout, 60),
        )
        response.raise_for_status()
        return "indexed"
    except Exception as exc:
        document.extra_metadata = {**(document.extra_metadata or {}), "vector_error": str(exc)}
        return "error"


def _chunk_text(text: str, max_chars: int = 1800) -> list[str]:
    cleaned = "\n".join(line.strip() for line in (text or "").splitlines() if line.strip())
    if not cleaned:
        return []
    chunks = []
    start = 0
    while start < len(cleaned):
        chunks.append(cleaned[start : start + max_chars])
        start += max_chars
    return chunks


def _setting_value(key: str) -> str:
    raw = get_settings().model_dump().get(key.lower())
    if raw is None:
        raw = os.getenv(key, "")
    return str(raw or "").strip()


def _first_setting(*keys: str) -> tuple[str, str]:
    for key in keys:
        value = _setting_value(key)
        if value:
            return key, value
    # Runtime can use a project-local test key file without exposing it through
    # the Settings response. Reflect that in agent availability diagnostics.
    if keys and keys[0].endswith("_API_KEY"):
        resolved, source = resolve_api_key(keys[0])
        if resolved:
            return source, resolved
    return keys[0], ""


def _active_search_provider_status() -> dict:
    provider = (_setting_value("SEARCH_TOOL_TYPE") or "tavily").lower()
    if provider == "bocha":
        key = _setting_value("BOCHA_WEB_SEARCH_API_KEY")
    elif provider == "anspire":
        key = _setting_value("ANSPIRE_API_KEY")
    else:
        key = _setting_value("TAVILY_API_KEY")
    return {"provider": provider, "configured": bool(key)}


def _validate_openai_provider(base_url: str, api_key: str, model: str) -> tuple[bool, str]:
    cache_key = "mindvision:agent_provider:" + hashlib.sha256(f"{base_url}|{api_key}|{model}".encode("utf-8")).hexdigest()
    cached = _cache_get_json(cache_key)
    if cached:
        return bool(cached.get("ok")), str(cached.get("reason") or "")

    try:
        import requests

        endpoint = (base_url or "https://api.openai.com/v1").rstrip("/") + "/models"
        response = requests.get(endpoint, headers={"Authorization": f"Bearer {api_key}"}, timeout=5)
        if response.status_code in {401, 403}:
            result = {"ok": False, "reason": f"provider rejected key with HTTP {response.status_code}"}
        elif response.status_code >= 500:
            result = {"ok": False, "reason": f"provider unavailable HTTP {response.status_code}"}
        else:
            result = {"ok": True, "reason": "provider reachable"}
    except Exception as exc:
        result = {"ok": False, "reason": str(exc)}
    _cache_set_json(cache_key, result, AGENT_STATUS_CACHE_TTL_SECONDS)
    return bool(result["ok"]), str(result["reason"])


def _agent_statuses(validate_remote: bool = True) -> list[dict]:
    search_status = _active_search_provider_status()
    items: list[dict] = []
    provider_checked: dict[tuple[str, str, str], tuple[bool, str]] = {}
    for spec in AGENT_RUNTIME_SPECS:
        status = "在线"
        reason = "本地能力可用"
        configured = True
        if spec.get("local"):
            pass
        else:
            prefix = str(spec["env_prefix"])
            fallback = str(spec.get("fallback_prefix") or "")
            api_env, api_key = _first_setting(f"{prefix}_API_KEY", *( [f"{fallback}_API_KEY"] if fallback else [] ))
            base_env, base_url = _first_setting(f"{prefix}_BASE_URL", *( [f"{fallback}_BASE_URL"] if fallback else [] ), "OPENAI_BASE_URL")
            model_env, model = _first_setting(f"{prefix}_MODEL_NAME", *( [f"{fallback}_MODEL_NAME"] if fallback else [] ))
            configured = bool(api_key and model)
            if not configured:
                status = "离线"
                missing = []
                if not api_key:
                    missing.append(api_env)
                if not model:
                    missing.append(model_env)
                reason = "缺少配置：" + "、".join(missing)
            elif validate_remote:
                provider_key = (base_url or "https://api.openai.com/v1", api_key, model)
                if provider_key not in provider_checked:
                    provider_checked[provider_key] = _validate_openai_provider(provider_key[0], provider_key[1], provider_key[2])
                ok, validate_reason = provider_checked[provider_key]
                if not ok:
                    status = "离线"
                    reason = f"模型服务不可用：{validate_reason}"
                else:
                    reason = "模型服务可达"

        if status == "在线" and spec.get("requires_search") and not search_status["configured"]:
            status = "离线"
            configured = False
            reason = f"缺少当前搜索源 {search_status['provider']} 的 API Key"

        items.append(
            {
                "key": spec["key"],
                "name": spec["name"],
                "group": spec["group"],
                "domain": spec["domain"],
                "input": spec["input"],
                "capability": spec["capability"],
                "tools": spec["tools"],
                "status": status,
                "configured": configured,
                "reason": reason,
                "tasks": 0,
                "success": "-" if status == "离线" else "在线",
            }
        )
    return items


def _risk_level_name(level: str) -> str:
    return {"L1": "低风险", "L2": "较低风险", "L3": "中风险", "L4": "高风险"}.get(level, level or "未知")


def _fmt_time(value: datetime | None) -> str:
    return value.strftime("%m-%d %H:%M") if value else "-"


def _metric(title: str, value: object, unit: str = "", trend: str = "", tone: str = "blue") -> dict:
    return {"title": title, "value": str(value), "unit": unit, "trend": trend, "tone": tone}


def _page_action(label: str, href: str) -> dict:
    return {"label": label, "href": href}


def _right_panel(tasks: list[CrawlTask], risks: list[RiskAnalysis], reports: list[Report], agents: list[dict]) -> dict:
    offline_agents = [agent for agent in agents if agent["status"] != "在线"]
    return {
        "todo": [
            {"title": "待复核任务", "count": sum(1 for task in tasks if task.status in {"pending", "running"})},
            {"title": "高风险内容", "count": sum(1 for risk in risks if risk.risk_level in {"L3", "L4"})},
            {"title": "离线智能体", "count": len(offline_agents)},
        ],
        "activities": [
            {"agent": agent["name"], "text": agent["reason"], "status": agent["status"], "time": "-"}
            for agent in agents[:5]
        ],
        "alerts": [
            {"title": risk.content.title if risk.content else risk.id, "level": _risk_level_name(risk.risk_level), "text": risk.model_explanation[:120] if risk.model_explanation else "风险分析完成", "time": _fmt_time(risk.created_at)}
            for risk in risks[:5]
            if risk.risk_level in {"L3", "L4"}
        ],
        "reports": [
            {"title": report.title, "time": _fmt_time(report.created_at), "type": "报告", "href": f"/reports/{report.id}"}
            for report in reports[:5]
        ],
    }


def build_live_ui_page(slug: str, db: Session) -> dict:
    tasks = db.scalars(select(CrawlTask).order_by(desc(CrawlTask.created_at))).all()
    contents = db.scalars(select(ContentItem).order_by(desc(ContentItem.crawl_time))).all()
    risks = db.scalars(select(RiskAnalysis).options(selectinload(RiskAnalysis.content)).order_by(desc(RiskAnalysis.created_at))).all()
    reports = db.scalars(select(Report).order_by(desc(Report.created_at))).all()
    agents = _agent_statuses(validate_remote=False)
    online_count = sum(1 for agent in agents if agent["status"] == "在线")
    high_risks = [risk for risk in risks if risk.risk_level in {"L3", "L4"}]
    now = datetime.utcnow().isoformat(timespec="seconds") + "Z"

    def daily_counts(rows, field: str) -> list[int]:
        today = datetime.utcnow().date()
        dates = [today - timedelta(days=offset) for offset in range(6, -1, -1)]
        values: list[int] = []
        for day in dates:
            values.append(sum(1 for row in rows if getattr(row, field, None) and getattr(row, field).date() == day))
        return values

    # This legacy builder is retained for backwards-compatible imports, even
    # though the V2 builder below is the active route.  It must not reference
    # the V2-only ``jobs`` variable: CrawlTask records may not expose
    # ``workflow_type`` or ``completed_at``, so access those fields safely.
    completed_jobs = [task for task in tasks if getattr(task, "status", None) == "completed" and getattr(task, "completed_at", None)]
    average_minutes_by_type: dict[str, float] = {}
    for job_type in {getattr(task, "workflow_type", None) or getattr(task, "source_type", None) or "其他" for task in completed_jobs}:
        durations = [
            (task.completed_at - task.created_at).total_seconds() / 60
            for task in completed_jobs
            if (getattr(task, "workflow_type", None) or getattr(task, "source_type", None) or "其他") == job_type and getattr(task, "completed_at", None) and getattr(task, "created_at", None)
        ]
        if durations:
            average_minutes_by_type[job_type] = round(sum(durations) / len(durations), 1)
    right = _right_panel(tasks, risks, reports, agents)

    base = {
        "slug": slug,
        "updated_at": now,
        "right": right,
        "agents": [{"name": agent["name"], "status": agent["status"], "tasks": 0, "success": agent["success"]} for agent in agents],
    }

    if slug == "dashboard":
        return {
            **base,
            "title": "全域情报态势总览",
            "subtitle": "基于当前数据库、智能体状态和基础设施连通性实时生成。",
            "metrics": [
                _metric("监测内容", len(contents), "条"),
                _metric("风险内容", len(risks), "条", tone="orange"),
                _metric("高风险内容", len(high_risks), "条", tone="red"),
                _metric("任务总数", len(tasks), "个"),
                _metric("已生成报告", len(reports), "份", tone="green"),
                _metric("在线智能体", f"{online_count}/{len(agents)}", "个", tone="green" if online_count == len(agents) else "orange"),
            ],
            "hero": {"title": "运行新的分析任务", "description": "输入新闻、链接或主题后，系统会采集内容、启动多 Agent 协作并把报告写入报告中心。", "primary_action": "新建任务", "primary_action_url": "/workflows", "secondary_action": "查看报告", "secondary_action_url": "/reports", "tone": "blue"},
            "charts": [
                {"title": "风险等级分布", "kind": "donut", "series": [{"label": _risk_level_name(level), "value": sum(1 for risk in risks if risk.risk_level == level)} for level in ["L1", "L2", "L3", "L4"]]},
                {"title": "任务状态", "kind": "bars", "series": [{"label": status, "value": sum(1 for task in tasks if task.status == status)} for status in ["pending", "running", "completed", "failed"]]},
            ],
            "table": {"title": "近期高风险内容", "columns": ["内容摘要", "风险等级", "风险分", "来源", "时间"], "rows": [{"title": risk.content.title if risk.content else risk.id, "risk_level": _risk_level_name(risk.risk_level), "score": risk.risk_score, "source": risk.content.platform if risk.content else "-", "time": _fmt_time(risk.created_at), "href": f"/risks/{risk.id}"} for risk in high_risks[:8]]},
        }

    if slug == "sentiment":
        return {
            **base,
            "title": "舆情分析总览",
            "subtitle": "展示当前已采集内容、风险识别结果和舆情报告。",
            "metrics": [_metric("监测内容总量", len(contents), "条"), _metric("已分析风险", len(risks), "条"), _metric("负面/高风险", len(high_risks), "条", tone="red"), _metric("已生成报告", len(reports), "份", tone="green")],
            "hero": {"title": "舆情分析引擎", "description": "Query、Media、Insight、Forum 和 Report Agent 基于真实采集内容运行。", "primary_action": "开始舆情分析", "primary_action_url": "/workflows", "secondary_action": "查看内容", "secondary_action_url": "/contents", "tone": "blue"},
            "charts": [{"title": "风险等级分布", "kind": "donut", "series": [{"label": _risk_level_name(level), "value": sum(1 for risk in risks if risk.risk_level == level)} for level in ["L1", "L2", "L3", "L4"]]}],
            "table": {"title": "内容列表", "columns": ["内容摘要", "来源", "当前状态", "时间"], "rows": [{"title": item.title, "source": item.platform, "status": item.risk_status, "time": _fmt_time(item.crawl_time), "href": f"/contents/{item.id}"} for item in contents[:10]]},
        }

    if slug == "verification":
        return {
            **base,
            "title": "真假研判总览",
            "subtitle": "展示当前风险内容、证据链和真假研判智能体状态。",
            "metrics": [_metric("已研判内容", len(risks), "条"), _metric("高风险内容", len(high_risks), "条", tone="red"), _metric("待复核任务", sum(1 for task in tasks if task.status in {"pending", "running"}), "个", tone="orange"), _metric("真假研判 Agent 在线", sum(1 for agent in agents if agent["group"] == "真假研判智能体" and agent["status"] == "在线"), "个", tone="green")],
            "hero": {"title": "真假研判链路", "description": "7 个研判 Agent 并行评分，证据管理和主持人 Agent 汇总讨论后生成报告。", "primary_action": "新建研判任务", "primary_action_url": "/workflows", "secondary_action": "查看风险", "secondary_action_url": "/risks", "tone": "blue"},
            "charts": [{"title": "研判风险等级", "kind": "donut", "series": [{"label": _risk_level_name(level), "value": sum(1 for risk in risks if risk.risk_level == level)} for level in ["L1", "L2", "L3", "L4"]]}],
            "table": {"title": "研判结果列表", "columns": ["内容摘要", "风险等级", "风险分", "时间"], "rows": [{"title": risk.content.title if risk.content else risk.id, "risk_level": _risk_level_name(risk.risk_level), "score": risk.risk_score, "time": _fmt_time(risk.created_at), "href": f"/risks/{risk.id}"} for risk in risks[:10]]},
        }

    if slug == "tasks":
        return {
            **base,
            "title": "任务中心",
            "subtitle": "管理采集、舆情分析和真假研判任务。",
            "metrics": [_metric("任务总数", len(tasks), "个"), _metric("进行中", sum(1 for task in tasks if task.status == "running"), "个", tone="green"), _metric("已完成", sum(1 for task in tasks if task.status == "completed"), "个"), _metric("报告已生成", len(reports), "份", tone="green")],
            "hero": {"title": "任务调度", "description": "新建任务会写入数据库，并触发采集和 Agent 协作流程。", "primary_action": "新建任务", "primary_action_url": "/workflows", "secondary_action": "采集任务", "secondary_action_url": "/crawl/tasks", "tone": "white"},
            "charts": [{"title": "任务状态", "kind": "bars", "series": [{"label": status, "value": sum(1 for task in tasks if task.status == status)} for status in ["pending", "running", "completed", "failed"]]}],
            "table": {"title": "任务列表", "columns": ["任务名称", "任务类型", "输入来源", "当前状态", "时间"], "rows": [{"title": task.keyword or task.url or task.id, "type": task.source_type, "source": task.platform, "status": task.status, "time": _fmt_time(task.created_at), "href": "/crawl/tasks"} for task in tasks[:10]]},
        }

    if slug == "reports":
        return {
            **base,
            "title": "报告中心",
            "subtitle": "集中管理所有由系统真实生成的分析报告。",
            "metrics": [_metric("报告总数", len(reports), "份"), _metric("关联内容", len({report.content_id for report in reports}), "条"), _metric("MinIO 文件", sum(1 for report in reports if report.storage_key), "份", tone="green"), _metric("高风险报告", len([r for r in reports if r.risk_id]), "份", tone="orange")],
            "hero": {"title": "报告检索与管理", "description": "报告来自内容风险分析或多 Agent 协作流程，生成后写入 PostgreSQL，并同步存储到 MinIO。", "primary_action": "新建报告", "primary_action_url": "/workflows", "secondary_action": "查看内容", "secondary_action_url": "/contents", "tone": "white"},
            "charts": [{"title": "报告存储状态", "kind": "donut", "series": [{"label": "已写入 MinIO", "value": sum(1 for report in reports if report.storage_key)}, {"label": "仅数据库", "value": sum(1 for report in reports if not report.storage_key)}]}],
            "table": {"title": "报告列表", "columns": ["报告标题", "关联任务", "生成时间", "报告状态"], "rows": [{"title": report.title, "task": report.content_id, "time": _fmt_time(report.created_at), "report": "已生成", "href": f"/reports/{report.id}"} for report in reports[:10]]},
        }

    if slug == "data-sources":
        search_status = _active_search_provider_status()
        source_rows = [
            {"name": "PostgreSQL", "type": "database", "platform": "core", "status": "启用中", "volume": len(contents), "availability": "在线"},
            {"name": "Redis", "type": "cache", "platform": "infra", "status": health(db)["redis"]["status"], "volume": "-", "availability": health(db)["redis"]["status"]},
            {"name": "MinIO", "type": "object-storage", "platform": "infra", "status": health(db)["minio"]["status"], "volume": sum(1 for report in reports if report.storage_key), "availability": health(db)["minio"]["status"]},
            {"name": "Qdrant", "type": "vector-db", "platform": "infra", "status": health(db)["qdrant"]["status"], "volume": "-", "availability": health(db)["qdrant"]["status"]},
            {"name": f"Search API: {search_status['provider']}", "type": "search", "platform": search_status["provider"], "status": "启用中" if search_status["configured"] else "离线", "volume": "-", "availability": "已配置" if search_status["configured"] else "缺少 API Key"},
        ]
        return {
            **base,
            "title": "数据源管理",
            "subtitle": "展示当前真实基础设施、搜索源和采集数据状态。",
            "metrics": [_metric("数据源总数", len(source_rows), "个"), _metric("内容数据", len(contents), "条"), _metric("采集任务", len(tasks), "个"), _metric("搜索源", search_status["provider"], "", "已配置" if search_status["configured"] else "缺 Key", "green" if search_status["configured"] else "red")],
            "hero": {"title": "数据源接入状态", "description": "数据库、缓存、对象存储、向量库和搜索 API 都从真实配置读取状态。", "primary_action": "系统设置", "primary_action_url": "/settings", "secondary_action": "新建采集", "secondary_action_url": "/crawl/tasks", "tone": "white"},
            "charts": [{"title": "基础设施状态", "kind": "bars", "series": [{"label": row["name"], "value": 100 if row["status"] in {"ok", "启用中"} else 0} for row in source_rows]}],
            "table": {"title": "数据源列表", "columns": ["数据源名称", "类型", "平台", "状态", "数据量（今日）", "可用率"], "rows": source_rows},
        }

    if slug == "agents":
        return {
            **base,
            "title": "智能体中心",
            "subtitle": "展示智能体配置、在线状态和可工作原因。",
            "metrics": [_metric("智能体总数", len(agents), "个"), _metric("在线", online_count, "个", tone="green"), _metric("离线", len(agents) - online_count, "个", tone="red" if online_count < len(agents) else "green"), _metric("真假研判 Agent", sum(1 for agent in agents if agent["group"] == "真假研判智能体"), "个")],
            "hero": {"title": "双链路智能体编排", "description": "智能体在线状态由真实配置和模型服务连通性决定；缺少 API Key 或模型服务不可达时显示离线。", "primary_action": "系统设置", "primary_action_url": "/settings", "secondary_action": "运行案例", "secondary_action_url": "/workflows", "tone": "white"},
            "charts": [{"title": "智能体分组", "kind": "donut", "series": [{"label": group, "value": sum(1 for agent in agents if agent["group"] == group)} for group in ["舆情分析智能体", "真假研判智能体", "通用支持智能体"]]}],
            "table": {"title": "智能体能力矩阵", "columns": ["智能体", "任务域", "输入类型", "核心能力", "工具接入", "当前状态", "成功率"], "rows": [{"name": agent["name"], "domain": agent["domain"], "input": agent["input"], "capability": agent["capability"], "tools": agent["tools"], "status": f"{agent['status']} - {agent['reason']}", "success": agent["success"]} for agent in agents]},
        }

    return {
        **base,
        "title": "系统设置",
        "subtitle": "模型、API、搜索、爬虫、知识库和智能体运行参数配置。",
        "metrics": [_metric("配置分组", len(SETTING_GROUPS), "组"), _metric("在线智能体", online_count, "个", tone="green"), _metric("离线智能体", len(agents) - online_count, "个", tone="red" if online_count < len(agents) else "green")],
        "hero": {"title": "运行时配置中心", "description": "该页面使用专用设置面板读写 .env。", "primary_action": "打开设置", "primary_action_url": "/settings", "tone": "white"},
    }


def _clean_agent_specs() -> list[dict]:
    return workbench_catalog()


def _agent_statuses(validate_remote: bool = True) -> list[dict]:
    search_status = _active_search_provider_status()
    provider_checked: dict[tuple[str, str, str], tuple[bool, str]] = {}
    items: list[dict] = []
    for spec in _clean_agent_specs():
        status = "在线"
        reason = "本地能力可用"
        configured = True
        if not spec.get("local"):
            prefix = str(spec["env_prefix"])
            fallback = str(spec.get("fallback_prefix") or "")
            api_env, api_key = _first_setting(f"{prefix}_API_KEY", *([f"{fallback}_API_KEY"] if fallback else []))
            base_env, base_url = _first_setting(f"{prefix}_BASE_URL", *([f"{fallback}_BASE_URL"] if fallback else []), "OPENAI_BASE_URL")
            model_env, model = _first_setting(f"{prefix}_MODEL_NAME", *([f"{fallback}_MODEL_NAME"] if fallback else []))
            configured = bool(api_key and model)
            if not configured:
                status = "离线"
                missing = []
                if not api_key:
                    missing.append(api_env)
                if not model:
                    missing.append(model_env)
                reason = "缺少配置：" + "、".join(missing)
            elif validate_remote:
                provider_key = (base_url or "https://api.openai.com/v1", api_key, model)
                if provider_key not in provider_checked:
                    provider_checked[provider_key] = _validate_openai_provider(provider_key[0], provider_key[1], provider_key[2])
                ok, validate_reason = provider_checked[provider_key]
                if ok:
                    reason = "模型服务可达"
                else:
                    status = "离线"
                    reason = f"模型服务不可用：{validate_reason}"

        if status == "在线" and spec.get("requires_search") and not search_status["configured"]:
            status = "离线"
            configured = False
            reason = f"缺少当前搜索源 {search_status['provider']} 的 API Key"

        items.append(
            {
                **spec,
                "status": status,
                "configured": configured,
                "reason": reason,
                "tasks": 0,
                "success": "-" if status == "离线" else "在线",
            }
        )
    return items


def _risk_level_name(level: str) -> str:
    return {"L1": "低风险", "L2": "较低风险", "L3": "中风险", "L4": "高风险"}.get(level, level or "未知")


def _workflow_type_name(wtype: str) -> str:
    return {"sentiment": "舆情分析", "verification": "真假研判", "crawl": "数据采集", "report": "报告生成"}.get(wtype, wtype or "其他")


def _v2_datetime(value: object, fallback: datetime | None = None) -> datetime:
    if isinstance(value, datetime):
        return value.replace(tzinfo=None)
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).replace(tzinfo=None)
    except (TypeError, ValueError):
        return fallback or datetime.utcnow()


def _v2_tool_error(call: dict) -> str | None:
    """Detect structured MCP failures even when a server omitted isError."""
    if call.get("is_error"):
        return str(call.get("error") or "工具返回错误")
    values: list[object] = []
    if call.get("structured_content") is not None:
        values.append(call.get("structured_content"))
    values.extend(call.get("content") or [])
    for value in values:
        parsed: object = value
        if isinstance(value, str):
            try:
                parsed = json.loads(value)
            except (TypeError, ValueError):
                if value.lower().startswith("error executing tool"):
                    return value
                continue
        if isinstance(parsed, dict):
            status = str(parsed.get("status") or "").lower()
            message = str(parsed.get("error") or "").strip()
            if status in {"config_required", "failed", "error", "unavailable", "dependency_missing"} or message:
                return message or f"MCP 工具返回 status={status}"
    return None


def _v2_run_error(record: dict) -> str | None:
    result = record.get("result") or {}
    if str(record.get("status") or "") == "failed":
        return str(result.get("error") or "V2 Harness 运行失败")
    for call in result.get("tool_history") or []:
        error = _v2_tool_error(call)
        if error:
            return error
    return None


def _load_v2_runs() -> list[dict]:
    records: list[dict] = []
    for path in V2_CHECKPOINT_DIR.glob("*.json"):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(record, dict) and record.get("run_id"):
                records.append(record)
        except (OSError, ValueError, TypeError):
            continue
    return sorted(records, key=lambda item: _v2_datetime(item.get("created_at")), reverse=True)


def _v2_report_id(record: dict) -> str | None:
    for call in (record.get("result") or {}).get("tool_history") or []:
        if call.get("tool") != "save_report":
            continue
        values = [call.get("structured_content"), *(call.get("content") or [])]
        for value in values:
            if isinstance(value, str):
                try:
                    value = json.loads(value)
                except (TypeError, ValueError):
                    continue
            if isinstance(value, dict) and value.get("report_id"):
                return str(value["report_id"])
    return None


def _v2_job_views() -> list[SimpleNamespace]:
    views: list[SimpleNamespace] = []
    for record in _load_v2_runs():
        payload = record.get("payload") or record.get("payload_safe") or {}
        route = record.get("route") or {}
        status = str(record.get("status") or "queued")
        error = _v2_run_error(record)
        if error and status == "completed":
            status = "failed"
        created_at = _v2_datetime(record.get("created_at"))
        completed_at = created_at if status in {"completed", "failed"} else None
        metrics = record.get("metrics") or {}
        result = record.get("result") or {}
        report = result.get("report") or {}
        source_count = len(report.get("source_urls") or []) if isinstance(report, dict) else 0
        # Terminal runs should read as terminal in the task center even when
        # their checkpoint predates the explicit completion-node update.
        current_node = (
            "complete" if status == "completed" else
            "failed" if status == "failed" else
            record.get("current_node") or route.get("task_type") or "harness"
        )
        progress = 100 if status in {"completed", "failed"} else 50 if status == "running" else 0
        views.append(SimpleNamespace(
            id=record.get("run_id"),
            workflow_type=payload.get("workflow_type") or route.get("task_type") or "v2",
            input_type="url" if str(payload.get("query") or "").startswith(("http://", "https://")) else "keyword",
            input_value=str(payload.get("query") or record.get("run_id")),
            status=status,
            current_step=current_node,
            progress=progress,
            task_id=None,
            content_id=None,
            risk_id=None,
            agent_run_id=record.get("trace_id"),
            report_id=_v2_report_id(record) if status == "completed" else None,
            error_message=error,
            created_at=created_at,
            updated_at=created_at,
            completed_at=completed_at,
            payload=payload,
            result=result,
            metrics=metrics,
            mcp_calls=metrics.get("mcp_calls", 0),
            source_count=source_count,
            event_count=len(record.get("events") or []),
        ))
    return views


def _job_view_payload(row: object) -> dict:
    return {
        "id": getattr(row, "id", None),
        "workflow_type": getattr(row, "workflow_type", None),
        "input_type": getattr(row, "input_type", None),
        "input_value": getattr(row, "input_value", None),
        "status": getattr(row, "status", None),
        "current_step": getattr(row, "current_step", None),
        "progress": getattr(row, "progress", 0),
        "task_id": getattr(row, "task_id", None),
        "content_id": getattr(row, "content_id", None),
        "risk_id": getattr(row, "risk_id", None),
        "agent_run_id": getattr(row, "agent_run_id", None),
        "report_id": getattr(row, "report_id", None),
        "error_message": getattr(row, "error_message", None),
        "created_at": getattr(row, "created_at", None),
        "updated_at": getattr(row, "updated_at", None),
        "completed_at": getattr(row, "completed_at", None),
        "metrics": getattr(row, "metrics", {}),
        "mcp_calls": getattr(row, "mcp_calls", 0),
        "source_count": getattr(row, "source_count", 0),
        "event_count": getattr(row, "event_count", 0),
    }


def _v2_report_views() -> list[SimpleNamespace]:
    run_map = {record.get("run_id"): record for record in _load_v2_runs()}
    views: list[SimpleNamespace] = []
    for path in V2_REPORT_DIR.glob("*.json"):
        try:
            envelope = json.loads(path.read_text(encoding="utf-8"))
            run_id = envelope.get("run_id")
            record = run_map.get(run_id)
            # Report MCP V2 always emits all three artifacts.  Ignore old
            # JSON-only fixtures and reports belonging to failed runs.
            if not record or record.get("status") != "completed" or _v2_run_error(record):
                continue
            if not path.with_suffix(".html").exists() or not path.with_suffix(".pdf").exists():
                continue
            body = envelope.get("report") or {}
            created_at = _v2_datetime(
                record.get("created_at"),
                datetime.fromtimestamp(path.stat().st_mtime),
            )
            query = str((record.get("payload") or {}).get("query") or run_id)
            views.append(SimpleNamespace(
                id=path.stem,
                content_id=run_id,
                risk_id=None,
                title=body.get("title") or f"MindVision V2 研判报告：{query}",
                created_at=created_at,
                storage_key=f"mcp-reports/{path.stem}",
                markdown=body.get("markdown") or body.get("content") or "",
                html=body.get("html") or "",
                v2_mcp=True,
            ))
        except (OSError, ValueError, TypeError):
            continue
    return sorted(views, key=lambda item: item.created_at, reverse=True)


def _right_panel(tasks: list[CrawlTask], risks: list[RiskAnalysis], reports: list[Report], agents: list[dict]) -> dict:
    offline_agents = [agent for agent in agents if agent["status"] != "在线"]
    return {
        "todo": [
            {"title": "待复核任务", "count": sum(1 for task in tasks if task.status in {"queued", "pending", "running"})},
            {"title": "高风险内容", "count": sum(1 for risk in risks if risk.risk_level in {"L3", "L4"})},
            {"title": "离线智能体", "count": len(offline_agents)},
        ],
        "activities": [
            {"agent": agent["name"], "text": agent["reason"], "status": agent["status"], "time": "-"}
            for agent in agents[:5]
        ],
        "alerts": [
            {
                "title": risk.content.title if risk.content else risk.id,
                "level": _risk_level_name(risk.risk_level),
                "text": risk.model_explanation[:120] if risk.model_explanation else "风险分析完成",
                "time": _fmt_time(risk.created_at),
            }
            for risk in risks[:5]
            if risk.risk_level in {"L3", "L4"}
        ],
        "reports": [
            {"id": report.id, "title": report.title, "time": _fmt_time(report.created_at), "type": "报告", "href": f"/reports/{report.id}"}
            for report in reports[:5]
        ],
    }


def build_live_ui_page(slug: str, db: Session) -> dict:
    tasks = db.scalars(select(CrawlTask).order_by(desc(CrawlTask.created_at))).all()
    jobs = db.scalars(select(WorkflowJob).order_by(desc(WorkflowJob.created_at))).all()
    jobs = sorted([*jobs, *_v2_job_views()], key=lambda item: item.created_at, reverse=True)
    agent_runs = db.scalars(select(AgentRun).order_by(desc(AgentRun.created_at))).all()
    contents = db.scalars(select(ContentItem).order_by(desc(ContentItem.crawl_time))).all()
    risks = db.scalars(select(RiskAnalysis).options(selectinload(RiskAnalysis.content)).order_by(desc(RiskAnalysis.created_at))).all()
    reports = db.scalars(select(Report).order_by(desc(Report.created_at))).all()
    reports = sorted([*reports, *_v2_report_views()], key=lambda item: item.created_at, reverse=True)
    agents = _agent_statuses(validate_remote=False)
    online_count = sum(1 for agent in agents if agent["status"] == "在线")
    high_risks = [risk for risk in risks if risk.risk_level in {"L3", "L4"}]
    now = datetime.utcnow().isoformat(timespec="seconds") + "Z"

    def daily_counts(rows, field: str) -> list[int]:
        today = datetime.utcnow().date()
        dates = [today - timedelta(days=offset) for offset in range(6, -1, -1)]
        values: list[int] = []
        for day in dates:
            values.append(sum(1 for row in rows if getattr(row, field, None) and getattr(row, field).date() == day))
        return values

    completed_jobs = [job for job in jobs if job.status == "completed" and job.completed_at]
    average_minutes_by_type: dict[str, float] = {}
    for job_type in {job.workflow_type or "其他" for job in completed_jobs}:
        durations = [
            (job.completed_at - job.created_at).total_seconds() / 60
            for job in completed_jobs
            if (job.workflow_type or "其他") == job_type and job.completed_at and job.created_at
        ]
        if durations:
            average_minutes_by_type[job_type] = round(sum(durations) / len(durations), 1)
    right = _right_panel(tasks, risks, reports, agents)
    base = {
        "slug": slug,
        "updated_at": now,
        "right": right,
        "agents": [{"name": agent["name"], "status": agent["status"], "tasks": 0, "success": agent["success"], "reason": agent["reason"]} for agent in agents],
    }

    if slug == "dashboard":
        return {
            **base,
            "title": "全域情报态势总览",
            "subtitle": "基于数据库、任务队列、智能体状态和基础设施连通性实时生成。",
            "metrics": [
                _metric("监测内容", len(contents), "条"),
                _metric("风险内容", len(risks), "条", tone="orange"),
                _metric("高风险内容", len(high_risks), "条", tone="red"),
                _metric("工作流任务", len(jobs), "个"),
                _metric("已生成报告", len(reports), "份", tone="green"),
                _metric("在线智能体", f"{online_count}/{len(agents)}", "个", tone="green" if online_count == len(agents) else "orange"),
            ],
            "hero": {"title": "运行新的分析任务", "description": "输入新闻、链接或主题后，系统会异步采集内容、启动多智能体协作，并把报告写入报告中心。", "primary_action": "新建任务", "primary_action_url": "/", "secondary_action": "查看报告", "secondary_action_url": "/reports", "tone": "blue"},
            "charts": [
                {"title": "风险等级分布", "kind": "donut", "series": [{"label": _risk_level_name(level), "value": sum(1 for risk in risks if risk.risk_level == level)} for level in ["L1", "L2", "L3", "L4"]]},
                {"title": "工作流状态", "kind": "bars", "series": [{"label": status, "value": sum(1 for job in jobs if job.status == status)} for status in ["queued", "running", "completed", "failed"]]},
                {"title": "运行产出概览", "kind": "horizontal_bars", "series": [
                    {"label": "已生成报告", "value": len(reports)},
                    {"label": "高风险内容", "value": len(high_risks)},
                    {"label": "已完成任务", "value": sum(1 for job in jobs if job.status == "completed")},
                ]},
            ],
            "table": {"title": "近期高风险内容", "columns": ["内容摘要", "风险等级", "风险分", "来源", "时间"], "rows": [{"title": risk.content.title if risk.content else risk.id, "risk_level": _risk_level_name(risk.risk_level), "score": risk.risk_score, "source": risk.content.platform if risk.content else "-", "time": _fmt_time(risk.created_at), "href": f"/risks/{risk.id}"} for risk in high_risks[:8]]},
        }

    if slug == "sentiment":
        platform_counts = {}
        for item in contents:
            p = item.platform or "其他"
            platform_counts[p] = platform_counts.get(p, 0) + 1
        topic_counts = {"民生": 0, "科技": 0, "财经": 0, "娱乐": 0, "体育": 0, "其他": 0}
        for risk in risks:
            for t in (risk.risk_types or []):
                matched = False
                for topic in topic_counts:
                    if topic in str(t):
                        topic_counts[topic] += 1
                        matched = True
                        break
                if not matched:
                    topic_counts["其他"] += 1

        return {
            **base,
            "title": "舆情分析总览",
            "subtitle": "展示已采集内容、风险识别结果、舆情报告和智能体运行状态。",
            "sidebar_mode": "risk_alerts",
            "bottom_mode": "topic_distribution",
            "metrics": [_metric("监测内容", len(contents), "条"), _metric("风险分析", len(risks), "条"), _metric("高风险", len(high_risks), "条", tone="red"), _metric("舆情报告", len(reports), "份", tone="green")],
            "hero": {"title": "舆情分析引擎", "description": "检索、媒体、态势、主持人与报告智能体基于真实采集内容运行。", "primary_action": "开始舆情分析", "primary_action_url": "/", "secondary_action": "查看内容", "secondary_action_url": "/contents", "tone": "blue"},
            "charts": [
                {"title": "风险等级分布", "kind": "donut", "series": [{"label": _risk_level_name(level), "value": sum(1 for risk in risks if risk.risk_level == level)} for level in ["L1", "L2", "L3", "L4"]]},
                {"title": "传播渠道分布", "kind": "bars", "series": [{"label": platform, "value": count} for platform, count in sorted(platform_counts.items(), key=lambda x: -x[1])[:8]]},
            ],
            "judgment_rules": "风险等级由传播速度、情绪强度、内容敏感度和平台影响力综合计算。高风险内容自动进入预警队列，中风险进入人工复核。",
            "table": {"title": "内容列表", "columns": ["内容摘要", "来源", "当前状态", "时间"], "rows": [{"title": item.title, "source": item.platform, "status": item.risk_status, "time": _fmt_time(item.crawl_time), "href": f"/contents/{item.id}"} for item in contents[:10]]},
            "bottom_panel": {
                "mode": "topic_distribution",
                "title": "热点话题领域分布",
                "left": {"title": "话题领域分布", "chart": {"title": "话题领域", "kind": "pie", "series": [{"label": k, "value": v} for k, v in topic_counts.items() if v > 0]}},
                "right": {"title": "话题排行", "items": [{"label": k, "value": v} for k, v in sorted(topic_counts.items(), key=lambda x: -x[1])[:6]]},
            },
        }

    if slug == "verification":
        verification_agents = [agent for agent in agents if agent["group"] == "真假研判智能体"]
        pending_tasks = [job for job in jobs if job.status in {"queued", "running"}]
        aigc_counts = {"AI生成": 0, "人工创作": 0, "疑似生成": 0}
        for risk in risks:
            explanation = (risk.model_explanation or "").lower()
            if "aigc" in explanation or "ai生成" in explanation:
                aigc_counts["AI生成"] += 1
            elif "人工" in explanation or "原创" in explanation:
                aigc_counts["人工创作"] += 1
            else:
                aigc_counts["疑似生成"] += 1
        dimension_scores: dict[str, float] = {}
        dimension_score_rows = [
            score for run in agent_runs
            for score in ((run.result_payload or {}).get("verification_scores") or [])
            if isinstance(score, dict)
        ]
        for score in dimension_score_rows:
            for name, value in (score.get("dimension_scores") or {}).items():
                try:
                    dimension_scores.setdefault(name, []).append(float(value))
                except (TypeError, ValueError):
                    continue
        dimension_scores = {name: round(sum(values) / len(values), 1) for name, values in dimension_scores.items() if values}
        return {
            **base,
            "title": "真假研判总览",
            "subtitle": "展示事实核查、来源可信度、篡改痕迹、AIGC 检测和证据链研判结果。",
            "sidebar_mode": "priority_queue",
            "bottom_mode": "dimension_scores",
            "metrics": [_metric("已研判内容", len(risks), "条"), _metric("高风险内容", len(high_risks), "条", tone="red"), _metric("待处理任务", len(pending_tasks), "个", tone="orange"), _metric("研判 Agent 在线", sum(1 for agent in verification_agents if agent["status"] == "在线"), "个", tone="green")],
            "hero": {"title": "真假研判链路", "description": "多个研判智能体并行评分，证据管理和主持人智能体汇总讨论后生成报告。", "primary_action": "新建研判任务", "primary_action_url": "/", "secondary_action": "查看风险", "secondary_action_url": "/risks", "tone": "blue"},
            "charts": [
                {"title": "研判风险等级", "kind": "donut", "series": [{"label": _risk_level_name(level), "value": sum(1 for risk in risks if risk.risk_level == level)} for level in ["L1", "L2", "L3", "L4"]]},
                {"title": "AIGC检测结果占比", "kind": "pie", "series": [{"label": k, "value": v} for k, v in aigc_counts.items()]},
            ],
            "judgment_rules": "研判口径基于事实一致性、来源可信度、内容逻辑性、篡改嫌疑度和AIGC嫌疑度五个维度综合评分。",
            "table": {"title": "研判结果列表", "columns": ["内容摘要", "风险等级", "风险分", "时间"], "rows": [{"title": risk.content.title if risk.content else risk.id, "risk_level": _risk_level_name(risk.risk_level), "score": risk.risk_score, "time": _fmt_time(risk.created_at), "href": f"/risks/{risk.id}"} for risk in risks[:10]]},
            "right": {
                **right,
                "priority_queue": [
                    {
                        "title": (job.input_value[:30] if job.input_value else job.id),
                        "priority": "紧急" if job.status == "running" else "高" if job.workflow_type == "verification" else "中",
                        "summary": f"{job.workflow_type} 任务 - {job.current_step}",
                        "wait_time": f"{max(1, int((datetime.utcnow() - job.created_at).total_seconds() / 60))}分钟",
                        "href": "/tasks",
                    }
                    for job in pending_tasks[:8]
                ],
            },
            "bottom_panel": {
                "mode": "dimension_scores",
                "title": "核验维度得分分布",
                "left": {"title": "平均维度得分", "chart": {"title": "维度得分", "kind": "horizontal_bars", "series": [{"label": k, "value": v} for k, v in dimension_scores.items()]}},
                "right": {"title": "维度说明", "items": [{"label": k, "value": f"{v}分"} for k, v in dimension_scores.items()]},
            },
        }

    if slug == "tasks":
        type_counts = {}
        for job in jobs:
            t = job.workflow_type or "其他"
            type_counts[t] = type_counts.get(t, 0) + 1

        failed_jobs = [job for job in jobs if job.status == "failed"]
        fail_reasons = {"智能体配置缺失": 0, "数据源异常": 0, "接口超时": 0, "参数错误": 0}
        for job in failed_jobs:
            err = (job.error_message or "").lower()
            if "配置" in err or "key" in err:
                fail_reasons["智能体配置缺失"] += 1
            elif "数据" in err or "源" in err:
                fail_reasons["数据源异常"] += 1
            elif "超时" in err or "timeout" in err:
                fail_reasons["接口超时"] += 1
            else:
                fail_reasons["参数错误"] += 1

        running_jobs = [job for job in jobs if job.status == "running"]
        failed_alert_items = [
            {
                "title": (job.input_value[:30] if job.input_value else job.id),
                "level": "高风险" if job.workflow_type == "verification" else "中风险",
                "type": "执行失败",
                "text": job.error_message[:100] if job.error_message else "任务执行异常",
                "time": _fmt_time(job.created_at),
                "href": f"/tasks/{job.id}",
            }
            for job in failed_jobs[:6]
        ]
        return {
            **base,
            "title": "任务中心",
            "subtitle": "管理由 V2 Harness/MCP 执行的检索、核验和报告任务。",
            "sidebar_mode": "task_alerts",
            "bottom_mode": "task_efficiency",
            "metrics": [_metric("工作流任务", len(jobs), "个"), _metric("进行中", sum(1 for job in jobs if job.status == "running"), "个", tone="green"), _metric("排队中", sum(1 for job in jobs if job.status == "queued"), "个", tone="orange"), _metric("已完成", sum(1 for job in jobs if job.status == "completed"), "个", tone="green")],
            "hero": {"title": "Harness 任务运行态势", "description": "新建任务进入 V2 Harness，由 Agent Loop 调度 MCP 工具并持久化检查点和审计轨迹。", "primary_action": "新建任务", "primary_action_url": "/", "secondary_action": "查看报告", "secondary_action_url": "/reports", "tone": "white"},
            "tabs": ["实时态势", "调度架构"],
            "tab_contents": [
                {
                    "label": "实时态势",
                    "charts": [
                        {"title": "任务类型分布", "kind": "donut", "series": [{"label": _workflow_type_name(k), "value": v} for k, v in type_counts.items()]},
                        {"title": "任务状态", "kind": "bars", "series": [{"label": status, "value": sum(1 for job in jobs if job.status == status)} for status in ["queued", "running", "completed", "failed"]]},
                    ],
                },
                {
                    "label": "调度架构",
                    "charts": [
                        {"title": "调度链路流程", "kind": "flow", "series": ["FastAPI V2 提交", "Harness Agent Loop", "MCP 工具调用", "检查点与审计"]},
                        {"title": "各类型平均耗时(分钟)", "kind": "horizontal_bars", "series": [{"label": _workflow_type_name(k), "value": v} for k, v in average_minutes_by_type.items()]},
                    ],
                    "description": "运行规则：Harness 先路由任务，再按预算调用 MCP；仅超时允许有限重试，配置错误和工具错误直接失败并保留原因。",
                },
            ],
            "charts": [
                {"title": "任务状态", "kind": "bars", "series": [{"label": status, "value": sum(1 for job in jobs if job.status == status)} for status in ["queued", "running", "completed", "failed"]]},
                {"title": "近7天任务量趋势", "kind": "line", "series": daily_counts(jobs, "created_at")},
                {"title": "任务结果占比", "kind": "donut", "series": [
                    {"label": "已完成", "value": sum(1 for job in jobs if job.status == "completed")},
                    {"label": "执行失败", "value": sum(1 for job in jobs if job.status == "failed")},
                ]},
            ],
            "table": {"title": "工作流任务列表", "columns": ["任务名称", "任务类型", "输入来源", "当前状态", "MCP调用", "来源数", "时间"], "rows": [{"title": job.input_value[:40] or job.id, "type": job.workflow_type, "source": job.input_type, "status": f"{job.status} / {job.current_step}", "mcp_calls": getattr(job, "mcp_calls", 0), "source_count": getattr(job, "source_count", 0), "time": _fmt_time(job.created_at), "href": f"/tasks/{job.id}"} for job in jobs[:10]]},
            "right": {
                **right,
                "alert_panel": {
                    "total": len(failed_jobs) + len(running_jobs),
                    "view_all_href": "/tasks",
                    "items": failed_alert_items,
                },
            },
            "bottom_panel": {
                "mode": "task_efficiency",
                "title": "任务效率与异常分析",
                "left": {"title": "近7天任务量趋势", "chart": {"title": "任务量", "kind": "line", "series": daily_counts(jobs, "created_at")}},
                "right": {"title": "失败原因分布", "chart": {"title": "失败原因", "kind": "horizontal_bars", "series": [{"label": k, "value": v} for k, v in fail_reasons.items()]}},
            },
        }

    if slug == "reports":
        report_type_counts = {"舆情分析": 0, "真假研判": 0, "风险专项": 0}
        for report in reports:
            title = (report.title or "").lower()
            if "研判" in title or "真假" in title:
                report_type_counts["真假研判"] += 1
            elif "风险" in title:
                report_type_counts["风险专项"] += 1
            else:
                report_type_counts["舆情分析"] += 1

        report_jobs = [job for job in jobs if job.status in {"queued", "running"} and "报告" in (job.current_step or "")]
        # V2 reports do not carry a legacy ``risk_id`` because the report is
        # produced directly from a Harness run.  Classify risk/verification
        # reports by their explicit title as a provider-independent fallback.
        risk_report_count = sum(
            1
            for report in reports
            if any(marker in str(getattr(report, "title", "")) for marker in ("风险", "研判", "真假"))
        )
        report_fail_reasons: dict[str, int] = {}
        for job in jobs:
            if job.status != "failed":
                continue
            message = (job.error_message or "未知失败").strip() or "未知失败"
            report_fail_reasons[message[:80]] = report_fail_reasons.get(message[:80], 0) + 1
        return {
            **base,
            "title": "报告中心",
            "subtitle": "集中管理由内容风险分析或多智能体协作生成的报告。",
            "sidebar_mode": "report_progress",
            "bottom_mode": "report_efficiency",
            "metrics": [_metric("报告总数", len(reports), "份"), _metric("关联内容", len({report.content_id for report in reports}), "条"), _metric("对象存储文件", sum(1 for report in reports if report.storage_key), "份", tone="green"), _metric("风险报告", risk_report_count, "份", tone="orange")],
            "hero": {"title": "证据报告中心", "description": "查看真实生成的 HTML、PDF、Markdown 和 JSON 产物，并沿运行 ID 回溯 Harness 事件、MCP 工具和来源证据。", "primary_action": "新建分析", "primary_action_url": "/", "secondary_action": "查看任务", "secondary_action_url": "/tasks", "tone": "white"},
            "charts": [
                {"title": "报告类型分布", "kind": "donut", "series": [{"label": k, "value": v} for k, v in report_type_counts.items()]},
                {"title": "报告存储状态", "kind": "donut", "series": [{"label": "已写入 MinIO", "value": sum(1 for report in reports if report.storage_key)}, {"label": "仅数据库", "value": sum(1 for report in reports if not report.storage_key)}]},
                {"title": "近7天生成趋势", "kind": "line", "series": daily_counts(reports, "created_at")},
                {"title": "风险报告占比", "kind": "donut", "series": [
                    {"label": "风险研判报告", "value": risk_report_count},
                    {"label": "普通分析报告", "value": max(0, len(reports) - risk_report_count)},
                ]},
            ],
            "table": {"title": "报告列表", "columns": ["报告标题", "关联任务", "生成时间", "报告状态"], "rows": [{"title": report.title, "task": report.content_id, "time": _fmt_time(report.created_at), "report": "已生成", "href": f"/reports/{report.id}"} for report in reports[:10]]},
            "right": {
                **right,
                "report_progress_panel": {
                    "in_progress": len(report_jobs),
                    "pending": sum(1 for job in report_jobs if job.status == "queued"),
                    "failed": sum(1 for job in jobs if job.status == "failed" and "报告" in (job.current_step or "")),
                    "items": [
                        {
                            "title": (job.input_value[:30] if job.input_value else job.id),
                            "type": _workflow_type_name(job.workflow_type),
                            "progress": f"{job.progress}%",
                            "estimated_time": "-",
                            "status": job.status,
                            "href": f"/tasks/{job.id}",
                        }
                        for job in report_jobs[:5]
                    ],
                },
            },
            "bottom_panel": {
                "mode": "report_efficiency",
                "title": "报告生成效率与异常分析",
                "left": {"title": "近7天生成趋势", "chart": {"title": "报告数量", "kind": "line", "series": daily_counts(reports, "created_at")}},
                "right": {"title": "失败工作流原因", "chart": {"title": "失败原因", "kind": "horizontal_bars", "series": [{"label": k, "value": v} for k, v in report_fail_reasons.items()]}},
            },
        }

    if slug == "data-sources":
        search_status = _active_search_provider_status()
        health_payload = health(db)
        source_rows = [
            {"name": "PostgreSQL", "type": "数据库", "platform": "核心存储", "status": "启用中", "volume": len(contents), "availability": "在线"},
            {"name": "Redis", "type": "缓存与队列", "platform": "基础设施", "status": health_payload["redis"]["status"], "volume": "-", "availability": health_payload["redis"]["status"]},
            {"name": "MinIO", "type": "对象存储", "platform": "基础设施", "status": health_payload["minio"]["status"], "volume": sum(1 for report in reports if report.storage_key), "availability": health_payload["minio"]["status"]},
            {"name": "Qdrant", "type": "向量库", "platform": "基础设施", "status": health_payload["qdrant"]["status"], "volume": "-", "availability": health_payload["qdrant"]["status"]},
            {"name": f"搜索 API：{search_status['provider']}", "type": "搜索服务", "platform": search_status["provider"], "status": "启用中" if search_status["configured"] else "离线", "volume": "-", "availability": "已配置" if search_status["configured"] else "缺少 API Key"},
        ]
        platform_counts = {}
        for content in contents:
            platform = (content.platform or "未标注").strip() or "未标注"
            platform_counts[platform] = platform_counts.get(platform, 0) + 1
        channel_rows = [
            {"name": platform, "type": "采集渠道", "platform": platform, "status": "已采集", "volume": count, "availability": f"{count} 条真实内容"}
            for platform, count in sorted(platform_counts.items(), key=lambda item: (-item[1], item[0]))
        ]
        search_rows = [
            {"name": f"Tavily ({search_status['provider']})", "type": "搜索 API", "platform": search_status["provider"], "status": "启用中" if search_status["configured"] else "离线", "volume": "-", "availability": "已配置" if search_status["configured"] else "缺少 API Key"},
        ]
        return {
            **base,
            "title": "数据源管理",
            "subtitle": "展示基础设施、搜索源和采集数据状态。",
            "sidebar_mode": "datasource_alerts",
            "bottom_mode": "data_quality",
            "global_action": {"label": "新建数据源", "href": "/settings"},
            "metrics": [_metric("数据源总数", len(source_rows) + len(channel_rows) + len(search_rows), "个"), _metric("内容数据", len(contents), "条"), _metric("采集任务", len(tasks), "个"), _metric("搜索源", search_status["provider"], "", "已配置" if search_status["configured"] else "缺 Key", "green" if search_status["configured"] else "red")],
            "hero": {"title": "数据源分类管理", "description": "基础设施、采集渠道和搜索服务三类数据源统一管理。", "primary_action": "系统设置", "primary_action_url": "/settings", "secondary_action": "新建采集", "secondary_action_url": "/", "tone": "white"},
            "tabs": ["基础设施", "采集渠道", "搜索服务"],
            "tab_contents": [
                {"label": "基础设施", "table": {"title": "基础设施列表", "columns": ["数据源名称", "类型", "平台", "状态", "数据量", "可用率"], "rows": source_rows}},
                {"label": "采集渠道", "table": {"title": "采集渠道列表", "columns": ["数据源名称", "类型", "平台", "状态", "数据量", "可用率"], "rows": channel_rows}},
                {"label": "搜索服务", "table": {"title": "搜索服务列表", "columns": ["数据源名称", "类型", "平台", "状态", "可用率"], "rows": search_rows}},
            ],
            "charts": [{"title": "基础设施状态", "kind": "bars", "series": [{"label": row["name"], "value": 100 if row["status"] in {"ok", "启用中", "在线"} else 0} for row in source_rows]}],
            "table": {"title": "数据源列表", "columns": ["数据源名称", "类型", "平台", "状态", "数据量", "可用率"], "rows": source_rows},
            "right": {
                **right,
                "alert_panel": {
                    "total": sum(1 for r in source_rows if r["status"] not in {"ok", "启用中", "在线"}),
                    "view_all_href": "/settings",
                    "items": [
                        {"title": r["name"], "level": "高风险" if r["status"] not in {"ok", "启用中", "在线"} else "低风险", "type": "离线" if r["status"] not in {"ok", "启用中", "在线"} else "正常", "text": f"当前状态: {r['status']}", "time": now.replace("Z", "").split("T")[-1][:5] if "T" in now else "-", "href": "/settings"}
                        for r in source_rows if r["status"] not in {"ok", "启用中", "在线"}
                    ],
                },
            },
            "bottom_panel": {
                "mode": "data_quality",
                "title": "数据采集与质量分析",
                "left": {"title": "近7天采集量趋势", "chart": {"title": "采集量", "kind": "line", "series": daily_counts(contents, "crawl_time")}},
                "right": {"title": "运行数据概览", "chart": {"title": "真实数据量", "kind": "horizontal_bars", "series": [{"label": "已采集内容", "value": len(contents)}, {"label": "已完成采集任务", "value": sum(1 for task in tasks if task.status == "completed")}, {"label": "失败采集任务", "value": sum(1 for task in tasks if task.status == "failed")}]}},
            },
        }

    if slug == "agents":
        online_agents = [agent for agent in agents if agent["status"] == "在线"]
        offline_agents_list = [agent for agent in agents if agent["status"] != "在线"]
        success_top = sorted([a for a in agents if a["status"] == "在线"], key=lambda x: x.get("name", ""))[:3]
        error_top = sorted(offline_agents_list, key=lambda x: x.get("name", ""))[:3]
        running_agent_jobs = [job for job in jobs if job.status == "running"]
        # The service card is fed by the same live dependency checks exposed
        # by /health; never fall back to a hard-coded "正常" placeholder.
        health_payload = health(db)
        service_status = lambda value: "正常" if str(value).lower() in {"ok", "online", "healthy"} else "不可用"
        return {
            **base,
            "title": "智能体中心",
            "subtitle": "展示智能体配置、在线状态、可工作原因和最近运行记录。",
            "sidebar_mode": "agent_alerts",
            "bottom_mode": "agent_stats",
            "metrics": [_metric("智能体总数", len(agents), "个"), _metric("在线", online_count, "个", tone="green"), _metric("离线", len(agents) - online_count, "个", tone="red" if online_count < len(agents) else "green"), _metric("运行记录", len(agent_runs), "条")],
            "hero": {"title": "智能体调度总览", "description": "智能体在线状态由真实配置和模型服务连通性决定，缺少 API Key 或模型不可达时显示离线。", "primary_action": "系统设置", "primary_action_url": "/settings", "secondary_action": "运行任务", "secondary_action_url": "/", "tone": "white"},
            "tabs": ["系统设置", "运行任务"],
            "tab_contents": [
                {
                    "label": "系统设置",
                    "charts": [
                        {"title": "舆情分析链路", "kind": "flow", "series": ["检索分析 Agent", "媒体研判 Agent", "态势洞察 Agent", "协作主持 Agent", "报告生成 Agent"]},
                        {"title": "真假研判链路", "kind": "flow", "series": ["Harness 路由", "按需专家（3-7）", "证据管理", "主持裁决", "质量门禁", "报告"]},
                    ],
                },
                {
                    "label": "运行任务",
                    "table": {"title": "当前执行中任务", "columns": ["任务ID", "任务类型", "智能体组合", "执行进度", "已运行时长"], "rows": [
                        {
                            "id": job.id, "type": _workflow_type_name(job.workflow_type),
                            "agents": job.current_step, "progress": f"{job.progress}%",
                            "duration": f"{max(1, int((datetime.utcnow() - job.created_at).total_seconds() / 60))}分钟",
                            "href": f"/tasks/{job.id}",
                        }
                        for job in running_agent_jobs[:8]
                    ]},
                },
            ],
            "charts": [{"title": "智能体分组", "kind": "donut", "series": [{"label": group, "value": sum(1 for agent in agents if agent["group"] == group)} for group in ["舆情分析智能体", "真假研判智能体", "通用支持智能体"]]}],
            "judgment_rules": "调度模式：Harness 先按输入特征选择最小专家集合；证据不完整、分歧未消解或质量门禁未通过时，不生成最终报告。",
            "table": {"title": "智能体能力矩阵", "columns": ["智能体", "任务域", "输入类型", "核心能力", "工具接入", "当前状态", "成功率"], "rows": [{"name": agent["name"], "domain": agent["domain"], "input": agent["input"], "capability": agent["capability"], "tools": agent["tools"], "status": f"{agent['status']} - {agent['reason']}", "success": agent["success"]} for agent in agents]},
            "right": {
                **right,
                "rank_items": [
                    {"label": "PostgreSQL", "value": service_status(health_payload.get("database"))},
                    {"label": "Redis", "value": service_status((health_payload.get("redis") or {}).get("status"))},
                    {"label": "MinIO", "value": service_status((health_payload.get("minio") or {}).get("status"))},
                    {"label": "Qdrant", "value": service_status((health_payload.get("qdrant") or {}).get("status"))},
                ],
                "alert_panel": {
                    "total": len(offline_agents_list),
                    "view_all_href": "/agents",
                    "items": [
                        {"title": agent["name"], "level": "高风险", "type": "离线", "text": agent.get("reason", ""), "time": "-", "href": "/settings"}
                        for agent in offline_agents_list[:5]
                    ],
                },
            },
            "bottom_panel": {
                "mode": "agent_stats",
                "title": "运行统计分析",
                "agent_stats": {
                    "trend_chart": {"title": "调用量趋势", "kind": "line", "series": daily_counts(agent_runs, "created_at")},
                    "top_success": [{"name": a["name"], "value": "已连通"} for a in success_top],
                    "top_error": [{"name": a["name"], "value": "离线"} for a in error_top],
                },
            },
        }

    return {
        **base,
        "title": "系统设置",
        "subtitle": "模型、API、搜索、采集、知识库和智能体运行参数配置。",
        "metrics": [_metric("配置分组", len(SETTING_GROUPS), "组"), _metric("在线智能体", online_count, "个", tone="green"), _metric("离线智能体", len(agents) - online_count, "个", tone="red" if online_count < len(agents) else "green")],
        "hero": {"title": "运行时配置中心", "description": "系统设置页读取并更新根目录 .env 文件。", "primary_action": "打开设置", "primary_action_url": "/settings", "tone": "white"},
    }


def _format_env_value(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    text_value = str(value)
    if not text_value:
        return ""
    if any(char.isspace() for char in text_value) or "#" in text_value:
        return '"' + text_value.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return text_value


def _read_env_lines() -> list[str]:
    if not ENV_FILE.exists():
        return []
    return ENV_FILE.read_text(encoding="utf-8").splitlines()


def _write_env_updates(updates: dict[str, object]) -> None:
    lines = _read_env_lines()
    found: set[str] = set()
    updated_lines: list[str] = []

    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in line:
            updated_lines.append(line)
            continue
        key, _ = line.split("=", 1)
        key = key.strip()
        if key in updates:
            updated_lines.append(f"{key}={_format_env_value(updates[key])}")
            found.add(key)
        else:
            updated_lines.append(line)

    for key, value in updates.items():
        if key not in found:
            updated_lines.append(f"{key}={_format_env_value(value)}")

    # API and workers read this shared file independently. Publish a complete new
    # inode inside the mounted directory, preserving the release image's symlink.
    target = ENV_FILE.resolve()
    with NamedTemporaryFile(dir=target.parent, delete=False, mode="w", encoding="utf-8") as stream:
        staged = Path(stream.name)
        try:
            stream.write("\n".join(updated_lines).rstrip() + "\n")
        except BaseException:
            stream.close()
            staged.unlink(missing_ok=True)
            raise
    try:
        os.replace(staged, target)
    finally:
        staged.unlink(missing_ok=True)


def init_db() -> None:
    Base.metadata.create_all(bind=engine)
    seed_admin_user()
    seed_default_knowledge_bases()
    clear_ui_page_snapshots()


def hash_password(password: str, salt: str | None = None) -> str:
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 120000).hex()
    return f"pbkdf2_sha256${salt}${digest}"


def verify_password(password: str, password_hash: str) -> bool:
    try:
        algorithm, salt, expected = password_hash.split("$", 2)
    except ValueError:
        return False
    if algorithm != "pbkdf2_sha256":
        return False
    candidate = hash_password(password, salt).split("$", 2)[2]
    return secrets.compare_digest(candidate, expected)


def seed_admin_user() -> None:
    settings = get_settings()
    with Session(engine) as db:
        existing = db.scalars(select(AdminUser).where(AdminUser.username == settings.admin_default_username)).first()
        if existing:
            return
        if not settings.admin_default_password.strip():
            raise RuntimeError("Set the administrator password before initializing the database.")
        db.add(
            AdminUser(
                username=settings.admin_default_username,
                password_hash=hash_password(settings.admin_default_password),
                display_name="MindVision Admin",
                role="admin",
            )
        )
        db.commit()


def seed_default_knowledge_bases() -> None:
    with Session(engine) as db:
        for item in DEFAULT_KNOWLEDGE_BASES:
            existing = db.scalars(select(KnowledgeBaseCollection).where(KnowledgeBaseCollection.slug == item["slug"])).first()
            if existing:
                if not existing.qdrant_collection:
                    existing.qdrant_collection = f"mindvision_kb_{item['slug']}"
                continue
            db.add(
                KnowledgeBaseCollection(
                    slug=item["slug"],
                    name=item["name"],
                    domain=item["domain"],
                    description=item["description"],
                    qdrant_collection=f"mindvision_kb_{item['slug']}",
                    enabled=1,
                )
            )
        db.commit()


def clear_ui_page_snapshots() -> None:
    with Session(engine) as db:
        db.execute(delete(UiPageSnapshot))
        db.commit()
        _clear_ui_page_cache()


def content_out(item: ContentItem) -> ContentOut:
    return ContentOut(
        id=item.id,
        crawl_task_id=item.crawl_task_id,
        platform=item.platform,
        content_type=item.content_type,
        title=item.title,
        text_preview=(item.text or "")[:120],
        author_name=item.author_name,
        source_url=item.source_url,
        publish_time=item.publish_time,
        crawl_time=item.crawl_time,
        risk_status=item.risk_status,
    )


def content_detail_out(item: ContentItem) -> ContentDetailOut:
    base = content_out(item).model_dump()
    return ContentDetailOut(
        **base,
        text=item.text,
        review_status=item.review_status,
        extra_metadata=item.extra_metadata or {},
        assets=item.assets,
    )


def _short_report_text(value, limit: int = 800) -> str:
    if value is None:
        return ""
    text_value = str(value).strip()
    if len(text_value) <= limit:
        return text_value
    return text_value[:limit].rstrip() + "..."


def generate_agent_workflow_report(
    content_payload: dict,
    risk_payload: dict | None,
    collaboration: dict,
) -> dict:
    document_ir = collaboration.get("document_ir") or {}
    metadata = document_ir.get("metadata") or {}
    query = collaboration.get("query") or content_payload.get("title") or "MindVision 协作分析"
    title = metadata.get("title") or f"MindVision Agent 协作分析报告 - {_short_report_text(query, 42)}"
    phases = collaboration.get("workflow_phases") or []
    turns = collaboration.get("turns") or []
    strategy = collaboration.get("strategy") or {}
    forum = collaboration.get("forum") or {}
    forum_log = collaboration.get("forum_log") or []
    sections = document_ir.get("sections") or []

    lines: list[str] = [
        f"# {title}",
        "",
        "## 分析对象",
        f"- 查询/主题：{query}",
        f"- 内容标题：{content_payload.get('title') or '未命名内容'}",
        f"- 来源平台：{content_payload.get('platform') or 'unknown'}",
        f"- 协作模式：{collaboration.get('collaboration_mode') or 'bettafish-full-analysis-flow'}",
        "",
        "## 工作流程",
    ]
    for phase in phases:
        lines.append(
            f"- {phase.get('step')} {phase.get('phase_name')}：{phase.get('operation')} "
            f"（组件：{', '.join(phase.get('components') or [])}；状态：{phase.get('status')}）"
        )

    lines.extend(["", "## 研究策略"])
    blocks = strategy.get("research_blocks") or []
    if blocks:
        for block in blocks:
            lines.append(f"- {block.get('name')}：{block.get('goal')}；工具：{', '.join(block.get('tools') or [])}")
    else:
        lines.append("- 当前使用默认分块研究策略。")

    lines.extend(["", "## Agent 主要结论"])
    for turn in turns:
        lines.append(f"### {turn.get('agent')} - {turn.get('role')}")
        lines.append(_short_report_text(turn.get("summary") or turn.get("status") or "已完成分析"))
        lines.append("")

    if forum:
        lines.extend(["## 论坛协作结论", _short_report_text(forum.get("speech") or forum.get("summary") or forum)])
        lines.append("")

    if forum_log:
        lines.append("## 论坛日志")
        for item in forum_log[:12]:
            if isinstance(item, dict):
                speaker = item.get("speaker") or item.get("agent") or "Agent"
                content = item.get("content") or item.get("speech") or item.get("summary") or item
                lines.append(f"- {speaker}：{_short_report_text(content, 260)}")
        lines.append("")

    if sections:
        lines.append("## IR 中间表示")
        for section in sections:
            lines.append(f"- {section.get('title') or section.get('id')}：{_short_report_text(section.get('body') or section, 360)}")
        lines.append("")

    if risk_payload:
        lines.extend(
            [
                "## 风险识别",
                f"- 风险等级：{risk_payload.get('risk_level')}",
                f"- 风险分数：{risk_payload.get('risk_score')}",
                f"- 置信度：{risk_payload.get('confidence')}",
                f"- 建议动作：{risk_payload.get('suggested_action')}",
                _short_report_text(risk_payload.get("model_explanation")),
            ]
        )

    markdown = "\n".join(lines).strip() + "\n"
    html = (
        "<article class=\"report\">"
        f"<h1>{escape(str(title))}</h1>"
        f"<pre>{escape(markdown)}</pre>"
        "</article>"
    )
    return {"title": title, "markdown": markdown, "html": html}


@router.get("/annotations/workbench", include_in_schema=False)
def annotation_workbench():
    for path in ANNOTATION_WORKBENCH:
        try:
            if path.exists():
                return Response(content=path.read_text(encoding="utf-8"), media_type="text/html")
        except OSError:
            continue
    raise HTTPException(status_code=503, detail="标注工作台尚未部署")


@router.get("/annotations/pack")
def annotation_pack():
    return _annotation_pack()


@router.get("/annotations/state")
def annotation_state(db: Session = Depends(get_db)):
    pack = _annotation_pack()
    row = _annotation_state(db, str(pack.get("pack_id") or ""))
    db.commit()
    return {"pack_id": row.pack_id, "revision": row.revision, "annotations": row.annotations or {}, "updated_at": row.updated_at}


@router.put("/annotations/items/{item_id}")
def save_annotation(item_id: str, payload: dict = Body(...), db: Session = Depends(get_db)):
    pack = _annotation_pack()
    pack_id = str(payload.get("pack_id") or "")
    current_pack_id = str(pack.get("pack_id") or "")
    if pack_id != current_pack_id:
        raise HTTPException(status_code=409, detail="标注数据包版本不匹配")
    expected = payload.get("expected_revision")
    if not isinstance(expected, int):
        raise HTTPException(status_code=422, detail="expected_revision 必须为整数")
    decision = payload.get("decision")
    if not isinstance(decision, dict):
        raise HTTPException(status_code=422, detail="decision 必须为对象")
    allowed_ids = {
        str(item.get("item_id"))
        for group in ("retrieval_items", "claim_items", "error_analysis_items")
        for item in (pack.get(group) or [])
        if isinstance(item, dict) and item.get("item_id")
    }
    if item_id not in allowed_ids:
        raise HTTPException(status_code=404, detail="标注项不存在")
    row = _annotation_state(db, current_pack_id)
    if row.revision != expected:
        raise HTTPException(status_code=409, detail={"message": "标注版本已更新，请刷新后重试", "revision": row.revision})
    annotations = dict(row.annotations or {})
    annotations[item_id] = {
        "decision": decision,
        "reviewer": str(payload.get("reviewer") or "").strip()[:120],
        "updated_at": datetime.utcnow().isoformat(timespec="seconds") + "Z",
    }
    row.annotations = annotations
    row.revision += 1
    db.commit()
    return {"pack_id": row.pack_id, "revision": row.revision, "item_id": item_id, "annotation": annotations[item_id]}


@router.get("/annotations/export")
def export_annotations(format: str = Query("json", pattern="^(json|retrieval_jsonl|qrels|claims_jsonl)$"), db: Session = Depends(get_db)):
    pack = _annotation_pack()
    row = _annotation_state(db, str(pack.get("pack_id") or ""))
    db.commit()
    annotations = row.annotations or {}
    if format == "json":
        return {"pack_id": row.pack_id, "revision": row.revision, "annotations": annotations}
    item_map = {
        str(item.get("item_id")): item
        for group in ("retrieval_items", "claim_items", "error_analysis_items")
        for item in (pack.get(group) or [])
        if isinstance(item, dict) and item.get("item_id")
    }
    rows = []
    for item_id, saved in annotations.items():
        item = item_map.get(item_id)
        if not item:
            continue
        decision = saved.get("decision") if isinstance(saved, dict) else {}
        if format == "retrieval_jsonl" and item_id.startswith("retrieval_"):
            rows.append({**item, "human_label": decision})
        elif format == "qrels" and item_id.startswith("retrieval_"):
            for doc_id in decision.get("relevant_document_ids") or []:
                rows.append({"query_id": item.get("query_id"), "document_id": doc_id, "relevance": decision.get("relevance", 1)})
        elif format == "claims_jsonl" and item_id.startswith("claim_"):
            rows.append({**item, "human_label": decision})
    body = "\n".join(json.dumps(row, ensure_ascii=False) for row in rows)
    return Response(content=body + ("\n" if body else ""), media_type="application/x-ndjson", headers={"Content-Disposition": f'attachment; filename="mindvision-{format}.jsonl"'})


@router.get("/health")
def health(db: Session = Depends(get_db)):
    settings = get_settings()
    db.execute(text("SELECT 1"))
    redis_status = "unavailable"
    redis_client = _redis_client()
    if redis_client:
        try:
            redis_status = "ok" if redis_client.ping() else "unavailable"
        except Exception:
            redis_status = "unavailable"

    minio_status = "unavailable"
    minio_client = _minio_client()
    if minio_client:
        try:
            minio_client.list_buckets()
            minio_status = "ok"
        except Exception:
            minio_status = "unavailable"

    qdrant_status = "unavailable"
    try:
        import requests

        response = requests.get(f"{settings.qdrant_url.rstrip('/')}/collections", timeout=2)
        qdrant_status = "ok" if response.status_code < 500 else "unavailable"
    except Exception:
        qdrant_status = "unavailable"

    return {
        "status": "ok",
        "service": settings.app_name,
        "database": "ok",
        "redis": {"status": redis_status, "url": settings.redis_url},
        "minio": {"status": minio_status, "endpoint": settings.minio_endpoint, "bucket_reports": settings.minio_bucket_reports},
        "qdrant": {"status": qdrant_status, "url": settings.qdrant_url, "collection": settings.qdrant_collection},
    }


@router.post("/auth/login")
def login(payload: dict, db: Session = Depends(get_db)):
    username = str(payload.get("username") or "").strip()
    password = str(payload.get("password") or "")
    if not username or not password:
        raise HTTPException(status_code=400, detail="username and password are required")

    user = db.scalars(select(AdminUser).where(AdminUser.username == username)).first()
    if not user or not user.is_active or not verify_password(password, user.password_hash):
        raise HTTPException(status_code=401, detail="invalid username or password")

    now = datetime.utcnow()
    user.last_login_at = now
    token = secrets.token_hex(32)
    digest = hashlib.sha256(token.encode("ascii")).hexdigest()
    db.execute(delete(LoginSession).where(LoginSession.expires_at <= now))
    db.add(LoginSession(token_hash=digest, user_id=user.id, expires_at=now + timedelta(days=7)))
    db.commit()
    return {
        "token": token,
        "user": {
            "id": user.id,
            "username": user.username,
            "display_name": user.display_name,
            "role": user.role,
        },
    }


def knowledge_base_out(row: KnowledgeBaseCollection, document_count: int = 0) -> dict:
    return {
        "id": row.id,
        "slug": row.slug,
        "name": row.name,
        "domain": row.domain,
        "description": row.description,
        "qdrant_collection": row.qdrant_collection,
        "enabled": bool(row.enabled),
        "document_count": document_count,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


def knowledge_document_out(row: KnowledgeDocumentRecord) -> dict:
    return {
        "id": row.id,
        "collection_id": row.collection_id,
        "title": row.title,
        "filename": row.filename,
        "content_type": row.content_type,
        "source_type": row.source_type,
        "storage_key": row.storage_key,
        "text_preview": (row.text or "")[:240],
        "status": row.status,
        "vector_status": row.vector_status,
        "extra_metadata": row.extra_metadata or {},
        "created_at": row.created_at,
    }


@router.get("/knowledge/bases")
def list_knowledge_bases(db: Session = Depends(get_db)):
    counts = dict(
        db.execute(
            select(KnowledgeDocumentRecord.collection_id, func.count(KnowledgeDocumentRecord.id)).group_by(
                KnowledgeDocumentRecord.collection_id
            )
        ).all()
    )
    rows = db.scalars(select(KnowledgeBaseCollection).order_by(KnowledgeBaseCollection.created_at)).all()
    return {"items": [knowledge_base_out(row, int(counts.get(row.id, 0))) for row in rows], "total": len(rows)}


@router.post("/knowledge/bases")
def create_knowledge_base(payload: dict, db: Session = Depends(get_db)):
    slug = str(payload.get("slug") or "").strip().lower().replace(" ", "_")
    name = str(payload.get("name") or "").strip()
    if not slug or not name:
        raise HTTPException(status_code=400, detail="slug and name are required")
    existing = db.scalars(select(KnowledgeBaseCollection).where(KnowledgeBaseCollection.slug == slug)).first()
    if existing:
        raise HTTPException(status_code=409, detail="knowledge base slug already exists")
    row = KnowledgeBaseCollection(
        slug=slug,
        name=name,
        domain=str(payload.get("domain") or "general"),
        description=str(payload.get("description") or ""),
        qdrant_collection=str(payload.get("qdrant_collection") or f"mindvision_kb_{slug}"),
        enabled=1 if payload.get("enabled", True) else 0,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return knowledge_base_out(row, 0)


@router.get("/knowledge/bases/{base_id}/documents")
def list_knowledge_documents(base_id: str, db: Session = Depends(get_db)):
    collection = db.get(KnowledgeBaseCollection, base_id)
    if not collection:
        collection = db.scalars(select(KnowledgeBaseCollection).where(KnowledgeBaseCollection.slug == base_id)).first()
    if not collection:
        raise HTTPException(status_code=404, detail="knowledge base not found")
    rows = db.scalars(
        select(KnowledgeDocumentRecord)
        .where(KnowledgeDocumentRecord.collection_id == collection.id)
        .order_by(desc(KnowledgeDocumentRecord.created_at))
    ).all()
    return {"items": [knowledge_document_out(row) for row in rows], "total": len(rows), "base": knowledge_base_out(collection, len(rows))}


@router.post("/knowledge/bases/{base_id}/documents")
async def upload_knowledge_document(
    base_id: str,
    file: UploadFile = File(...),
    title: str | None = Form(None),
    db: Session = Depends(get_db),
):
    collection = db.get(KnowledgeBaseCollection, base_id)
    if not collection:
        collection = db.scalars(select(KnowledgeBaseCollection).where(KnowledgeBaseCollection.slug == base_id)).first()
    if not collection:
        raise HTTPException(status_code=404, detail="knowledge base not found")
    if not collection.enabled:
        raise HTTPException(status_code=400, detail="knowledge base is disabled")

    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="empty file")
    extracted = _extract_upload_text(file.filename or "upload.txt", file.content_type or "", content)
    if not extracted.strip():
        raise HTTPException(status_code=400, detail="file has no extractable text")

    row = KnowledgeDocumentRecord(
        collection_id=collection.id,
        title=(title or Path(file.filename or "upload").stem).strip(),
        filename=file.filename or "upload",
        content_type=file.content_type or "application/octet-stream",
        source_type="upload",
        text=extracted,
        status="stored",
        vector_status="pending",
        extra_metadata={"collection_slug": collection.slug, "size_bytes": len(content)},
    )
    db.add(row)
    db.flush()
    row.storage_key = _store_knowledge_file(row.id, row.filename, content, row.content_type)
    row.vector_status = _qdrant_upsert_knowledge_document(collection, row)
    db.commit()
    db.refresh(row)
    return knowledge_document_out(row)


@router.get("/knowledge/candidates")
def list_knowledge_candidates(status: str | None = Query(None), db: Session = Depends(get_db)):
    rows = db.scalars(
        select(KnowledgeDocumentRecord)
        .where(KnowledgeDocumentRecord.source_type == "report_candidate")
        .order_by(desc(KnowledgeDocumentRecord.created_at))
    ).all()
    if status:
        rows = [row for row in rows if (row.extra_metadata or {}).get("candidate_status") == status]
    return {"items": [knowledge_document_out(row) for row in rows], "total": len(rows)}


@router.post("/knowledge/candidates/from-report")
def create_knowledge_candidates_from_report(payload: dict, db: Session = Depends(get_db)):
    report_id = str(payload.get("report_id") or "").strip()
    base_id = str(payload.get("base_id") or "").strip()
    if not report_id or not base_id:
        raise HTTPException(status_code=400, detail="report_id and base_id are required")
    report = db.get(Report, report_id)
    if not report:
        raise HTTPException(status_code=404, detail="report not found")
    collection = db.get(KnowledgeBaseCollection, base_id) or db.scalars(select(KnowledgeBaseCollection).where(KnowledgeBaseCollection.slug == base_id)).first()
    if not collection:
        raise HTTPException(status_code=404, detail="knowledge base not found")
    job = db.scalars(select(WorkflowJob).where(WorkflowJob.report_id == report.id).order_by(desc(WorkflowJob.created_at))).first()
    run = db.get(AgentRun, job.agent_run_id) if job and job.agent_run_id else None
    content = db.get(ContentItem, report.content_id)
    run_input = run.input_payload if run and isinstance(run.input_payload, dict) else {}
    declared = run_input.get("source_materials") if isinstance(run_input.get("source_materials"), list) else []
    sources = [item for item in declared if isinstance(item, dict) and item.get("url")]
    if not sources and content and content.source_url:
        sources = [{"url": content.source_url, "title": content.title, "platform": content.platform}]
    if not sources:
        raise HTTPException(status_code=400, detail="report has no source URLs to promote")
    created = []
    for source in sources:
        url = str(source.get("url"))
        fingerprint = hashlib.sha256(f"{report.id}|{url}".encode("utf-8")).hexdigest()
        duplicate = False
        for existing in db.scalars(select(KnowledgeDocumentRecord).where(KnowledgeDocumentRecord.collection_id == collection.id, KnowledgeDocumentRecord.source_type == "report_candidate")).all():
            if (existing.extra_metadata or {}).get("candidate_hash") == fingerprint:
                duplicate = True
                break
        if duplicate:
            continue
        title = str(source.get("title") or content.title if content else "报告来源候选")[:255]
        metadata = source.get("metadata") if isinstance(source.get("metadata"), dict) else {}
        provenance = {
            "candidate_status": "pending_review",
            "candidate_hash": fingerprint,
            "report_id": report.id,
            "report_title": report.title,
            "source_url": url,
            "provider": source.get("provider") or source.get("platform"),
            "published_date": metadata.get("published_date"),
            "note": "仅保存可追溯来源元数据；未把模型生成文本写成事实。",
        }
        text_value = "来源标题：%s\n来源链接：%s\n报告：%s\n状态：待人工复核" % (title, url, report.title)
        row = KnowledgeDocumentRecord(
            collection_id=collection.id,
            title=title,
            filename=f"candidate-{fingerprint[:12]}.txt",
            content_type="text/plain",
            source_type="report_candidate",
            text=text_value,
            status="candidate_pending_human_review",
            vector_status="not_indexed",
            extra_metadata=provenance,
        )
        db.add(row)
        created.append(row)
    db.commit()
    for row in created:
        db.refresh(row)
    return {"items": [knowledge_document_out(row) for row in created], "created": len(created), "status": "pending_review"}


@router.post("/knowledge/candidates/{document_id}/approve")
def approve_knowledge_candidate(document_id: str, db: Session = Depends(get_db)):
    row = db.get(KnowledgeDocumentRecord, document_id)
    if not row or row.source_type != "report_candidate":
        raise HTTPException(status_code=404, detail="knowledge candidate not found")
    metadata = dict(row.extra_metadata or {})
    metadata["candidate_status"] = "approved"
    metadata["reviewed_at"] = datetime.utcnow().isoformat(timespec="seconds") + "Z"
    row.extra_metadata = metadata
    row.status = "approved"
    db.commit()
    db.refresh(row)
    return knowledge_document_out(row)


@router.post("/knowledge/candidates/{document_id}/ingest")
def ingest_knowledge_candidate(document_id: str, db: Session = Depends(get_db)):
    row = db.get(KnowledgeDocumentRecord, document_id)
    if not row or row.source_type != "report_candidate":
        raise HTTPException(status_code=404, detail="knowledge candidate not found")
    if (row.extra_metadata or {}).get("candidate_status") != "approved":
        raise HTTPException(status_code=409, detail="candidate must be approved before ingest")
    collection = db.get(KnowledgeBaseCollection, row.collection_id)
    if not collection or not collection.enabled:
        raise HTTPException(status_code=400, detail="knowledge base is disabled or missing")
    row.status = "stored"
    row.vector_status = _qdrant_upsert_knowledge_document(collection, row)
    metadata = dict(row.extra_metadata or {})
    metadata["candidate_status"] = "ingested"
    metadata["ingested_at"] = datetime.utcnow().isoformat(timespec="seconds") + "Z"
    row.extra_metadata = metadata
    db.commit()
    db.refresh(row)
    return knowledge_document_out(row)

@router.delete("/knowledge/documents/{document_id}")
def delete_knowledge_document(document_id: str, db: Session = Depends(get_db)):
    row = db.get(KnowledgeDocumentRecord, document_id)
    if not row:
        raise HTTPException(status_code=404, detail="knowledge document not found")
    db.delete(row)
    db.commit()
    return {"deleted": document_id}


@router.get("/agents/capabilities")
def agent_capabilities():
    items = [
        QueryEngineAdapter().capabilities(),
        MediaEngineAdapter().capabilities(),
        InsightEngineAdapter().capabilities(),
        ForumEngineAdapter().capabilities(),
        SentimentAdapter().capabilities(),
        OrchestratorAdapter().capabilities(),
    ]
    return {"items": items, "total": len(items)}


@router.get("/agents/prompts")
def agent_prompt_inventory():
    items = prompt_inventory()
    return {"items": items, "total": len(items)}


@router.get("/agents/status")
def agent_runtime_status(validate_remote: bool = Query(True)):
    items = _agent_statuses(validate_remote=validate_remote)
    return {
        "items": items,
        "total": len(items),
        "online": sum(1 for item in items if item["status"] == "在线"),
        "offline": sum(1 for item in items if item["status"] != "在线"),
        "validated_remote": validate_remote,
    }


@router.get("/runtime/summary")
def runtime_summary(db: Session = Depends(get_db)):
    agents = _agent_statuses(validate_remote=False)
    v2_jobs = _v2_job_views()
    v2_reports = _v2_report_views()
    return {
        "agents_online": sum(1 for item in agents if item["status"] == "在线"),
        "agents_total": len(agents),
        "tasks_total": (db.scalar(select(func.count()).select_from(WorkflowJob)) or 0) + len(v2_jobs),
        "crawl_tasks_total": db.scalar(select(func.count()).select_from(CrawlTask)) or 0,
        "high_risk_total": db.scalar(
            select(func.count()).select_from(RiskAnalysis).where(RiskAnalysis.risk_level.in_(["L3", "L4"]))
        )
        or 0,
        "reports_total": (db.scalar(select(func.count()).select_from(Report)) or 0) + len(v2_reports),
    }


@router.get("/ui/pages")
def list_ui_pages(db: Session = Depends(get_db)):
    titles = {
        "dashboard": "全域总览",
        "sentiment": "舆情分析",
        "verification": "真假研判",
        "tasks": "任务中心",
        "reports": "报告中心",
        "data-sources": "数据源管理",
        "agents": "智能体中心",
        "knowledge": "知识库设置",
        "settings": "系统设置",
    }
    now = datetime.utcnow().isoformat(timespec="seconds") + "Z"
    return {
        "items": [
            {"slug": slug, "title": title, "updated_at": now}
            for slug, title in titles.items()
        ],
        "total": len(titles),
        "cache": {"ttl_seconds": UI_PAGE_CACHE_TTL_SECONDS},
    }


@router.get("/ui/pages/{slug}")
def get_ui_page(slug: str, db: Session = Depends(get_db)):
    cache_key = f"{UI_PAGE_REDIS_PREFIX}{slug}"
    cached = _cache_get_json(cache_key)
    if cached:
        return {**cached, "cache": {"hit": True, "backend": "redis_or_memory", "ttl_seconds": UI_PAGE_CACHE_TTL_SECONDS}}

    known_slugs = {"dashboard", "sentiment", "verification", "tasks", "reports", "data-sources", "agents", "knowledge", "settings"}
    if slug not in known_slugs:
        raise HTTPException(status_code=404, detail="ui page not found")
    page = build_live_ui_page(slug, db)
    payload = {
        "slug": slug,
        "title": page["title"],
        "updated_at": page.get("updated_at"),
        "payload": page,
    }
    _cache_set_json(cache_key, payload)
    return {**payload, "cache": {"hit": False, "backend": "redis_or_memory", "ttl_seconds": UI_PAGE_CACHE_TTL_SECONDS}}


@router.post("/agents/collaboration/preview")
def agent_collaboration_preview(payload: dict):
    return AgentCollaborationOrchestrator().preview(
        payload.get("query") or "舆情风险",
        workflow_type=payload.get("workflow_type") or payload.get("analysis_type") or payload.get("task_type") or "opinion",
    )


def _legacy_analysis(payload, user, db):
    from app.api.v2_routes_final import submit_legacy_professional
    data = dict(payload)
    slugs = data.pop("knowledge_base_slugs", None)
    if slugs:
        if not isinstance(slugs, list) or not all(isinstance(s, str) for s in slugs):
            raise HTTPException(422, "知识库范围无效。")
        docs = db.scalars(select(KnowledgeDocumentRecord).join(KnowledgeBaseCollection,
            KnowledgeDocumentRecord.collection_id == KnowledgeBaseCollection.id).where(
            KnowledgeBaseCollection.enabled == 1, KnowledgeBaseCollection.slug.in_(slugs),
            KnowledgeDocumentRecord.status == "stored").order_by(KnowledgeDocumentRecord.id).limit(25)).all()
        if len(docs) > 24:
            raise HTTPException(422, "所选知识库包含超过 24 份文档，请缩小范围或选择具体材料。")
        data["sources"] = [*(data.get("sources") or []),
                           *[{"title": d.title, "excerpt": (d.text or "")[:8000]} for d in docs if d.text]]
        data["evidence_policy"] = "provided_only"
    data.setdefault("workflow_type", data.get("analysis_type") or "sentiment")
    run = submit_legacy_professional(data, user)
    return {**run, "id": run["run_id"], "current_phase": run["current_step"], "progress": 0}


@router.post("/agents/collaboration/run", status_code=202)
@router.post("/agents/collaboration/run/async", status_code=202)
def agent_collaboration_run(payload: dict, user=Depends(current_user), db: Session = Depends(get_db)):
    return _legacy_analysis(payload, user, db)


@router.get("/agents/runs", response_model=Page)
def list_agent_runs(db: Session = Depends(get_db), limit: int = Query(50, ge=1, le=200), offset: int = 0):
    rows = db.scalars(select(AgentRun).order_by(desc(AgentRun.created_at)).offset(offset).limit(limit)).all()
    total = db.scalar(select(text("count(*)")).select_from(AgentRun)) or 0
    return Page(
        items=[
            {
                "id": row.id,
                "workflow_job_id": row.workflow_job_id,
                "workflow_type": row.workflow_type,
                "query": row.query,
                "orchestrator_backend": row.orchestrator_backend,
                "status": row.status,
                "current_phase": row.current_phase,
                "started_at": row.started_at,
                "finished_at": row.finished_at,
                "created_at": row.created_at,
                "error_message": row.error_message,
            }
            for row in rows
        ],
        total=total,
    )


@router.get("/agents/runs/{run_id}")
def get_agent_run(run_id: str, auth=Depends(bearer), db: Session = Depends(get_db)):
    if run_id.startswith("pr_"):
        from app.api.professional_routes import read
        result = read(run_id, current_user(auth, db))
        return {**result, "id": run_id, "current_phase": result["current_step"]}
    row = db.get(AgentRun, run_id)
    if not row:
        raise HTTPException(status_code=404, detail="agent run not found")
    return {
        "id": row.id,
        "workflow_job_id": row.workflow_job_id,
        "workflow_type": row.workflow_type,
        "query": row.query,
        "orchestrator_backend": row.orchestrator_backend,
        "status": row.status,
        "current_phase": row.current_phase,
        "input_payload": row.input_payload,
        "context_snapshot": row.context_snapshot,
        "workflow_phases": row.workflow_phases,
        "agent_turns": row.agent_turns,
        "forum_log": row.forum_log,
        "result_payload": row.result_payload,
        "error_message": row.error_message,
        "started_at": row.started_at,
        "finished_at": row.finished_at,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


def _infer_workflow_input_type(value: str) -> str:
    normalized = value.strip()
    if normalized.startswith(("http://", "https://")):
        return "url"
    if len(normalized) >= 40:
        return "manual"
    return "keyword"


@router.post("/workflows/run", status_code=202)
def start_workflow(payload: dict, user=Depends(current_user), db: Session = Depends(get_db)):
    return _legacy_analysis(payload, user, db)


@router.get("/workflows/jobs", response_model=Page)
def list_workflow_jobs(db: Session = Depends(get_db), limit: int = Query(50, ge=1, le=200), offset: int = 0):
    db_rows = db.scalars(select(WorkflowJob).order_by(desc(WorkflowJob.created_at))).all()
    v2_rows = _v2_job_views()
    all_rows = sorted([*db_rows, *v2_rows], key=lambda row: row.created_at, reverse=True)
    total = (db.scalar(select(text("count(*)")).select_from(WorkflowJob)) or 0) + len(v2_rows)
    return Page(items=[_job_view_payload(row) for row in all_rows[offset: offset + limit]], total=total)


@router.get("/workflows/jobs/{job_id}")
def get_workflow_job(job_id: str, auth=Depends(bearer), db: Session = Depends(get_db)):
    if job_id.startswith("pr_"):
        from app.api.professional_routes import read
        result = read(job_id, current_user(auth, db))
        return {**result, "id": job_id, "input_value": result["goal"]}
    row = db.get(WorkflowJob, job_id)
    if not row:
        # V2 Harness runs persist to checkpoint JSON rather than the legacy
        # WorkflowJob table.  Keep the detail endpoint consistent with the
        # merged list endpoint so a task-center click never loses a real run.
        row = next((item for item in _v2_job_views() if item.id == job_id), None)
    if not row:
        raise HTTPException(status_code=404, detail="workflow job not found")
    return {
        "id": row.id,
        "workflow_type": row.workflow_type,
        "input_type": row.input_type,
        "input_value": row.input_value,
        "status": row.status,
        "current_step": row.current_step,
        "progress": row.progress,
        "task_id": row.task_id,
        "content_id": row.content_id,
        "risk_id": row.risk_id,
        "agent_run_id": row.agent_run_id,
        "report_id": row.report_id,
        "payload": row.payload,
        "result": row.result,
        "error_message": row.error_message,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
        "completed_at": row.completed_at,
    }


@router.get("/system/apps")
def system_apps():
    apps = OrchestratorAdapter().runtime_apps()
    return {"items": apps, "total": len(apps)}


@router.get("/system/config-schema")
def system_config_schema():
    return OrchestratorAdapter().config_schema()


@router.get("/system/settings")
def system_settings():
    return {
        "groups": SETTING_GROUPS,
        "values": _settings_values(),
        "env_file": str(ENV_FILE),
        "secret_policy": "Secret values are not returned. Leave a secret field blank to keep the existing value.",
    }


@router.post("/system/settings", dependencies=[Depends(require_admin)])
def update_system_settings(payload: dict):
    incoming = payload.get("values") if isinstance(payload, dict) else None
    if not isinstance(incoming, dict):
        raise HTTPException(status_code=400, detail="values must be an object")

    updates: dict[str, object] = {}
    for key, value in incoming.items():
        normalized_key = str(key).upper()
        if normalized_key not in SETTING_KEYS:
            continue
        if normalized_key in SECRET_SETTING_KEYS and (value is None or str(value).strip() == ""):
            continue
        updates[normalized_key] = value

    if updates:
        _write_env_updates(updates)
        _clear_agent_status_cache()
        _clear_ui_page_cache()

    return {
        "saved": sorted(updates.keys()),
        "settings": system_settings(),
    }


@router.post("/workflows/bettafish/preview")
def bettafish_workflow_preview(payload: dict):
    return OrchestratorAdapter().workflow_preview(payload.get("query") or "舆情风险")


@router.get("/exports/examples")
def export_examples():
    return ExportAdapter().examples()


@router.post("/exports/report/{report_id}")
def export_report(report_id: str, payload: dict, db: Session = Depends(get_db)):
    report = db.get(Report, report_id)
    if not report:
        raise HTTPException(status_code=404, detail="report not found")
    return ExportAdapter().export_report(report, payload.get("target_format") or "pdf")


@router.get("/exports/pdf/dependencies")
def pdf_dependencies():
    return ExportAdapter().pdf_dependency_status()


@router.post("/exports/ir")
def export_ir(payload: dict):
    document_ir = payload.get("document_ir") or payload.get("ir") or payload
    return ExportAdapter().export_ir(document_ir, payload.get("target_format") or "pdf")


@router.post("/agents/query/preview")
def query_preview(payload: dict):
    return QueryEngineAdapter().preview(payload.get("query") or "舆情风险").__dict__


@router.post("/agents/search")
def agent_search(payload: dict):
    return QueryEngineAdapter().search(payload)




@router.post("/agents/search/multi")
def agent_search_multi(payload: dict):
    """Search all configured providers and return a deduplicated evidence snapshot."""
    return QueryEngineAdapter().search_multi(payload)


@router.post("/agents/query/run")
def query_agent_run(payload: dict):
    return QueryEngineAdapter().run_agent(payload)


@router.post("/media/inspect")
def media_inspect(payload: dict):
    return MediaEngineAdapter().inspect_url(payload.get("url") or "")


@router.post("/media/search")
def media_search(payload: dict):
    return MediaEngineAdapter().search(payload)


@router.post("/sentiment/analyze")
def sentiment_analyze(payload: dict):
    return SentimentAdapter().analyze(payload.get("text") or "")


@router.get("/sentiment/models")
def sentiment_models():
    return SentimentAdapter().inventory()


@router.post("/crawl/tasks", response_model=CrawlTaskOut)
def create_crawl_task(payload: CrawlTaskCreate, db: Session = Depends(get_db), user: AdminUser = Depends(current_user)):
    if payload.source_type != "manual" and os.getenv("MINDVISION_WORKER_MODE") == "external":
        raise HTTPException(503, "当前部署未运行独立采集服务。请在手动分析中使用联网检索，或在此导入已有原文。")
    if payload.source_type == "manual" and not (payload.text or "").strip():
        raise HTTPException(422, "请输入要导入的材料正文。")

    task = CrawlTask(
        **payload.model_dump(exclude={"title", "text"}),
        status="queued",
        message="任务已进入采集队列，等待 Worker 执行。",
    )
    db.add(task)
    if payload.source_type == "manual":
        draft, = MindSpiderCollector().collect(payload.model_dump())
        db.flush()
        db.add(ContentItem(
            crawl_task_id=task.id, platform=draft.platform, content_type=draft.content_type,
            title=draft.title, text=draft.text, author_name=draft.author_name,
            source_url=draft.source_url, extra_metadata=draft.metadata,
        ))
        task.status = "completed"
        task.total_items = 1
        task.message = "原文已导入来源材料。"
    db.commit()
    if payload.source_type != "manual":
        try:
            _enqueue_task("mindvision.collect.run", task.id)
        except HTTPException:
            task.status = "failed"
            task.message = "任务未能进入采集队列。"
            db.commit()
            raise
    _clear_ui_page_cache()
    db.refresh(task)
    return task


@router.get("/crawl/tasks", response_model=Page)
def list_crawl_tasks(db: Session = Depends(get_db), limit: int = Query(50, ge=1, le=200), offset: int = 0):
    rows = db.scalars(select(CrawlTask).order_by(desc(CrawlTask.created_at)).offset(offset).limit(limit)).all()
    total = db.scalar(select(text("count(*)")).select_from(CrawlTask)) or 0
    return Page(items=[CrawlTaskOut.model_validate(row).model_dump() for row in rows], total=total)


@router.get("/crawl/tasks/{task_id}/contents", response_model=Page)
def list_crawl_task_contents(task_id: str, db: Session = Depends(get_db)):
    rows = db.scalars(
        select(ContentItem).where(ContentItem.crawl_task_id == task_id).order_by(desc(ContentItem.crawl_time))
    ).all()
    return Page(items=[content_out(row).model_dump() for row in rows], total=len(rows))


@router.get("/contents", response_model=Page)
def list_contents(db: Session = Depends(get_db), limit: int = Query(50, ge=1, le=200), offset: int = 0, query: str = ""):
    materials = select(ContentItem)
    count = select(func.count()).select_from(ContentItem)
    if keyword := query.strip():
        matches = or_(*(column.icontains(keyword, autoescape=True) for column in (
            ContentItem.title, ContentItem.text, ContentItem.platform, ContentItem.author_name,
        )))
        materials = materials.where(matches)
        count = count.where(matches)
    rows = db.scalars(materials.order_by(desc(ContentItem.crawl_time), ContentItem.id).offset(offset).limit(limit)).all()
    total = db.scalar(count) or 0
    return Page(items=[content_out(row).model_dump() for row in rows], total=total)


@router.get("/contents/{content_id}", response_model=ContentDetailOut)
def get_content(content_id: str, db: Session = Depends(get_db)):
    item = db.scalars(
        select(ContentItem).where(ContentItem.id == content_id).options(selectinload(ContentItem.assets))
    ).first()
    if not item:
        raise HTTPException(status_code=404, detail="content not found")
    return content_detail_out(item)


@router.post("/risk/analyze/{content_id}", response_model=RiskDetailOut)
def analyze_content(content_id: str, db: Session = Depends(get_db)):
    item = db.get(ContentItem, content_id)
    if not item:
        raise HTTPException(status_code=404, detail="content not found")
    result = analyze_text(item.id, item.text, item.title)
    risk = RiskAnalysis(**result)
    db.add(risk)
    item.risk_status = "analyzed"
    db.commit()
    _clear_ui_page_cache()
    db.refresh(risk)
    return RiskDetailOut.model_validate(risk)


@router.post("/risk/analyze/{content_id}/async")
def analyze_content_async(content_id: str, db: Session = Depends(get_db)):
    item = db.get(ContentItem, content_id)
    if not item:
        raise HTTPException(status_code=404, detail="content not found")
    item.risk_status = "queued"
    db.commit()
    result = _enqueue_task("mindvision.risk.analyze", content_id)
    return {"content_id": content_id, "status": "queued", "celery_task_id": result.id}


@router.get("/risks", response_model=Page)
def list_risks(db: Session = Depends(get_db), limit: int = Query(50, ge=1, le=200), offset: int = 0):
    rows = db.scalars(select(RiskAnalysis).order_by(desc(RiskAnalysis.created_at)).offset(offset).limit(limit)).all()
    total = db.scalar(select(text("count(*)")).select_from(RiskAnalysis)) or 0
    return Page(items=[RiskOut.model_validate(row).model_dump() for row in rows], total=total)


@router.get("/insights/summary")
def insight_summary(db: Session = Depends(get_db)):
    contents = [content_out(row).model_dump() for row in db.scalars(select(ContentItem)).all()]
    risks = [RiskDetailOut.model_validate(row).model_dump() for row in db.scalars(select(RiskAnalysis)).all()]
    return InsightEngineAdapter().summarize(contents, risks)


@router.get("/risks/{risk_id}", response_model=RiskDetailOut)
def get_risk(risk_id: str, db: Session = Depends(get_db)):
    risk = db.get(RiskAnalysis, risk_id)
    if not risk:
        raise HTTPException(status_code=404, detail="risk not found")
    return RiskDetailOut.model_validate(risk)


@router.post("/forum/moderate/{risk_id}")
def moderate_risk(risk_id: str, db: Session = Depends(get_db)):
    risk = db.get(RiskAnalysis, risk_id)
    if not risk:
        raise HTTPException(status_code=404, detail="risk not found")
    return ForumEngineAdapter().moderate(RiskDetailOut.model_validate(risk).model_dump())


@router.post("/reports/content/{content_id}", response_model=ReportDetailOut)
def create_content_report(content_id: str, db: Session = Depends(get_db)):
    item = db.get(ContentItem, content_id)
    if not item:
        raise HTTPException(status_code=404, detail="content not found")
    risk = db.scalars(
        select(RiskAnalysis).where(RiskAnalysis.content_id == content_id).order_by(desc(RiskAnalysis.created_at))
    ).first()
    content_payload = content_detail_out(item).model_dump()
    risk_payload = RiskDetailOut.model_validate(risk).model_dump() if risk else None
    generated = generate_content_risk_report(content_payload, risk_payload)
    report = Report(content_id=item.id, risk_id=risk.id if risk else None, **generated)
    db.add(report)
    db.flush()
    report.storage_key = _store_report_files(report.id, generated)
    db.commit()
    _clear_ui_page_cache()
    db.refresh(report)
    return ReportDetailOut.model_validate(report)


@router.post("/reports/workflow/{content_id}", response_model=ReportDetailOut)
def create_workflow_report(content_id: str, payload: dict, db: Session = Depends(get_db)):
    item = db.get(ContentItem, content_id)
    if not item:
        raise HTTPException(status_code=404, detail="content not found")

    risk = db.scalars(
        select(RiskAnalysis).where(RiskAnalysis.content_id == content_id).order_by(desc(RiskAnalysis.created_at))
    ).first()
    collaboration = payload.get("collaboration") if isinstance(payload, dict) else None
    if not isinstance(collaboration, dict):
        raise HTTPException(status_code=400, detail="collaboration must be an object")

    content_payload = content_detail_out(item).model_dump()
    risk_payload = RiskDetailOut.model_validate(risk).model_dump() if risk else None
    generated = generate_agent_workflow_report(content_payload, risk_payload, collaboration)
    report = Report(content_id=item.id, risk_id=risk.id if risk else None, **generated)
    db.add(report)
    db.flush()
    report.storage_key = _store_report_files(report.id, generated)
    db.commit()
    _clear_ui_page_cache()
    db.refresh(report)
    return ReportDetailOut.model_validate(report)


@router.post("/reports/workflow/{content_id}/async")
def create_workflow_report_async(content_id: str, payload: dict, db: Session = Depends(get_db)):
    item = db.get(ContentItem, content_id)
    if not item:
        raise HTTPException(status_code=404, detail="content not found")
    collaboration = payload.get("collaboration") if isinstance(payload, dict) else None
    if not isinstance(collaboration, dict):
        raise HTTPException(status_code=400, detail="collaboration must be an object")
    result = _enqueue_task("mindvision.report.workflow", content_id, collaboration)
    return {"content_id": content_id, "status": "queued", "celery_task_id": result.id}


@router.get("/reports", response_model=Page)
def list_reports(db: Session = Depends(get_db), limit: int = Query(50, ge=1, le=200), offset: int = 0):
    db_rows = db.scalars(select(Report).order_by(desc(Report.created_at))).all()
    v2_rows = _v2_report_views()
    all_rows = sorted([*db_rows, *v2_rows], key=lambda row: row.created_at, reverse=True)
    items: list[dict] = []
    for row in all_rows[offset: offset + limit]:
        if getattr(row, "v2_mcp", False):
            items.append({
                "id": row.id,
                "content_id": row.content_id,
                "risk_id": None,
                "title": row.title,
                "created_at": row.created_at,
            })
        else:
            items.append(ReportOut.model_validate(row).model_dump())
    total = (db.scalar(select(text("count(*)")).select_from(Report)) or 0) + len(v2_rows)
    return Page(items=items, total=total)


@router.get("/reports/{report_id}/pdf")
def download_report_pdf(report_id: str, db: Session = Depends(get_db)):
    report = db.get(Report, report_id)
    if not report:
        raise HTTPException(status_code=404, detail="report not found")
    pdf_bytes = None
    if report.storage_key:
        client = _minio_client()
        if client:
            try:
                settings = get_settings()
                pdf_bytes = client.get_object(
                    Bucket=settings.minio_bucket_reports,
                    Key=f"{report.storage_key}/report.pdf",
                )["Body"].read()
            except Exception:
                pdf_bytes = None
    if pdf_bytes is None:
        try:
            pdf_bytes = render_report_pdf(report.title, report.markdown)
        except Exception as exc:
            raise HTTPException(status_code=503, detail=f"PDF rendering unavailable: {exc}") from exc
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="mindvision-{report.id}.pdf"'},
    )

@router.get("/reports/{report_id}/audit")
def download_report_audit(report_id: str, db: Session = Depends(get_db)):
    report = db.get(Report, report_id)
    if not report:
        raise HTTPException(status_code=404, detail="report not found")
    storage_key = report.storage_key or f"reports/{report.id}"
    client = _minio_client()
    if not client:
        raise HTTPException(status_code=503, detail="report storage unavailable")
    try:
        settings = get_settings()
        body = client.get_object(Bucket=settings.minio_bucket_reports, Key=f"{storage_key}/audit.md")["Body"].read()
    except Exception as exc:
        raise HTTPException(status_code=404, detail="audit not available") from exc
    return Response(content=body, media_type="text/markdown; charset=utf-8", headers={"Content-Disposition": f'attachment; filename="mindvision-{report.id}-audit.md"'})


@router.get("/reports/{report_id}/audit.json")
def download_report_audit_json(report_id: str, db: Session = Depends(get_db)):
    report = db.get(Report, report_id)
    if not report:
        raise HTTPException(status_code=404, detail="report not found")
    storage_key = report.storage_key or f"reports/{report.id}"
    client = _minio_client()
    if not client:
        raise HTTPException(status_code=503, detail="report storage unavailable")
    try:
        settings = get_settings()
        body = client.get_object(Bucket=settings.minio_bucket_reports, Key=f"{storage_key}/audit.json")["Body"].read()
    except Exception as exc:
        raise HTTPException(status_code=404, detail="audit not available") from exc
    return Response(content=body, media_type="application/json; charset=utf-8")


@router.get("/reports/{report_id}/audit.pdf")
def download_report_audit_pdf(report_id: str, db: Session = Depends(get_db)):
    report = db.get(Report, report_id)
    if not report:
        raise HTTPException(status_code=404, detail="report not found")
    storage_key = report.storage_key or f"reports/{report.id}"
    client = _minio_client()
    pdf_bytes = None
    if client:
        try:
            settings = get_settings()
            pdf_bytes = client.get_object(Bucket=settings.minio_bucket_reports, Key=f"{storage_key}/audit.pdf")["Body"].read()
        except Exception:
            pdf_bytes = None
        if pdf_bytes is None:
            try:
                body = client.get_object(Bucket=settings.minio_bucket_reports, Key=f"{storage_key}/audit.md")["Body"].read().decode("utf-8")
                pdf_bytes = render_report_pdf("MindVision 运行说明与审计记录", body)
            except Exception:
                pdf_bytes = None
    if pdf_bytes is None:
        raise HTTPException(status_code=404, detail="audit not available")
    return Response(content=pdf_bytes, media_type="application/pdf", headers={"Content-Disposition": f'attachment; filename="mindvision-{report.id}-audit.pdf"'})

@router.post("/reports/{report_id}/audit/regenerate")
def regenerate_report_audit(report_id: str, db: Session = Depends(get_db)):
    report = db.get(Report, report_id)
    if not report:
        raise HTTPException(status_code=404, detail="report not found")
    job = db.scalars(select(WorkflowJob).where(WorkflowJob.report_id == report.id).order_by(desc(WorkflowJob.created_at))).first()
    if not job or not job.agent_run_id:
        raise HTTPException(status_code=404, detail="agent run not found")
    run = db.get(AgentRun, job.agent_run_id)
    content = db.get(ContentItem, report.content_id)
    if not run or not content:
        raise HTTPException(status_code=404, detail="audit source not found")
    from app.services.task_runtime import build_run_audit
    from app.services.report_pdf import store_audit_artifacts
    content_payload = {"id": content.id, "title": content.title, "text": content.text, "platform": content.platform, "content_type": content.content_type, "source_url": content.source_url, "publish_time": content.publish_time, "crawl_time": content.crawl_time, "risk_status": content.risk_status}
    run_payload = dict(run.result_payload or {})
    run_payload["audit_input_payload"] = dict(run.input_payload or {})
    payload, markdown = build_run_audit(content_payload, run_payload)
    ok = store_audit_artifacts(report.id, markdown, payload)
    if not ok:
        raise HTTPException(status_code=503, detail="audit storage unavailable")
    return {"report_id": report.id, "status": "completed", "audit": payload}

@router.post("/reports/{report_id}/refresh")
def refresh_report_artifacts(report_id: str, db: Session = Depends(get_db)):
    report = db.get(Report, report_id)
    if not report:
        raise HTTPException(status_code=404, detail="report not found")
    job = db.scalars(select(WorkflowJob).where(WorkflowJob.report_id == report.id).order_by(desc(WorkflowJob.created_at))).first()
    if not job or not job.agent_run_id:
        raise HTTPException(status_code=404, detail="agent run not found")
    run = db.get(AgentRun, job.agent_run_id)
    content = db.get(ContentItem, report.content_id)
    if not run or not content:
        raise HTTPException(status_code=404, detail="report source not found")
    from app.services.task_runtime import build_workflow_report, ensure_research_snapshot, serialize_risk
    from app.services.report_pdf import store_audit_artifacts, store_report_artifacts
    content_payload = {"id": content.id, "title": content.title, "text": content.text, "platform": content.platform, "content_type": content.content_type, "source_url": content.source_url, "publish_time": content.publish_time, "crawl_time": content.crawl_time, "risk_status": content.risk_status}
    collaboration = dict(run.result_payload or {})
    collaboration["audit_input_payload"] = dict(run.input_payload or {})
    collaboration = ensure_research_snapshot(content_payload, collaboration)
    risk = db.get(RiskAnalysis, report.risk_id) if report.risk_id else None
    generated = build_workflow_report(content_payload, serialize_risk(risk), collaboration)
    report.title, report.markdown, report.html = generated["title"], generated["markdown"], generated["html"]
    storage_key = store_report_artifacts(report.id, report.title, report.markdown, report.html)
    if not storage_key:
        raise HTTPException(status_code=503, detail="report storage unavailable")
    report.storage_key = storage_key
    audit_payload, audit_markdown = __import__("app.services.task_runtime", fromlist=["build_run_audit"]).build_run_audit(content_payload, collaboration)
    if not store_audit_artifacts(report.id, audit_markdown, audit_payload):
        raise HTTPException(status_code=503, detail="audit storage unavailable")
    db.commit()
    return {"report_id": report.id, "status": "completed", "pdf": f"/reports/{report.id}/pdf", "audit": f"/reports/{report.id}/audit"}

@router.get("/reports/{report_id}/artifacts/status")
def report_artifacts_status(report_id: str, db: Session = Depends(get_db)):
    """Return persisted report/audit object status; does not fall back to rendering."""
    report = db.get(Report, report_id)
    if not report:
        raise HTTPException(status_code=404, detail="report not found")
    storage_key = report.storage_key or f"reports/{report.id}"
    client = _minio_client()
    keys = {
        "report_markdown": f"{storage_key}/report.md",
        "report_html": f"{storage_key}/report.html",
        "report_pdf": f"{storage_key}/report.pdf",
        "audit_markdown": f"{storage_key}/audit.md",
        "audit_json": f"{storage_key}/audit.json",
        "audit_pdf": f"{storage_key}/audit.pdf",
    }
    stored = {}
    error = None
    if client:
        settings = get_settings()
        for name, key in keys.items():
            try:
                head = client.head_object(Bucket=settings.minio_bucket_reports, Key=key)
                stored[name] = {"exists": True, "bytes": int(head.get("ContentLength") or 0), "content_type": head.get("ContentType")}
            except Exception:
                stored[name] = {"exists": False, "bytes": 0}
    else:
        error = "report storage unavailable"
        stored = {name: {"exists": False, "bytes": 0} for name in keys}
    return {
        "report_id": report.id,
        "storage_key": report.storage_key,
        "storage_backend_available": bool(client),
        "stored": stored,
        "persisted_complete": bool(client) and all(item.get("exists") and item.get("bytes", 0) > 0 for item in stored.values()),
        "error": error,
    }
@router.get("/reports/{report_id}", response_model=ReportDetailOut)
def get_report(report_id: str, db: Session = Depends(get_db)):
    report = db.get(Report, report_id)
    if not report:
        raise HTTPException(status_code=404, detail="report not found")
    return ReportDetailOut.model_validate(report)












