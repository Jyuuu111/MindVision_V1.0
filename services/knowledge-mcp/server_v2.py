"""Knowledge MCP service using MCP SDK 2.x and Qdrant hybrid retrieval."""
from __future__ import annotations
import os
import sys
from pathlib import Path
from mcp.server import MCPServer

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "services" / "orchestrator-service" / "app"))
from retrieval.hybrid_service import RetrievalService  # noqa: E402

mcp = MCPServer("MindVision Knowledge")
retrieval = RetrievalService()

@mcp.tool()
async def hybrid_search(query: str, top_k: int = 8) -> list[dict]:
    """Retrieve grounded evidence with Qdrant dense+sparse RRF and reranking."""
    return [item.model_dump() for item in await retrieval.hybrid_search(query, limit=top_k)]

@mcp.tool()
async def get_document(document_id: str) -> dict:
    """Fetch a document payload by ID from Qdrant."""
    points = await (await retrieval._client()).retrieve(collection_name=retrieval.collection, ids=[document_id], with_payload=True)
    if not points:
        raise ValueError(f"document not found: {document_id}")
    return {"id": str(points[0].id), "payload": points[0].payload or {}}

@mcp.tool()
async def get_evidence(chunk_ids: list[str]) -> list[dict]:
    """Fetch multiple evidence chunks by point ID."""
    points = await (await retrieval._client()).retrieve(collection_name=retrieval.collection, ids=chunk_ids, with_payload=True)
    return [{"id": str(point.id), **(point.payload or {})} for point in points]

app = mcp.streamable_http_app(stateless_http=True)

if __name__ == "__main__":
    mcp.run(transport="streamable-http", host="0.0.0.0", port=int(os.getenv("KNOWLEDGE_MCP_PORT", "8102")))
