from functools import lru_cache
import os
from pathlib import Path

from dotenv import dotenv_values
from pydantic_settings import BaseSettings, SettingsConfigDict

RUNTIME_ENV = Path(__file__).resolve().parents[4] / ".env"
# Legacy adapters copy dotenv values into os.environ later during import. Only the
# variables supplied by the launcher take precedence over shared file updates.
_LAUNCH_ENV_KEYS = frozenset(key.upper() for key in os.environ)
_BOOTSTRAP_FILE = dotenv_values(RUNTIME_ENV)

class Settings(BaseSettings):
    app_name: str = "MindVision Minimal API"
    api_prefix: str = ""
    database_url: str = "sqlite:///./mindvision_dev.db"
    redis_url: str = "redis://localhost:6379/0"
    celery_broker_url: str = "redis://localhost:6379/0"
    celery_result_backend: str = "redis://localhost:6379/1"
    minio_endpoint: str = "http://localhost:9000"
    minio_access_key: str = "mindvision"
    minio_secret_key: str = "mindvision123"
    minio_bucket_reports: str = "mindvision-reports"
    qdrant_url: str = "http://localhost:6333"
    cors_origins: str = "http://localhost:3000,http://127.0.0.1:3000"
    query_engine_api_key: str = ""
    query_engine_base_url: str = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    query_engine_model_name: str = "qwen-plus"
    media_engine_api_key: str = ""
    media_engine_base_url: str = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    media_engine_model_name: str = "qwen-plus"
    insight_engine_api_key: str = ""
    insight_engine_base_url: str = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    insight_engine_model_name: str = "qwen-plus"
    report_engine_api_key: str = ""
    report_engine_base_url: str = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    report_engine_model_name: str = "qwen-plus"
    forum_host_api_key: str = ""
    forum_host_base_url: str = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    forum_host_model_name: str = "qwen-plus"
    verification_agent_api_key: str = ""
    verification_agent_base_url: str = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    verification_agent_model_name: str = "qwen-plus"
    verification_agent_temperature: float = 0.1
    verification_agent_max_tokens: int = 2000
    verification_agent_request_timeout: int = 180
    fact_check_agent_api_key: str = ""
    fact_check_agent_base_url: str = ""
    fact_check_agent_model_name: str = ""
    fact_check_agent_temperature: str = ""
    fact_check_agent_max_tokens: str = ""
    content_rationality_agent_api_key: str = ""
    content_rationality_agent_base_url: str = ""
    content_rationality_agent_model_name: str = ""
    content_rationality_agent_temperature: str = ""
    content_rationality_agent_max_tokens: str = ""
    source_credibility_agent_api_key: str = ""
    source_credibility_agent_base_url: str = ""
    source_credibility_agent_model_name: str = ""
    source_credibility_agent_temperature: str = ""
    source_credibility_agent_max_tokens: str = ""
    tamper_trace_agent_api_key: str = ""
    tamper_trace_agent_base_url: str = ""
    tamper_trace_agent_model_name: str = ""
    tamper_trace_agent_temperature: str = ""
    tamper_trace_agent_max_tokens: str = ""
    aigc_detection_agent_api_key: str = ""
    aigc_detection_agent_base_url: str = ""
    aigc_detection_agent_model_name: str = ""
    aigc_detection_agent_temperature: str = ""
    aigc_detection_agent_max_tokens: str = ""
    risk_content_agent_api_key: str = ""
    risk_content_agent_base_url: str = ""
    risk_content_agent_model_name: str = ""
    risk_content_agent_temperature: str = ""
    risk_content_agent_max_tokens: str = ""
    propagation_risk_agent_api_key: str = ""
    propagation_risk_agent_base_url: str = ""
    propagation_risk_agent_model_name: str = ""
    propagation_risk_agent_temperature: str = ""
    propagation_risk_agent_max_tokens: str = ""
    task_planner_agent_api_key: str = ""
    task_planner_agent_base_url: str = ""
    task_planner_agent_model_name: str = ""
    task_planner_agent_temperature: str = ""
    task_planner_agent_max_tokens: str = ""
    evidence_manager_agent_api_key: str = ""
    evidence_manager_agent_base_url: str = ""
    evidence_manager_agent_model_name: str = ""
    evidence_manager_agent_temperature: str = ""
    evidence_manager_agent_max_tokens: str = ""
    host_agent_api_key: str = ""
    host_agent_base_url: str = ""
    host_agent_model_name: str = ""
    host_agent_temperature: str = ""
    host_agent_max_tokens: str = ""
    report_generator_agent_api_key: str = ""
    report_generator_agent_base_url: str = ""
    report_generator_agent_model_name: str = ""
    report_generator_agent_temperature: str = ""
    report_generator_agent_max_tokens: str = ""
    keyword_optimizer_api_key: str = ""
    keyword_optimizer_base_url: str = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    keyword_optimizer_model_name: str = "qwen-plus"
    tavily_api_key: str = ""
    bocha_base_url: str = "https://api.bocha.cn/v1/ai-search"
    bocha_web_search_api_key: str = ""
    anspire_base_url: str = "https://plugin.anspire.cn/api/ntsearch/search"
    anspire_api_key: str = ""
    search_tool_type: str = "tavily"
    search_timeout: int = 60
    search_max_retries: int = 3
    agent_orchestrator_backend: str = "langgraph"
    agent_collaboration_max_reflections: int = 1
    agent_context_max_chars: int = 12000
    knowledge_base_enabled: bool = True
    knowledge_base_top_k: int = 5
    knowledge_base_backend: str = "qdrant"
    knowledge_embedding_api_key: str = ""
    knowledge_embedding_base_url: str = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    knowledge_embedding_model: str = "text-embedding-v3"
    knowledge_embedding_dim: int = 1024
    qdrant_collection: str = "mindvision_knowledge"
    qdrant_timeout: int = 20
    forum_host_trigger_turns: int = 3
    crawler_mode: str = "multi_platform_adapter"
    crawler_platform: str = "multi"
    crawler_max_items: int = 20
    crawler_login_enabled: bool = False
    mindspider_api_key: str = ""
    mindspider_base_url: str = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    mindspider_model_name: str = "qwen-plus"
    sentiment_model_backend: str = "lexicon"
    sentiment_model_type: str = "bayes"
    sentiment_model_cache_dir: str = ""
    sentiment_model_auto_download: bool = False
    sentiment_transformer_model: str = "tabularisai/multilingual-sentiment-analysis"
    qwen3_sentiment_model_type: str = "embedding"
    qwen3_sentiment_model_size: str = "0.6B"
    admin_default_username: str = "admin"
    admin_default_password: str = ""

    model_config = SettingsConfigDict(
        env_file=RUNTIME_ENV,
        env_file_encoding="utf-8",
        extra="ignore",
    )

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]


@lru_cache(maxsize=1)
def _settings_at(file_version) -> Settings:
    values = dotenv_values(RUNTIME_ENV)
    overrides = {}
    for key in _BOOTSTRAP_FILE.keys() | values.keys():
        field = key.lower()
        if key.upper() in _LAUNCH_ENV_KEYS or field not in Settings.model_fields:
            continue
        # A removed key must not fall back to the copy left by load_dotenv.
        value = values.get(key)
        overrides[field] = Settings.model_fields[field].default if value is None else value
    return Settings(_env_file=RUNTIME_ENV, **overrides)


def get_settings() -> Settings:
    try:
        stat = RUNTIME_ENV.stat()
        version = (stat.st_ino, stat.st_mtime_ns, stat.st_size)
    except FileNotFoundError:
        version = None
    return _settings_at(version)


