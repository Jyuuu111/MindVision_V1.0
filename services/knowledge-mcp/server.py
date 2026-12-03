"""MindVision Knowledge MCP server backed by Qdrant hybrid retrieval."""

from __future__ import annotations

import os

from mcp.server.fastmcp import FastMCP

from retrieval.hybrid_service import RetrievalService

mcp = FastMCP("MindVision Knowledge")
retrieval = RetrievalService()


@mcp.tool()
async def hybrid_search(query: str, top_k: int = 8) -> list[dict]:
    """Retrieve grounded evidence with Qdrant dense+sparse RRF and optional reranking."""
    return [item.model_dump() for item in await retrieval.hybrid_search(query, limit=top_k)]


@mcp.tool()
async def get_document(document_id: str) -> dict:
    """Fetch a document payload by ID from the configured Qdrant collection."""
    client = await retrieval._client()
    points = await client.retrieve(collection_name=retrieval.collection, ids=[document_id], with_payload=True)
    if not points:
        raise ValueError(f"document not found: {document_id}")
    point = points[0]
    return {"id": str(point.id), "payload": point.payload or {}}


@mcp.tool()
async def get_evidence(chunk_ids: list[str]) -> list[dict]:
    """Fetch multiple evidence chunks by point ID."""
    client = await retrieval._client()
    points = await client.retrieve(collection_name=retrieval.collection, ids=chunk_ids, with_payload=True)
    return [{"id": str(point.id), **(point.payload or {})} for point in points]


if __name__ == "__main__":
    mcp.run(transport="streamable-http", host="0.0.0.0", port=int(os.getenv("KNOWLEDGE_MCP_PORT", "8102")))
