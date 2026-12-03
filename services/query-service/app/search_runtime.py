from __future__ import annotations

import os
import json
import time
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests


@dataclass
class NormalizedSearchResult:
    title: str
    url: str
    content: str = ""
    score: float | None = None
    published_date: str | None = None
    published_date_source: str = "provider_declared"
    source_type: str = "webpage"
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class NormalizedSearchResponse:
    query: str
    provider: str
    tool: str
    configured: bool
    status: str
    answer: str | None = None
    results: list[NormalizedSearchResult] = field(default_factory=list)
    images: list[dict[str, Any]] = field(default_factory=list)
    cards: list[dict[str, Any]] = field(default_factory=list)
    follow_ups: list[str] = field(default_factory=list)
    error: str | None = None
    attempts: int = 0
    rate_limited: bool = False
    elapsed_ms: float | None = None

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["results"] = [asdict(item) for item in self.results]
        return payload


class SearchRuntime:
    """BettaFish-compatible search runtime for Tavily, Bocha, and Anspire."""

    def __init__(self) -> None:
        self.provider = self._normalize_provider(self._config_value("SEARCH_TOOL_TYPE", "tavily"))
        self.tavily_api_key = self._config_value("TAVILY_API_KEY")
        self.bocha_api_key = self._config_value("BOCHA_WEB_SEARCH_API_KEY")
        self.bocha_base_url = self._config_value("BOCHA_BASE_URL", "https://api.bocha.cn/v1/ai-search")
        self.anspire_api_key = self._config_value("ANSPIRE_API_KEY")
        self.anspire_base_url = self._config_value("ANSPIRE_BASE_URL", "https://plugin.anspire.cn/api/ntsearch/search")
        self.timeout = int(self._config_value("SEARCH_TIMEOUT", "60"))
        self.max_retries = int(self._config_value("SEARCH_MAX_RETRIES", "3"))

    @staticmethod
    def _config_value(name: str, default: str = "") -> str:
        candidates = [Path("/workspace/.env"), Path.cwd() / ".env", Path(__file__).resolve().parents[4] / ".env"]
        for path in candidates:
            try:
                if not path.exists():
                    continue
                for line in path.read_text(encoding="utf-8").splitlines():
                    stripped = line.strip()
                    if not stripped or stripped.startswith("#") or "=" not in stripped:
                        continue
                    key, raw = stripped.split("=", 1)
                    if key.strip() == name:
                        return raw.strip().strip('"').strip("'") or default
            except OSError:
                continue
        return os.getenv(name) or default

    @staticmethod
    def _normalize_provider(provider: str) -> str:
        value = (provider or "").strip().lower()
        if value in {"bocha", "bochaapi", "bocha_api"}:
            return "bocha"
        if value in {"anspire", "anspireapi", "anspire_api"}:
            return "anspire"
        return "tavily"

    def configured_providers(self) -> dict[str, bool]:
        return {
            "tavily": bool(self.tavily_api_key),
            "bocha": bool(self.bocha_api_key),
            "anspire": bool(self.anspire_api_key),
        }

    def search(
        self,
        query: str,
        tool: str = "comprehensive_search",
        max_results: int = 10,
        provider: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> dict[str, Any]:
        started = time.perf_counter()
        selected = self._normalize_provider(provider or self.provider)
        if selected == "bocha":
            response = self._bocha_search(query, tool, max_results)
        elif selected == "anspire":
            response = self._anspire_search(query, tool, max_results, start_date, end_date)
        else:
            response = self._tavily_search(query, tool, max_results, start_date, end_date)
        response.elapsed_ms = round((time.perf_counter() - started) * 1000, 1)
        return response.to_dict()

    def search_multi(
        self,
        query: str,
        tool: str = "comprehensive_search",
        max_results: int = 10,
        providers: list[str] | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> dict[str, Any]:
        """Fan out one event query to configured providers and merge evidence.

        Coverage and data gaps are explicit; social engagement metrics are never
        estimated when a provider does not return them.
        """
        configured = self.configured_providers()
        selected = [self._normalize_provider(item) for item in (providers or configured.keys())]
        selected = list(dict.fromkeys(selected))
        responses: list[dict[str, Any]] = []
        merged: dict[str, dict[str, Any]] = {}
        errors: list[str] = []
        for provider in selected:
            response = self.search(query, tool=tool, max_results=max_results, provider=provider, start_date=start_date, end_date=end_date)
            responses.append(response)
            if response.get("status") not in {"ok", "partial"}:
                if response.get("error"):
                    errors.append(f"{provider}: {response['error']}")
                continue
            for item in response.get("results") or []:
                url = str(item.get("url") or "").strip()
                title = str(item.get("title") or "").strip()
                key = url.lower() or title.lower()
                if not key:
                    continue
                row = merged.setdefault(key, {**item, "providers": [], "source_domain": urlparse(url).netloc.lower() if url else None, "engagement": self._engagement_metrics(item)})
                if provider not in row["providers"]:
                    row["providers"].append(provider)
                if len(str(item.get("content") or "")) > len(str(row.get("content") or "")):
                    row["content"] = item.get("content") or row.get("content")
                if not row.get("published_date") and item.get("published_date"):
                    row["published_date"] = item.get("published_date")

        results = list(merged.values())
        dates = [str(item.get("published_date")) for item in results if item.get("published_date")]
        domain_counts = Counter(str(item.get("source_domain") or "unknown") for item in results)
        metric_rows = [item.get("engagement") or {} for item in results]
        has_observed_engagement = any(any(value is not None for value in row.values()) for row in metric_rows)
        status = "ok" if results else ("config_required" if not any(configured.get(p) for p in selected) else "partial")
        gaps = list(errors)
        if not has_observed_engagement:
            gaps.append("供应商未返回公开阅读量、点赞、评论或转发字段；报告不进行估算")
        if not dates:
            gaps.append("结果缺少可验证的发布时间；时间线只能标注采集时间，不能声称为发布时刻")
        return {
            "query": query,
            "tool": tool,
            "status": status,
            "providers_attempted": selected,
            "providers_succeeded": [item.get("provider") for item in responses if item.get("status") == "ok"],
            "source_count": len(results),
            "duplicate_merged_count": sum(max(0, len(item.get("providers") or []) - 1) for item in results),
            "results": results,
            "provider_responses": responses,
            "domain_distribution": dict(domain_counts),
            "date_range": {"min": min(dates) if dates else None, "max": max(dates) if dates else None},
            "engagement_metrics": {"available": has_observed_engagement, "status": "observed" if has_observed_engagement else "not_provided"},
            "data_gaps": gaps,
        }

    @staticmethod
    def _engagement_metrics(item: dict[str, Any]) -> dict[str, Any]:
        raw = item.get("raw") if isinstance(item.get("raw"), dict) else {}
        return {key: raw.get(key, item.get(key)) for key in ("view_count", "read_count", "like_count", "comment_count", "share_count", "engagement_count")}
    def _with_retry(self, operation):
        last_error: Exception | None = None
        for attempt in range(1, self.max_retries + 2):
            try:
                return operation(), attempt, False
            except requests.HTTPError as exc:
                last_error = exc
                status_code = exc.response.status_code if exc.response is not None else None
                if status_code == 429:
                    retry_after = exc.response.headers.get("Retry-After") if exc.response is not None else None
                    delay = float(retry_after) if retry_after and retry_after.isdigit() else min(2 ** attempt, 20)
                    if attempt <= self.max_retries:
                        time.sleep(delay)
                        continue
                    return exc, attempt, True
                if attempt <= self.max_retries and status_code in {500, 502, 503, 504}:
                    time.sleep(min(2 ** attempt, 20))
                    continue
                raise
            except Exception as exc:  # network/client SDK failures
                last_error = exc
                if attempt <= self.max_retries:
                    time.sleep(min(2 ** attempt, 20))
                    continue
                break
        raise last_error or RuntimeError("search failed")

    def _tavily_search(
        self,
        query: str,
        tool: str,
        max_results: int,
        start_date: str | None,
        end_date: str | None,
    ) -> NormalizedSearchResponse:
        if not self.tavily_api_key:
            return self._missing_key(query, "tavily", tool, "TAVILY_API_KEY")
        try:
            from tavily import TavilyClient
        except ImportError:
            return self._missing_dependency(query, "tavily", tool, "tavily-python")

        def operation():
            client = TavilyClient(api_key=self.tavily_api_key)
            params: dict[str, Any] = {
                "query": query,
                "max_results": max_results,
                "topic": "general",
                "search_depth": "advanced" if tool in {"deep_search_news", "comprehensive_search"} else "basic",
                "include_answer": tool in {"deep_search_news", "comprehensive_search"},
            }
            if tool == "search_images_for_news":
                params.update({"include_images": True, "include_image_descriptions": True})
            if tool in {"search_last_24_hours", "search_news_last_24_hours"}:
                params["time_range"] = "d"
            if tool in {"search_last_week", "search_news_last_week"}:
                params["time_range"] = "w"
            if start_date and end_date:
                params.update({"start_date": start_date, "end_date": end_date})
            return client.search(**params)

        try:
            raw, attempts, rate_limited = self._with_retry(operation)
            if isinstance(raw, Exception):
                return self._error(query, "tavily", tool, str(raw), attempts, rate_limited)
            results = [
                NormalizedSearchResult(
                    title=item.get("title") or "",
                    url=item.get("url") or "",
                    content=item.get("content") or "",
                    score=item.get("score"),
                    published_date=item.get("published_date"),
                    published_date_source="provider_declared",
                    raw=item,
                )
                for item in raw.get("results", [])
            ]
            return NormalizedSearchResponse(
                query=query,
                provider="tavily",
                tool=tool,
                configured=True,
                status="ok",
                answer=raw.get("answer"),
                results=results,
                images=raw.get("images") or [],
                attempts=attempts,
            )
        except Exception as exc:
            return self._error(query, "tavily", tool, str(exc), self.max_retries + 1)

    def _bocha_search(self, query: str, tool: str, max_results: int) -> NormalizedSearchResponse:
        if not self.bocha_api_key:
            return self._missing_key(query, "bocha", tool, "BOCHA_WEB_SEARCH_API_KEY")

        def operation():
            payload: dict[str, Any] = {
                "query": query,
                "count": max_results,
                "stream": False,
                "answer": tool not in {"web_search_only"},
            }
            if tool in {"search_last_24_hours", "search_news_last_24_hours"}:
                payload["freshness"] = "oneDay"
            if tool in {"search_last_week", "search_news_last_week"}:
                payload["freshness"] = "oneWeek"
            response = requests.post(
                self.bocha_base_url,
                headers={"Authorization": f"Bearer {self.bocha_api_key}", "Content-Type": "application/json"},
                json=payload,
                timeout=self.timeout,
            )
            response.raise_for_status()
            return response.json()

        try:
            raw, attempts, rate_limited = self._with_retry(operation)
            if isinstance(raw, Exception):
                return self._error(query, "bocha", tool, str(raw), attempts, rate_limited)
            parsed = self._parse_bocha_response(raw, query, tool, attempts)
            return parsed
        except Exception as exc:
            return self._error(query, "bocha", tool, str(exc), self.max_retries + 1)

    def _parse_bocha_response(
        self,
        raw: dict[str, Any],
        query: str,
        tool: str,
        attempts: int,
    ) -> NormalizedSearchResponse:
        results: list[NormalizedSearchResult] = []
        images: list[dict[str, Any]] = []
        cards: list[dict[str, Any]] = []
        follow_ups: list[str] = []
        answer: str | None = None

        for message in raw.get("messages", []) or []:
            if message.get("role") != "assistant":
                continue
            msg_type = message.get("type")
            content_type = message.get("content_type")
            content = message.get("content")
            try:
                content_data = message.get("content") if isinstance(content, dict) else json.loads(content or "{}")
            except Exception:
                content_data = content

            if msg_type == "answer" and content_type == "text":
                answer = content_data if isinstance(content_data, str) else str(content_data)
            elif msg_type == "follow_up":
                if isinstance(content_data, list):
                    follow_ups.extend(str(item) for item in content_data)
                elif content_data:
                    follow_ups.append(str(content_data))
            elif msg_type == "source" and content_type == "webpage" and isinstance(content_data, dict):
                for item in content_data.get("value", []) or []:
                    results.append(
                        NormalizedSearchResult(
                            title=item.get("name") or item.get("title") or "",
                            url=item.get("url") or "",
                            content=item.get("snippet") or item.get("content") or "",
                            published_date=item.get("dateLastCrawled"),
                            published_date_source="crawl_time",
                            raw=item,
                        )
                    )
            elif msg_type == "source" and content_type == "image":
                images.append(content_data if isinstance(content_data, dict) else {"value": content_data})
            elif msg_type == "source":
                cards.append({"card_type": content_type, "content": content_data})

        return NormalizedSearchResponse(
            query=query,
            provider="bocha",
            tool=tool,
            configured=True,
            status="ok",
            answer=answer,
            results=results,
            images=images,
            cards=cards,
            follow_ups=follow_ups,
            attempts=attempts,
        )

    def _anspire_search(
        self,
        query: str,
        tool: str,
        max_results: int,
        start_date: str | None,
        end_date: str | None,
    ) -> NormalizedSearchResponse:
        if not self.anspire_api_key:
            return self._missing_key(query, "anspire", tool, "ANSPIRE_API_KEY")

        def operation():
            params: dict[str, Any] = {"query": query, "top_k": max_results}
            from_time, to_time = start_date, end_date
            if tool in {"search_last_24_hours", "search_news_last_24_hours"}:
                to_time_dt = datetime.now()
                from_time = (to_time_dt - timedelta(days=1)).strftime("%Y-%m-%d %H:%M:%S")
                to_time = to_time_dt.strftime("%Y-%m-%d %H:%M:%S")
            if tool in {"search_last_week", "search_news_last_week"}:
                to_time_dt = datetime.now()
                from_time = (to_time_dt - timedelta(days=7)).strftime("%Y-%m-%d %H:%M:%S")
                to_time = to_time_dt.strftime("%Y-%m-%d %H:%M:%S")
            if from_time:
                params["FromTime"] = from_time
            if to_time:
                params["ToTime"] = to_time
            response = requests.get(
                self.anspire_base_url,
                headers={"Authorization": f"Bearer {self.anspire_api_key}", "Accept": "*/*"},
                params=params,
                timeout=self.timeout,
            )
            response.raise_for_status()
            return response.json()

        try:
            raw, attempts, rate_limited = self._with_retry(operation)
            if isinstance(raw, Exception):
                return self._error(query, "anspire", tool, str(raw), attempts, rate_limited)
            results = [
                NormalizedSearchResult(
                    title=item.get("title") or "",
                    url=item.get("url") or "",
                    content=item.get("content") or "",
                    score=item.get("score"),
                    published_date=item.get("date"),
                    published_date_source="provider_declared",
                    raw=item,
                )
                for item in raw.get("results", []) or []
            ]
            return NormalizedSearchResponse(
                query=query,
                provider="anspire",
                tool=tool,
                configured=True,
                status="ok",
                results=results,
                attempts=attempts,
            )
        except Exception as exc:
            return self._error(query, "anspire", tool, str(exc), self.max_retries + 1)

    @staticmethod
    def _missing_key(query: str, provider: str, tool: str, key_name: str) -> NormalizedSearchResponse:
        return NormalizedSearchResponse(
            query=query,
            provider=provider,
            tool=tool,
            configured=False,
            status="config_required",
            error=f"Missing {key_name}",
        )

    @staticmethod
    def _missing_dependency(query: str, provider: str, tool: str, package: str) -> NormalizedSearchResponse:
        return NormalizedSearchResponse(
            query=query,
            provider=provider,
            tool=tool,
            configured=True,
            status="dependency_missing",
            error=f"Install Python package: {package}",
        )

    @staticmethod
    def _error(
        query: str,
        provider: str,
        tool: str,
        error: str,
        attempts: int,
        rate_limited: bool = False,
    ) -> NormalizedSearchResponse:
        return NormalizedSearchResponse(
            query=query,
            provider=provider,
            tool=tool,
            configured=True,
            status="rate_limited" if rate_limited else "error",
            error=error,
            attempts=attempts,
            rate_limited=rate_limited,
        )
