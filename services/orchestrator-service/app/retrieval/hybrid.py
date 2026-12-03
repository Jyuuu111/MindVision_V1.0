from __future__ import annotations

import asyncio
import os
from typing import Any

from pydantic import BaseModel, Field


class RetrievalUnavailable(RuntimeError):
    """Raised when the configured production retrieval dependency is absent."""


class Evidence(BaseModel):
    document_id: str
    chunk_id: str = ""
    text: str
    source: str = ""
    score: float = 0.0
    rank: int = 0
    retrieval_stage: str
    metadata: dict[str, Any] = Field(default_factory=dict)


class RetrievalService:
    """Qdrant-native dense+sparse RRF retrieval with optional cross-encoder rerank."""

    def __init__(self, *, url: str | None = None, collection: str | None = None, embedding_model: str | None = None):
        self.url = url or os.getenv("QDRANT_URL", "http://localhost:6333")
        self.collection = collection or os.getenv("QDRANT_COLLECTION", "mindvision_knowledge")
        self.embedding_model = embedding_model or os.getenv("KNOWLEDGE_EMBEDDING_MODEL", "text-embedding-3-small")
        self._qdrant = None
        self._reranker = None

    def _deps(self):
        try:
            from qdrant_client import AsyncQdrantClient, models
        except ImportError as exc:
            raise RetrievalUnavailable("install qdrant-client to use Qdrant hybrid retrieval") from exc
        return AsyncQdrantClient, models

    async def _client(self):
        if self._qdrant is None:
            client_cls, _ = self._deps()
            self._qdrant = client_cls(url=self.url, timeout=float(os.getenv("QDRANT_TIMEOUT", "20")))
        return self._qdrant

    async def _dense_vector(self, text: str) -> list[float]:
        try:
            from openai import AsyncOpenAI
        except ImportError as exc:
            raise RetrievalUnavailable("install openai to generate dense query vectors") from exc
        client = AsyncOpenAI(
            api_key=os.getenv("KNOWLEDGE_EMBEDDING_API_KEY") or os.getenv("OPENAI_API_KEY"),
            base_url=os.getenv("KNOWLEDGE_EMBEDDING_BASE_URL", "https://api.openai.com/v1"),
        )
        result = await client.embeddings.create(model=self.embedding_model, input=text)
        return list(result.data[0].embedding)

    @staticmethod
    def _sparse_query(query: str, models):
        return models.Document(text=query, model="Qdrant/bm25")
