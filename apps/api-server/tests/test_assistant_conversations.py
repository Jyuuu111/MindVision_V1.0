"""Conversation ownership, work receipts and recovery against an isolated database."""
import hashlib
import secrets
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, update
from sqlalchemy.orm import sessionmaker

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.api import assistant_routes as routes
from app.db.models import AdminUser, AssistantTurn, Base, LoginSession


class ConversationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        database = (Path(self.temp.name) / "test.db").as_posix()
        self.engine = create_engine("sqlite:///" + database, connect_args={"check_same_thread": False})
        Base.metadata.create_all(self.engine)
        self.session = sessionmaker(bind=self.engine, expire_on_commit=False)
        self.patch = patch.object(routes, "SessionLocal", self.session)
        self.patch.start()
        app = FastAPI()
        app.include_router(routes.router)

        def get_db():
            with self.session() as db:
                yield db

        app.dependency_overrides[routes.get_db] = get_db
        self.client = TestClient(app)
        self.path = "/assistant/conversations"
        self.alice = self.add_user("alice")
        self.bob = self.add_user("bob")
        self.cid = self.client.post(self.path, headers=self.alice, json={}).json()["id"]
        self.url = self.path + "/" + self.cid

    def add_user(self, name):
        token = secrets.token_hex(32)
        with self.session.begin() as db:
            user = AdminUser(username=name, password_hash="unused")
            db.add(user)
            db.flush()
            db.add(LoginSession(token_hash=hashlib.sha256(token.encode()).hexdigest(), user_id=user.id,
                                expires_at=datetime.utcnow() + timedelta(days=1)))
        return {"Authorization": "Bearer " + token}

    def tearDown(self):
        self.client.close()
        self.patch.stop()
        self.engine.dispose()
        self.temp.cleanup()

    def post(self, text, request_id="first", user=None):
        return self.client.post(self.url + "/messages", headers=user or self.alice, json={"text": text, "request_id": request_id})

    def test_private_conversation_and_report(self):
        self.assertEqual(self.client.get(self.url).status_code, 401)
        self.assertEqual(self.client.get(self.path, headers=self.bob).json()["items"], [])
        self.assertEqual(self.client.get(self.url, headers=self.bob).status_code, 404)
        self.assertEqual(self.post("test", user=self.bob).status_code, 404)
        tid = self.post("请生成报告").json()["messages"][-1]["id"]
        self.assertEqual(routes.claim(), tid)
        routes.finish(tid, {"content": "已完成", "report_title": "事件分析", "report_markdown": "# 内容 [2]",
                            "sources": [{"title": "其他材料"}, {"title": "原帖", "url": "https://example.org/post"}]})
        url = self.url + "/reports/" + tid
        report = self.client.get(url, headers=self.alice)
        self.assertIn("# 内容 [2]", report.text)
        self.assertIn("[2] 原帖 https://example.org/post", report.text)
        self.assertNotIn("其他材料", report.text)
        self.assertIn("attachment", report.headers["content-disposition"])
        self.assertEqual(self.client.get(url, headers=self.bob).status_code, 404)
        self.assertNotIn("# 内容", self.client.get(self.url, headers=self.alice).text)

    def test_idempotent_requests_and_history(self):
        first = self.post("分析材料")
        self.assertEqual(first.status_code, 202)
        tid = first.json()["messages"][-1]["id"]
        self.assertEqual(self.post("分析材料").json()["messages"][-1]["id"], tid)
        self.assertEqual(self.post("改写原消息").status_code, 409)
        self.assertEqual(self.post("另一条", "second").status_code, 409)
        self.assertEqual(routes.claim(), tid)
        self.assertIsNone(routes.claim())
        routes.record_action(tid, {"id": "a1", "label": "检索", "status": "running"})
        routes.record_action(tid, {"id": "a1", "label": "检索", "status": "completed", "summary": "取得原文"})
        routes.finish(tid, {"content": "第一轮结果", "sources": [{"title": "原文", "url": "https://example.org/"}]})
        self.assertEqual(len(self.post("分析材料").json()["messages"]), 2)
        next_tid = self.post("继续", "second").json()["messages"][-1]["id"]
        prompt, history = routes.get_context(next_tid)
        self.assertEqual(prompt, "继续")
        self.assertEqual([m["content"] for m in history], ["分析材料", "第一轮结果"])
        self.assertEqual(len(history[-1]["actions"]), 1)
        self.assertEqual(history[-1]["sources"][0]["title"], "原文")

    def test_interrupted_turn_retains_receipts_without_replay(self):
        tid = self.post("补采").json()["messages"][-1]["id"]
        self.assertEqual(routes.claim(), tid)
        routes.record_action(tid, {"id": "a1", "label": "检索", "status": "running"})
        with self.session.begin() as db:
            db.execute(update(AssistantTurn).where(AssistantTurn.id == tid).values(lease_until=datetime.utcnow() - timedelta(seconds=10)))
        self.assertIsNone(routes.claim())
        out = self.client.get(self.url, headers=self.alice).json()["messages"][-1]
        self.assertEqual(out["status"], "interrupted")
        self.assertEqual(out["actions"][0]["status"], "interrupted")
        self.assertEqual(self.post("继续", "second").status_code, 202)


if __name__ == "__main__":
    unittest.main()

