from __future__ import annotations

import os
from typing import Any

from search_runtime import SearchRuntime
from provider_auth import env_value, resolve_api_key


class OpenAICompatibleResearchAgent:
    """Small API-facing agent using BettaFish's OpenAI-compatible contract."""

    def __init__(self) -> None:
        self.api_key, self.api_key_source = resolve_api_key("QUERY_ENGINE_API_KEY")
        self.base_url = env_value("QUERY_ENGINE_BASE_URL", "https://dashscope.aliyuncs.com/compatible-mode/v1")
        self.model_name = env_value("QUERY_ENGINE_MODEL_NAME", "qwen-plus")
        self.search = SearchRuntime()

    def configured(self) -> bool:
        return bool(self.api_key and self.model_name)

    def run(
        self,
        query: str,
        max_results: int = 6,
        use_search: bool = True,
        search_tool: str = "comprehensive_search",
        search_provider: str | None = None,
    ) -> dict[str, Any]:
        cleaned = " ".join((query or "").split()) or "public opinion risk"
        search_payload: dict[str, Any] | None = None
        if use_search:
            search_payload = self.search.search(
                cleaned,
                tool=search_tool,
                max_results=max_results,
                provider=search_provider,
            )

        if not self.configured():
            return {
                "query": cleaned,
                "status": "config_required",
                "engine": "QueryEngine",
                "required": ["QUERY_ENGINE_API_KEY", "QUERY_ENGINE_BASE_URL", "QUERY_ENGINE_MODEL_NAME"],
                "search": search_payload,
                "message": "LLM execution is ready; add the API key and model name in .env.",
            }

        try:
            from openai import OpenAI
        except ImportError:
            return {
                "query": cleaned,
                "status": "dependency_missing",
                "engine": "QueryEngine",
                "required_package": "openai",
                "search": search_payload,
            }

        evidence = self._format_evidence(search_payload)
        system_prompt = (
            "You are MindVision QueryEngine, migrated from BettaFish. "
            "Plan public-opinion research, use supplied search evidence, identify risk signals, "
            "and produce a concise structured Chinese report. "
            "If evidence is missing or a provider is not configured, state exactly what is missing."
        )
        user_prompt = (
            f"Research query: {cleaned}\n\n"
            f"Search evidence:\n{evidence}\n\n"
            "Return sections: 1) event summary, 2) propagation clues, "
            "3) risk signals, 4) next searches/tool calls, 5) response suggestions."
        )

        try:
            client_kwargs: dict[str, Any] = {"api_key": self.api_key, "max_retries": 0}
            if self.base_url:
                client_kwargs["base_url"] = self.base_url
            client = OpenAI(**client_kwargs)
            response = client.chat.completions.create(
                model=self.model_name,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                temperature=0.2,
                timeout=float(os.getenv("QUERY_ENGINE_REQUEST_TIMEOUT", "1800")),
            )
            content = response.choices[0].message.content if response.choices else ""
            return {
                "query": cleaned,
                "status": "ok",
                "engine": "QueryEngine",
                "model": self.model_name,
                "base_url": self.base_url,
                "search": search_payload,
                "report": (content or "").strip(),
            }
        except Exception as exc:
            return {
                "query": cleaned,
                "status": "error",
                "engine": "QueryEngine",
                "model": self.model_name,
                "base_url": self.base_url,
                "search": search_payload,
                "error": str(exc),
            }

    @staticmethod
    def _format_evidence(search_payload: dict[str, Any] | None) -> str:
        if not search_payload:
            return "No search was requested."
        lines = [
            f"provider={search_payload.get('provider')} status={search_payload.get('status')} "
            f"configured={search_payload.get('configured')}"
        ]
        if search_payload.get("answer"):
            lines.append(f"summary: {search_payload['answer']}")
        for index, item in enumerate(search_payload.get("results") or [], start=1):
            title = item.get("title") or ""
            url = item.get("url") or ""
            content = (item.get("content") or "")[:600]
            date = item.get("published_date") or ""
            lines.append(f"{index}. {title} {date}\n{url}\n{content}")
        if len(lines) == 1 and search_payload.get("error"):
            lines.append(f"error: {search_payload['error']}")
        return "\n\n".join(lines)



