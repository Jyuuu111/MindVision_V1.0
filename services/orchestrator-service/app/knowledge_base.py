from __future__ import annotations

import hashlib
import math
import os
import re
import uuid
from dataclasses import dataclass
from typing import Any, Iterable

import requests
from openai import OpenAI
from provider_auth import resolve_api_key


TOKEN_RE = re.compile(r"[\w\u4e00-\u9fff]+", re.UNICODE)


@dataclass
class KnowledgeDocument:
    id: str
    title: str
    text: str
    source: str
    metadata: dict[str, Any]


class MindVisionKnowledgeBase:
    """Knowledge retriever backed by Qdrant vectors, with explicit local mode.

    Default backend is Qdrant. Set KNOWLEDGE_BASE_BACKEND=local only for
    offline development. Missing embedding/Qdrant configuration is surfaced in
    the context instead of silently pretending vector retrieval succeeded.
    """

    def __init__(
        self,
        contents: Iterable[dict[str, Any]] | None = None,
        risks: Iterable[dict[str, Any]] | None = None,
        reports: Iterable[dict[str, Any]] | None = None,
    ) -> None:
        self.documents = self._build_documents(contents or [], risks or [], reports or [])
        self.backend = os.getenv("KNOWLEDGE_BASE_BACKEND", "qdrant").lower()
        self.collection = os.getenv("QDRANT_COLLECTION", "mindvision_knowledge")
        self.qdrant_url = (os.getenv("QDRANT_URL") or "http://localhost:6333").rstrip("/")
        self.embedding_model = os.getenv("KNOWLEDGE_EMBEDDING_MODEL", "text-embedding-v3")
        self.embedding_dim = int(os.getenv("KNOWLEDGE_EMBEDDING_DIM", "1024"))
        self.embedding_api_key = os.getenv("KNOWLEDGE_EMBEDDING_API_KEY") or os.getenv("OPENAI_API_KEY") or os.getenv("QUERY_ENGINE_API_KEY")
        if not self.embedding_api_key:
            self.embedding_api_key, _ = resolve_api_key("KNOWLEDGE_EMBEDDING_API_KEY")
        if not self.embedding_api_key:
            self.embedding_api_key, _ = resolve_api_key("QUERY_ENGINE_API_KEY")
        self.embedding_base_url = os.getenv("KNOWLEDGE_EMBEDDING_BASE_URL") or os.getenv("OPENAI_BASE_URL") or os.getenv("QUERY_ENGINE_BASE_URL") or "https://dashscope.aliyuncs.com/compatible-mode/v1"
        self._synced = False

    def search(self, query: str, top_k: int = 5) -> list[dict[str, Any]]:
        if self.backend == "local":
            return self._local_search(query, top_k)
        return self._qdrant_search(query, top_k)

    def as_context(self, query: str, top_k: int = 5) -> str:
        matches = self.search(query, top_k=top_k)
        if not matches:
            if self.backend == "qdrant" and not self.embedding_api_key:
                return (
                    "知识库状态：config_required。Qdrant 向量检索需要配置 "
                    "KNOWLEDGE_EMBEDDING_API_KEY 或 OPENAI_API_KEY 或 QUERY_ENGINE_API_KEY。"
                )
            return "知识库暂无可匹配内容。"

        lines = [f"知识库后端：{self.backend}"]
        for item in matches:
            lines.append(
                f"[{item['source']}] {item['title']} score={item['score']}\n"
                f"{item['snippet']}"
            )
        return "\n\n".join(lines)

    def _qdrant_search(self, query: str, top_k: int) -> list[dict[str, Any]]:
        if not self.embedding_api_key:
            return []
        try:
            self._ensure_collection()
            self._sync_documents()
            vector = self._embed_text(query)
            response = requests.post(
                f"{self.qdrant_url}/collections/{self.collection}/points/search",
                json={"vector": vector, "limit": top_k, "with_payload": True},
                timeout=float(os.getenv("QDRANT_TIMEOUT", "20")),
            )
            response.raise_for_status()
            results = response.json().get("result", [])
        except Exception as exc:
            return [
                {
                    "id": "qdrant_error",
                    "title": "Qdrant 向量知识库检索失败",
                    "source": "knowledge_base",
                    "score": 0,
                    "snippet": str(exc),
                    "metadata": {"status": "error"},
                }
            ]

        matches: list[dict[str, Any]] = []
        for point in results:
            payload = point.get("payload") or {}
            matches.append(
                {
                    "id": str(point.get("id") or payload.get("id")),
                    "title": str(payload.get("title") or "未命名知识片段"),
                    "source": str(payload.get("source") or "qdrant"),
                    "score": round(float(point.get("score") or 0), 4),
                    "snippet": str(payload.get("text") or "")[:360],
                    "metadata": payload.get("metadata") or {},
                }
            )
        return matches

    def _ensure_collection(self) -> None:
        response = requests.get(f"{self.qdrant_url}/collections/{self.collection}", timeout=float(os.getenv("QDRANT_TIMEOUT", "20")))
        if response.status_code == 200:
            return
        create_response = requests.put(
            f"{self.qdrant_url}/collections/{self.collection}",
            json={"vectors": {"size": self.embedding_dim, "distance": "Cosine"}},
            timeout=float(os.getenv("QDRANT_TIMEOUT", "20")),
        )
        create_response.raise_for_status()

    def _sync_documents(self) -> None:
        if self._synced or not self.documents:
            return
        points = []
        for document in self.documents:
            text = f"{document.title}\n{document.text}".strip()
            if not text:
                continue
            points.append(
                {
                    "id": str(uuid.uuid5(uuid.NAMESPACE_URL, f"{document.source}:{document.id}")),
                    "vector": self._embed_text(text[:8000]),
                    "payload": {
                        "id": document.id,
                        "title": document.title,
                        "text": document.text,
                        "source": document.source,
                        "metadata": document.metadata,
                        "content_hash": hashlib.sha256(text.encode("utf-8")).hexdigest(),
                    },
                }
            )
        if not points:
            self._synced = True
            return
        response = requests.put(
            f"{self.qdrant_url}/collections/{self.collection}/points?wait=true",
            json={"points": points},
            timeout=float(os.getenv("QDRANT_TIMEOUT", "60")),
        )
        response.raise_for_status()
        self._synced = True

    def _embed_text(self, text: str) -> list[float]:
        client = OpenAI(api_key=self.embedding_api_key, base_url=self.embedding_base_url)
        response = client.embeddings.create(model=self.embedding_model, input=text or " ")
        return list(response.data[0].embedding)

    def _local_search(self, query: str, top_k: int = 5) -> list[dict[str, Any]]:
        query_tokens = self._tokens(query)
        if not query_tokens:
            return []

        scored: list[tuple[float, KnowledgeDocument]] = []
        for document in self.documents:
            score = self._score(query_tokens, self._tokens(document.title + "\n" + document.text))
            if score > 0:
                scored.append((score, document))

        scored.sort(key=lambda item: item[0], reverse=True)
        return [
            {
                "id": doc.id,
                "title": doc.title,
                "source": doc.source,
                "score": round(score, 4),
                "snippet": self._snippet(doc.text, query_tokens),
                "metadata": doc.metadata,
            }
            for score, doc in scored[:top_k]
        ]

    @staticmethod
    def _build_documents(
        contents: Iterable[dict[str, Any]],
        risks: Iterable[dict[str, Any]],
        reports: Iterable[dict[str, Any]],
    ) -> list[KnowledgeDocument]:
        docs: list[KnowledgeDocument] = []
        for item in contents:
            title = str(item.get("title") or item.get("id") or "未命名内容")
            text = str(item.get("text") or item.get("text_preview") or "")
            docs.append(
                KnowledgeDocument(
                    id=str(item.get("id") or title),
                    title=title,
                    text=text,
                    source="content_item",
                    metadata={
                        "platform": item.get("platform"),
                        "source_url": item.get("source_url"),
                        "risk_status": item.get("risk_status"),
                        "knowledge_base_id": item.get("knowledge_base_id"),
                        "knowledge_base_slug": item.get("knowledge_base_slug"),
                    },
                )
            )
        for risk in risks:
            evidence = risk.get("evidence") or []
            evidence_text = "\n".join(str(item) for item in evidence)
            docs.append(
                KnowledgeDocument(
                    id=str(risk.get("id") or risk.get("content_id")),
                    title=f"风险分析 {risk.get('risk_level')} score={risk.get('risk_score')}",
                    text=" ".join([str(risk.get("model_explanation") or ""), str(risk.get("suggested_action") or ""), evidence_text]),
                    source="risk_analysis",
                    metadata={"content_id": risk.get("content_id"), "risk_level": risk.get("risk_level"), "risk_score": risk.get("risk_score"), "risk_types": risk.get("risk_types")},
                )
            )
        for report in reports:
            docs.append(
                KnowledgeDocument(
                    id=str(report.get("id") or report.get("title")),
                    title=str(report.get("title") or "未命名报告"),
                    text=str(report.get("markdown") or report.get("html") or ""),
                    source="report",
                    metadata={"content_id": report.get("content_id"), "risk_id": report.get("risk_id")},
                )
            )
        return docs

    @staticmethod
    def _tokens(text: str) -> list[str]:
        return [token.lower() for token in TOKEN_RE.findall(text or "") if token.strip()]

    @staticmethod
    def _score(query_tokens: list[str], doc_tokens: list[str]) -> float:
        if not query_tokens or not doc_tokens:
            return 0.0
        query_set = set(query_tokens)
        doc_set = set(doc_tokens)
        overlap = len(query_set & doc_set)
        if overlap == 0:
            return 0.0
        return overlap / math.sqrt(len(query_set) * len(doc_set))

    @staticmethod
    def _snippet(text: str, query_tokens: list[str], limit: int = 240) -> str:
        cleaned = " ".join((text or "").split())
        if len(cleaned) <= limit:
            return cleaned
        lowered = cleaned.lower()
        positions = [lowered.find(token) for token in query_tokens if lowered.find(token) >= 0]
        start = max(0, min(positions) - 60) if positions else 0
        return cleaned[start : start + limit].strip() + "..."


LocalKnowledgeBase = MindVisionKnowledgeBase


def build_knowledge_tool(kb: MindVisionKnowledgeBase):
    def retrieve(query: str) -> str:
        return kb.as_context(query, top_k=5)

    try:
        from langchain_core.tools import tool
    except Exception:
        return retrieve

    @tool("mindvision_knowledge_retriever")
    def mindvision_knowledge_retriever(query: str) -> str:
        """Retrieve similar MindVision content, risk analyses and reports."""
        return retrieve(query)

    return mindvision_knowledge_retriever

