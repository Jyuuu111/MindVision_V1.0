from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field


class RetrievalUnavailable(RuntimeError):
    """Raised when a configured production retrieval dependency is absent."""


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
        api_key = os.getenv("KNOWLEDGE_EMBEDDING_API_KEY") or os.getenv("OPENAI_API_KEY")
        # Explicit opt-in fallback for the local integration environment. The
        # production contract remains user-provided embedding credentials; the
        # file path is never inferred unless the deployment sets it.
        key_file = os.getenv("MINDVISION_EMBEDDING_KEY_FILE", "").strip()
        if not api_key and key_file:
            try:
                api_key = next(
                    line.strip()
                    for line in Path(key_file).read_text(encoding="utf-8").splitlines()
                    if line.strip() and not line.lstrip().startswith("anspire")
                )
            except (OSError, StopIteration):
                api_key = ""
        if not api_key:
            raise RetrievalUnavailable("embedding API key is not configured")
        client = AsyncOpenAI(
            api_key=api_key,
            base_url=os.getenv("KNOWLEDGE_EMBEDDING_BASE_URL", "https://api.openai.com/v1"),
        )
        result = await client.embeddings.create(model=self.embedding_model, input=text)
        return list(result.data[0].embedding)

    @staticmethod
    def _sparse_query(query: str, models):
        return models.Document(text=query, model="Qdrant/bm25")

    async def hybrid_search(self, query: str, *, limit: int = 8, candidate_limit: int = 30) -> list[Evidence]:
        client = await self._client()
        _, models = self._deps()
        dense = await self._dense_vector(query)
        # The V2 collection is normally created with named ``dense`` and
        # ``sparse`` vectors.  Older local knowledge collections were created
        # with a single unnamed dense vector, so detect that schema and query
        # it compatibly instead of sending invalid vector names to Qdrant.
        collection_info = await client.get_collection(collection_name=self.collection)
        params = getattr(getattr(getattr(collection_info, "config", None), "params", None), "vectors", None)
        sparse_params = getattr(getattr(getattr(collection_info, "config", None), "params", None), "sparse_vectors", None)
        if isinstance(params, dict):
            has_named_dense = "dense" in params
        else:
            has_named_dense = False

        if has_named_dense and sparse_params:
            response = await client.query_points(
                collection_name=self.collection,
                prefetch=[
                    models.Prefetch(query=dense, using="dense", limit=candidate_limit),
                    models.Prefetch(query=self._sparse_query(query, models), using="sparse", limit=candidate_limit),
                ],
                query=models.RrfQuery(rrf=models.Rrf()),
                limit=limit,
                with_payload=True,
            )
            retrieval_mode = "qdrant_dense_sparse_rrf"
        elif has_named_dense:
            response = await client.query_points(
                collection_name=self.collection,
                query=dense,
                using="dense",
                limit=limit,
                with_payload=True,
            )
            retrieval_mode = "qdrant_dense_named"
        else:
            # Compatibility path for the existing unnamed-vector collection.
            response = await client.query_points(
                collection_name=self.collection,
                query=dense,
                limit=limit,
                with_payload=True,
            )
            retrieval_mode = "qdrant_dense_legacy"
        points = getattr(response, "points", response)
        evidence: list[Evidence] = []
        for rank, point in enumerate(points, 1):
            payload = getattr(point, "payload", None) or {}
            metadata = dict(payload.get("metadata") or {})
            metadata.setdefault("retrieval_mode", retrieval_mode)
            evidence.append(Evidence(
                document_id=str(payload.get("document_id") or payload.get("id") or getattr(point, "id", "")),
                chunk_id=str(payload.get("chunk_id") or ""),
                text=str(payload.get("text") or payload.get("snippet") or ""),
                source=str(payload.get("source") or payload.get("source_url") or ""),
                score=float(getattr(point, "score", 0.0) or 0.0),
                rank=rank, retrieval_stage=retrieval_mode, metadata=metadata,
            ))
        return await self._rerank(query, evidence)

    async def _rerank(self, query: str, evidence: list[Evidence]) -> list[Evidence]:
        model_name = os.getenv("RERANKER_MODEL")
        if not evidence or not model_name:
            return evidence
        try:
            from FlagEmbedding import FlagReranker
        except ImportError as exc:
            raise RetrievalUnavailable("RERANKER_MODEL is set but FlagEmbedding is not installed") from exc
        if self._reranker is None:
            self._reranker = FlagReranker(model_name, use_fp16=False)
        scores = await asyncio.to_thread(self._reranker.compute_score, [[query, item.text] for item in evidence])
        ranked = sorted(zip(scores, evidence), key=lambda pair: float(pair[0]), reverse=True)
        return [item.model_copy(update={"score": float(score), "rank": index, "retrieval_stage": "bge_reranker"}) for index, (score, item) in enumerate(ranked, 1)]

    async def close(self) -> None:
        if self._qdrant is not None:
            await self._qdrant.close()
