"""Search MCP service using MCP SDK 2.x MCPServer + Streamable HTTP."""
from __future__ import annotations
import asyncio
import os
import sys
from pathlib import Path
from typing import Any
from mcp.server import MCPServer

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "services" / "query-service" / "app"))
from query_adapter import QueryEngineAdapter  # noqa: E402

mcp = MCPServer("MindVision Search")

async def _search(query: str, top_k: int, tool: str) -> dict[str, Any]:
    return await asyncio.to_thread(QueryEngineAdapter().search, {"query": query, "max_results": top_k, "tool": tool})

@mcp.tool()
async def web_search(query: str, top_k: int = 8) -> dict[str, Any]:
    """Search configured web providers and return normalized source records."""
    return await _search(query, top_k, "basic_search_news")

@mcp.tool()
async def search_news(query: str, top_k: int = 8, time_range: str = "") -> dict[str, Any]:
    """Search news providers with an optional time range."""
    result = await _search(query, top_k, "deep_search_news")
    result["time_range"] = time_range
    return result

@mcp.tool()
async def fetch_source(url: str) -> dict[str, Any]:
    """Fetch a source through the configured search adapter."""
    return await _search(url, 1, "fetch_source")

app = mcp.streamable_http_app(stateless_http=True)

if __name__ == "__main__":
    mcp.run(transport="streamable-http", host="0.0.0.0", port=int(os.getenv("SEARCH_MCP_PORT", "8101")))
