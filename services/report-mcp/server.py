"""MindVision Report MCP server with idempotent filesystem-backed exports."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from uuid import uuid4

from mcp.server.fastmcp import FastMCP

mcp = FastMCP("MindVision Report")
ROOT = Path(__file__).resolve().parents[2]
REPORT_DIR = Path(os.getenv("REPORT_MCP_DIR", str(ROOT / "data" / "mcp-reports")))


def _path(report_id: str) -> Path:
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    return REPORT_DIR / f"{report_id}.json"


@mcp.tool()
async def save_report(run_id: str, report: dict, idempotency_key: str = "") -> dict:
    """Persist one report; the idempotency key prevents duplicate side effects."""
    key = idempotency_key or f"{run_id}:save_report"
    report_id = "report_" + hashlib.sha256(key.encode()).hexdigest()[:20]
    path = _path(report_id)
    if path.exists():
        return {"report_id": report_id, "status": "already_exists", "path": str(path)}
    path.write_text(json.dumps({"run_id": run_id, "report": report}, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"report_id": report_id, "status": "saved", "path": str(path)}


@mcp.tool()
async def get_report(report_id: str) -> dict:
    """Load a previously saved report."""
    path = _path(report_id)
    if not path.exists():
        raise ValueError(f"report not found: {report_id}")
    return json.loads(path.read_text(encoding="utf-8"))


@mcp.tool()
async def export_report(report_id: str, format: str = "json") -> dict:
    """Export an existing report as JSON or Markdown."""
    if format not in {"json", "markdown"}:
        raise ValueError("format must be json or markdown")
    report = await get_report(report_id)
    if format == "json":
        return {"report_id": report_id, "format": format, "content": json.dumps(report, ensure_ascii=False)}
    body = report.get("report", {})
    return {"report_id": report_id, "format": format, "content": body.get("markdown") or body.get("content") or str(body)}


if __name__ == "__main__":
    mcp.run(transport="streamable-http", host="0.0.0.0", port=int(os.getenv("REPORT_MCP_PORT", "8103")))
