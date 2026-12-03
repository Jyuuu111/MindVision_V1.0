from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urlparse

import requests


@dataclass
class CollectedAsset:
    asset_type: str
    url: str
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class CollectedContent:
    platform: str
    content_type: str
    title: str
    text: str
    author_name: str | None = None
    source_url: str | None = None
    publish_time: datetime | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    assets: list[CollectedAsset] = field(default_factory=list)


class _ReadableHtmlParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.title = ""
        self._capture_title = False
        self._capture_text = False
        self._current: list[str] = []
        self.paragraphs: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "title":
            self._capture_title = True
        if tag in {"p", "article", "section", "h1", "h2", "h3"}:
            self._capture_text = True
            self._current = []

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self._capture_title = False
        if tag in {"p", "article", "section", "h1", "h2", "h3"} and self._capture_text:
            text = " ".join("".join(self._current).split())
            if len(text) >= 20:
                self.paragraphs.append(text)
            self._capture_text = False
            self._current = []

    def handle_data(self, data: str) -> None:
        if self._capture_title:
            self.title += data.strip()
        if self._capture_text:
            self._current.append(data)


def _domain(url: str) -> str:
    host = urlparse(url).netloc.lower()
    return host.removeprefix("www.") or "web"


def _parse_provider_datetime(value: Any) -> datetime | None:
    """Parse a provider-declared publication time; return None for crawl-only timestamps."""
    if not value:
        return None
    raw = str(value).strip()
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return parsed.astimezone(timezone.utc).replace(tzinfo=None) if parsed.tzinfo else parsed
    except ValueError:
        for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%Y-%m-%d %H:%M:%S"):
            try:
                return datetime.strptime(raw, fmt)
            except ValueError:
                continue
    return None

def _clean_title(value: str, fallback: str) -> str:
    normalized = " ".join((value or "").split())
    return normalized[:120] or fallback


class MindSpiderCollector:
    """Real collection adapter for MindVision.

    - manual: stores user-provided text only.
    - url: fetches the URL over HTTP and extracts readable text.
    - keyword: calls the configured real search API through SearchRuntime.

    Missing API keys or failed URL fetches are surfaced as errors. The collector
    no longer fabricates sample platform posts.
    """

    def collect(self, task: dict[str, Any]) -> list[CollectedContent]:
        source_type = task.get("source_type") or "keyword"
        if source_type == "manual":
            return self._collect_manual(task)
        if source_type == "url":
            return [self._collect_url(task)]
        return self._collect_keyword(task)

    def _collect_manual(self, task: dict[str, Any]) -> list[CollectedContent]:
        text = str(task.get("text") or "").strip()
        if not text:
            raise ValueError("manual source_type requires non-empty text")
        title = _clean_title(str(task.get("title") or ""), text[:60] or "手动导入内容")
        return [
            CollectedContent(
                platform=str(task.get("platform") or "manual"),
                content_type="text",
                title=title,
                text=text,
                author_name="管理员导入",
                source_url=task.get("url"),
                publish_time=None,
                metadata={"collector": "manual_import", "source_type": "manual", "published_date_source": "user_not_provided"},
            )
        ]

    def _collect_url(self, task: dict[str, Any]) -> CollectedContent:
        url = str(task.get("url") or "").strip()
        if not url:
            raise ValueError("url source_type requires url")
        response = requests.get(
            url,
            headers={"User-Agent": "MindVisionCollector/1.0"},
            timeout=30,
        )
        response.raise_for_status()

        content_type = response.headers.get("content-type", "")
        body = response.text
        if "html" in content_type.lower():
            parser = _ReadableHtmlParser()
            parser.feed(body)
            title = _clean_title(str(task.get("title") or parser.title), url)
            text = "\n".join(parser.paragraphs).strip()
        else:
            title = _clean_title(str(task.get("title") or ""), url)
            text = body.strip()

        if not text:
            text = re.sub(r"\s+", " ", body).strip()[:5000]
        if not text:
            raise ValueError(f"no readable text extracted from {url}")

        return CollectedContent(
            platform=str(task.get("platform") or _domain(url)),
            content_type="url",
            title=title,
            text=text,
            author_name=_domain(url),
            source_url=url,
            publish_time=None,
            metadata={"collector": "url_fetch", "http_status": response.status_code, "content_type": content_type, "published_date_source": "user_url_not_provided"},
        )

    def _collect_keyword(self, task: dict[str, Any]) -> list[CollectedContent]:
        keyword = str(task.get("keyword") or task.get("title") or "").strip()
        if not keyword:
            raise ValueError("keyword source_type requires keyword")

        try:
            from search_runtime import SearchRuntime
        except Exception as exc:
            raise RuntimeError("SearchRuntime is unavailable; install query-service dependencies") from exc

        runtime = SearchRuntime()
        if task.get("multi_source"):
            search = runtime.search_multi(
                keyword,
                tool="comprehensive_search",
                max_results=int(task.get("max_results") or 10),
                providers=task.get("providers") or task.get("search_providers"),
                start_date=task.get("start_date"),
                end_date=task.get("end_date"),
            )
        else:
            search = runtime.search(
                keyword,
                tool="comprehensive_search",
                max_results=int(task.get("max_results") or 10),
                provider=task.get("provider"),
            )
        if search.get("status") != "ok":
            detail = search.get("error") or search.get("status") or "search failed"
            raise RuntimeError(f"real search collection failed: {detail}")

        # Persist bounded, non-secret execution telemetry. The same run-level
        # summary is attached to each item; auditors read it once.
        provider_responses = search.get("provider_responses") if isinstance(search.get("provider_responses"), list) else [search]
        search_tool_calls = [
            {
                "provider": str(response.get("provider") or ""),
                "tool": str(response.get("tool") or search.get("tool") or ""),
                "status": str(response.get("status") or "unknown"),
                "attempts": int(response.get("attempts") or 0),
                "elapsed_ms": response.get("elapsed_ms"),
                "timed_out": "timeout" in str(response.get("error") or "").lower()
                or "timed out" in str(response.get("error") or "").lower(),
                "rate_limited": bool(response.get("rate_limited")),
            }
            for response in provider_responses if isinstance(response, dict)
        ]

        items: list[CollectedContent] = []
        for result in search.get("results") or []:
            url = str(result.get("url") or "")
            text = str(result.get("content") or search.get("answer") or "").strip()
            title = _clean_title(str(result.get("title") or ""), keyword)
            if not text and url:
                try:
                    fetched = self._collect_url({"url": url, "title": title, "platform": _domain(url)})
                    text = fetched.text
                    title = fetched.title or title
                except Exception:
                    text = ""
            if not text:
                continue
            items.append(
                CollectedContent(
                    platform=_domain(url) if url else str(search.get("provider") or "web"),
                    content_type="search_result",
                    title=title,
                    text=text,
                    author_name=str(search.get("provider") or "search"),
                    source_url=url or None,
                    publish_time=_parse_provider_datetime(result.get("published_date")) if result.get("published_date_source") != "crawl_time" else None,
                    metadata={
                        "collector": "search_runtime",
                        "source_type": "keyword",
                        "provider": result.get("providers") or search.get("provider") or search.get("providers_succeeded"),
                        "providers": result.get("providers") or search.get("providers_succeeded") or [],
                        "tool": search.get("tool"),
                        "score": result.get("score"),
                        "published_date": result.get("published_date"),
                        "published_date_source": result.get("published_date_source") or "unknown",
                        "search_source_count": search.get("source_count"),
                        "duplicate_merged_count": search.get("duplicate_merged_count"),
                        "search_data_gaps": search.get("data_gaps") or [],
                        "search_tool_calls": search_tool_calls,
                        "observed_at": datetime.utcnow().isoformat() + "Z",
                    },
                )
            )

        if not items:
            raise RuntimeError("real search returned no readable content")
        return items
