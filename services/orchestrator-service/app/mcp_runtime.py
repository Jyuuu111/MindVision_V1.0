"""Official MCP SDK 2.x client adapter used by the V2 runtime."""
from __future__ import annotations

import asyncio
import json
import time
from typing import Any, Awaitable, Callable


class MCPToolRuntime:
    """Call Streamable HTTP MCP servers with bounded latency.

    ``servers`` maps logical names (for example ``search``) to MCP endpoint
    URLs.  The adapter also accepts an in-process MCP server object, which is
    useful for deterministic tests and does not open a network connection.
    """

    async def discover(self, server: Any) -> list[str]:
        from mcp import Client

        async with Client(server, read_timeout_seconds=10) as client:
            result = await client.list_tools()
            return [str(item.name) for item in result.tools]

    async def call(self, server: Any, tool: str, arguments: dict[str, Any], timeout_seconds: float = 20.0) -> dict[str, Any]:
        from mcp import Client

        started = time.perf_counter()
        async with Client(server, read_timeout_seconds=timeout_seconds) as client:
            result = await asyncio.wait_for(client.call_tool(tool, arguments), timeout=timeout_seconds)
        content: list[Any] = []
        for item in getattr(result, "content", []) or []:
            content.append(getattr(item, "text", item))
        structured = getattr(result, "structuredContent", None)
        is_error = bool(getattr(result, "isError", False))
        error_message = ""

        # Some MCP servers return a normal tool result containing a structured
        # configuration/error status instead of setting the SDK isError flag.
        # Treat those responses as failures so a missing provider or a failed
        # retrieval can never become a false completed run.
        values: list[Any] = []
        if structured is not None:
            values.append(structured)
        for item in content:
            if isinstance(item, str):
                try:
                    values.append(json.loads(item))
                except (TypeError, ValueError):
                    values.append(item)
            else:
                values.append(item)

        def inspect(value: Any) -> None:
            nonlocal is_error, error_message
            if isinstance(value, dict):
                status = str(value.get("status") or "").lower()
                message = str(value.get("error") or "").strip()
                if status in {"config_required", "failed", "error", "unavailable", "dependency_missing"} or message:
                    is_error = True
                    error_message = error_message or message or f"MCP tool returned status={status}"
            elif isinstance(value, str) and value.lower().startswith("error executing tool"):
                is_error = True
                error_message = error_message or value

        for value in values:
            inspect(value)
        return {
            "tool": tool,
            "content": content,
            "structured_content": structured,
            "is_error": is_error,
            "error": error_message or None,
            "latency_ms": round((time.perf_counter() - started) * 1000, 3),
        }

    async def call_for_route(
        self,
        servers: dict[str, Any],
        required_tools: list[str],
        payload: dict[str, Any],
        timeout_seconds: float = 20.0,
        event_callback: Callable[[str, dict[str, Any], str], Awaitable[None]] | None = None,
        attempt: int = 1,
    ) -> list[dict[str, Any]]:
        tool_server = {
            "web_search": "search",
            "search_news": "search",
            "fetch_source": "search",
            "hybrid_search": "knowledge",
            "get_document": "knowledge",
            "get_evidence": "knowledge",
            "save_report": "report",
            "get_report": "report",
            "export_report": "report",
        }
        arguments = dict(payload.get("tool_arguments") or {})
        arguments.setdefault("query", payload.get("query", ""))
        results: list[dict[str, Any]] = []
        for tool in required_tools:
            server_name = tool_server.get(tool, "")
            server = servers.get(server_name)
            if not server:
                raise RuntimeError(f"MCP server is not configured for tool {tool}: {server_name or 'unknown'}")
            if tool == "save_report":
                call_args = {
                    "run_id": payload.get("run_id"),
                    "report": payload.get("report") or {},
                    "idempotency_key": payload.get("idempotency_key") or "",
                }
            elif tool in {"web_search", "search_news", "hybrid_search"}:
                call_args = {
                    "query": payload.get("query", ""),
                    "top_k": int(payload.get("top_k") or arguments.get("top_k") or 8),
                }
                if tool == "search_news":
                    call_args["time_range"] = payload.get("time_range") or arguments.get("time_range") or ""
            else:
                call_args = dict(arguments)
            if event_callback:
                await event_callback(
                    "tool.started",
                    {"tool": tool, "server": server_name, "attempt": attempt},
                    f"mcp:{tool}",
                )
            try:
                result = await self.call(server, tool, call_args, timeout_seconds)
            except Exception as exc:
                if event_callback:
                    await event_callback(
                        "tool.finished",
                        {
                            "tool": tool,
                            "server": server_name,
                            "attempt": attempt,
                            "status": "failed",
                            "latency_ms": None,
                            "error": str(exc),
                            "source_count": 0,
                        },
                        f"mcp:{tool}",
                    )
                raise
            result["server"] = server_name
            result["attempt"] = attempt
            status = "failed" if result.get("is_error") else "succeeded"
            if event_callback:
                await event_callback(
                    "tool.finished",
                    {
                        "tool": tool,
                        "server": server_name,
                        "attempt": attempt,
                        "status": status,
                        "latency_ms": result.get("latency_ms"),
                        "error": result.get("error"),
                        "source_count": _source_count(result),
                    },
                    f"mcp:{tool}",
                )
            results.append(result)
        return results


def _source_count(value: Any) -> int:
    """Count distinct URL-like values without exposing tool content in events."""
    urls: set[str] = set()

    def walk(item: Any) -> None:
        if isinstance(item, dict):
            for key in ("url", "source_url", "link"):
                candidate = item.get(key)
                if candidate:
                    urls.add(str(candidate))
            for nested in item.values():
                if isinstance(nested, (dict, list)):
                    walk(nested)
        elif isinstance(item, list):
            for nested in item:
                walk(nested)

    walk(value.get("structured_content") if isinstance(value, dict) else value)
    if isinstance(value, dict):
        for item in value.get("content") or []:
            if isinstance(item, str):
                try:
                    walk(json.loads(item))
                except (TypeError, ValueError):
                    continue
            else:
                walk(item)
    return len(urls)
