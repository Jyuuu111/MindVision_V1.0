from __future__ import annotations

from urllib.parse import urlparse

from search_runtime import SearchRuntime


class MediaEngineAdapter:
    """MVP media metadata extractor inspired by BettaFish MediaEngine."""

    def inspect_url(self, url: str) -> dict:
        parsed = urlparse(url or "")
        suffix = (parsed.path.rsplit(".", 1)[-1].lower() if "." in parsed.path else "")
        asset_type = "image" if suffix in {"jpg", "jpeg", "png", "webp", "gif"} else "video" if suffix in {"mp4", "mov", "m3u8"} else "web"
        return {
            "url": url,
            "asset_type": asset_type,
            "host": parsed.netloc,
            "path": parsed.path,
            "can_preview": asset_type in {"image", "video"},
            "source_reference": "services/media-service/app/media_engine",
        }

    def search(self, payload: dict) -> dict:
        provider = payload.get("provider")
        if provider is None:
            provider = "bocha"
        return SearchRuntime().search(
            query=payload.get("query") or "public opinion media evidence",
            tool=payload.get("tool") or "comprehensive_search",
            max_results=int(payload.get("max_results") or 10),
            provider=provider,
            start_date=payload.get("start_date"),
            end_date=payload.get("end_date"),
        )

    def capabilities(self) -> dict:
        configured = SearchRuntime().configured_providers()
        return {
            "name": "MediaEngine",
            "source_path": "services/media-service/app/media_engine",
            "features": ["multimodal search prompts", "Bocha multimodal search", "Anspire search", "report summaries"],
            "search_providers": configured,
            "mvp_mode": "real-search-adapter" if configured.get("bocha") or configured.get("anspire") else "metadata-inspection",
        }
