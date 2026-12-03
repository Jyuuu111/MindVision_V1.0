import unittest
from datetime import datetime
from unittest.mock import AsyncMock, patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.db.models import Base, KnowledgeBaseCollection, KnowledgeDocumentRecord
from app.services import assistant_tools as tools


class EvidenceToolsTest(unittest.TestCase):
    def test_search_receipt_preserves_actual_urls_and_ignores_duplicate_results(self):
        rows = [
            {"title": "原始公告", "url": "https://example.org/notice", "content": "原文摘要"},
            {"title": "重复", "url": "https://example.org/notice"},
            {"title": "无效链接", "url": "javascript:alert(1)"},
            {"title": "含认证信息", "url": "https://user:pass@example.org/a"},
        ]
        refs = tools._sources({"structured_content": {"results": rows}}, True)
        self.assertEqual([(r["title"], r["url"], r["excerpt"]) for r in refs],
                         [("原始公告", "https://example.org/notice", "原文摘要")])

    def test_stored_text_fallback_uses_enabled_collections_and_literal_terms(self):
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        sessions = sessionmaker(bind=engine)
        with sessions.begin() as db:
            for enabled in (0, 1):
                base = KnowledgeBaseCollection(slug=str(enabled), name=str(enabled), enabled=enabled)
                db.add(base)
                db.flush()
                db.add(KnowledgeDocumentRecord(collection_id=base.id, title=f"公告{enabled}", filename="a",
                                                text="开放率 80% 。", created_at=datetime.utcnow()))
        with patch.object(tools, "SessionLocal", sessions):
            self.assertEqual([s["title"] for s in tools._stored_documents("80%")], ["公告1"])
            self.assertEqual(tools._stored_documents("90%"), [])


class ReceiptErrorsTest(unittest.IsolatedAsyncioTestCase):
    async def test_upstream_failure_does_not_become_an_empty_success(self):
        with patch.object(tools.MCPToolRuntime, "call", AsyncMock(return_value={"is_error": True, "error": "private detail"})):
            receipt = await tools.execute_tool("web_search", {"query": "图书馆"}, "turn")
        self.assertFalse(receipt["ok"])
        self.assertNotIn("private detail", receipt["summary"])
