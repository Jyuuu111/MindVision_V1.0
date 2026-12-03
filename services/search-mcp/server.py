"""MindVision Search MCP server (official MCP Python SDK)."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Any

from mcp.server.fastmcp import FastMCP

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "services" / "query-service" / "app"))
from query_adapter import QueryEngineAdapter  # noqa: E402

mcp = FastMCP("MindVision Search")


async def _search(query: str, top_k: int = 8, tool: str = "basic_search_news") -> dict[str, Any]:
    return await asyncio.to_thread(QueryEngineAdapter().search, {"query": query, "max_results": top_k, "tool": tool})


@mcp.tool()
async def web_search(query: str, top_k: int = 8) -> dict[str, Any]:
    """Search configured web providers and return normalized source records."""
    return await _search(query, top_k)


@mcp.tool()
async def search_news(query: str, top_k: int = 8, time_range: str = "") -> dict[str, Any]:
    """Search news providers with an optional provider-supported time range."""
    result = await _search(query, top_k, "deep_search_news")
    result["time_range"] = time_range
    return result


@mcp.tool()
async def fetch_source(url: str) -> dict[str, Any]:
    """Fetch a source through the configured search adapter."""
    return await _search(url, 1, "fetch_source")


if __name__ == "__main__":
    mcp.run(transport="streamable-http", host="0.0.0.0", port=int(__import__("os").getenv("SEARCH_MCP_PORT", "8101")))
