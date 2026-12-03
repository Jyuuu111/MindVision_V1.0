from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from llm_runtime import OpenAICompatibleResearchAgent
from search_runtime import SearchRuntime


@dataclass
class QueryPreview:
    query: str
    suggested_searches: list[str]
    report_outline: list[str]
    source: str = "BettaFish QueryEngine adapter"


class QueryEngineAdapter:
    """Facade for migrated BettaFish QueryEngine."""

    def preview(self, query: str) -> QueryPreview:
        cleaned = " ".join((query or "舆情风险").split())
        return QueryPreview(
            query=cleaned,
            suggested_searches=[
                f"{cleaned} 最新进展",
                f"{cleaned} 权威通报",
                f"{cleaned} 社交平台讨论",
            ],
            report_outline=[
                "事件概述",
                "传播脉络",
                "风险信号",
                "处置建议",
            ],
        )

    def search(self, payload: dict) -> dict:
        return SearchRuntime().search(
            query=payload.get("query") or "public opinion risk",
            tool=payload.get("tool") or "comprehensive_search",
            max_results=int(payload.get("max_results") or 10),
            provider=payload.get("provider"),
            start_date=payload.get("start_date"),
            end_date=payload.get("end_date"),
        )

    def search_multi(self, payload: dict) -> dict:
        runtime = SearchRuntime()
        providers = payload.get("providers")
        if isinstance(providers, str):
            providers = [item.strip() for item in providers.split(",") if item.strip()]
        return runtime.search_multi(
            query=payload.get("query") or "public opinion risk",
            tool=payload.get("tool") or "comprehensive_search",
            max_results=int(payload.get("max_results") or 5),
            providers=providers,
            start_date=payload.get("start_date"),
            end_date=payload.get("end_date"),
        )
    def run_agent(self, payload: dict) -> dict:
        return OpenAICompatibleResearchAgent().run(
            query=payload.get("query") or "public opinion risk",
            max_results=int(payload.get("max_results") or 6),
            use_search=bool(payload.get("use_search", True)),
            search_tool=payload.get("search_tool") or payload.get("tool") or "comprehensive_search",
            search_provider=payload.get("provider"),
        )

    def capabilities(self) -> dict:
        runtime = SearchRuntime()
        configured = runtime.configured_providers()
        return {
            "name": "QueryEngine",
            "source_path": "services/query-service/app/query_engine",
            "migrated_at": datetime.utcnow().isoformat(timespec="seconds") + "Z",
            "features": [
                "query planning",
                "Tavily news search",
                "Bocha multimodal search",
                "Anspire web search",
                "OpenAI-compatible LLM research agent",
            ],
            "search_providers": configured,
            "mvp_mode": "real-adapter" if any(configured.values()) else "config-required",
        }
