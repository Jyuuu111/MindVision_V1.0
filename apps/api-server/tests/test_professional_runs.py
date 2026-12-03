"""Transaction regressions for the durable worker. No external model or network calls."""
import asyncio
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from sqlalchemy import create_engine, update
from sqlalchemy.orm import sessionmaker

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "services/orchestrator-service/app"))
sys.path.insert(0, str(ROOT / "apps/api-server"))
from app.db.models import AdminUser, AssistantConversation, AssistantTurn, Base, ProfessionalRun
from app.services import professional_runs as runs
from app.services import professional_publication as publications


class ProfessionalRunTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        engine = create_engine("sqlite:///" + (Path(temp.name) / "runs.db").as_posix())
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        self.session = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
        mock = patch.object(runs, "SessionLocal", self.session)
        mock.start()
        self.addCleanup(mock.stop)
        with self.session.begin() as db:
            for owner in ("alice", "bob"):
                db.add(AdminUser(id=owner, username=owner, password_hash="unused"))
            db.add(AssistantConversation(id="c", owner_id="alice"))
            db.add(AssistantTurn(id="t", conversation_id="c", request_id="msg", prompt="两份材料"))

    def submit(self, **kwargs):
        return runs.submit("alice", "request-1", "verification", "核查两份通知",
                           evidence_policy="provided_only", **kwargs)["run_id"]

    def expire(self, rid):
        with self.session.begin() as db:
            db.execute(update(ProfessionalRun).where(ProfessionalRun.id == rid)
                       .values(lease_until=datetime.utcnow() - timedelta(seconds=1)))

    def test_owner_and_idempotent_concurrent_submission(self):
        instruction = "仅用以下两份材料，逐项给管理人员写结论。"
        def send(_):
            return self.submit(conversation_id="c", turn_id="t", memory={"user_instruction": instruction})
        with ThreadPoolExecutor(4) as pool:
            ids = list(pool.map(send, range(4)))
        self.assertEqual(len(set(ids)), 1)
        self.assertEqual(runs.for_turns("bob", ["t"]), {})
        with self.session() as db:
            summary = runs.for_turns("alice", ["t"], db=db)["t"]
            self.assertNotIn("memory", summary)
            self.assertNotIn("sources", summary)
        self.assertNotIn("memory", runs.list_runs("alice")[0])
        self.assertEqual(runs.read("alice", ids[0])["memory"]["user_instruction"], instruction)
        with self.assertRaises(runs.RunConflict):
            runs.submit("alice", "request-1", "sentiment", "different", conversation_id="c", turn_id="t")
        with self.assertRaises(KeyError):
            runs.submit("bob", "foreign", "verification", "private", conversation_id="c", turn_id="t")
        for action in (runs.read, runs.resume, runs.pause):
            with self.assertRaises(KeyError):
                action("bob", ids[0])

    def test_local_recovery_fences_late_result_and_pauses_after_current(self):
        rid = self.submit(memory={"constraints": ["只用用户材料"]})
        lost = runs._claim()
        self.expire(rid)
        replacement = runs._claim()
        self.assertEqual(lost.key, replacement.key)
        self.assertNotEqual(lost.token, replacement.token)
        self.assertFalse(runs._commit(lost, result={"bad": True}))
        self.assertTrue(runs.pause("alice", rid)["pause_requested"])
        asyncio.run(runs.process(replacement))
        self.assertEqual(runs.read("alice", rid)["status"], "paused")
        self.assertIsNone(runs._claim())
        runs.resume("alice", rid)
        for _ in range(10):
            item = runs._claim()
            if item is None:
                break
            asyncio.run(runs.process(item))
        report = runs.read("alice", rid)
        self.assertEqual(report["status"], "completed")
        self.assertTrue(report["result"]["markdown"])
        self.assertEqual(report["steps"][0]["attempts"], 2)
        self.assertEqual([a["status"] for a in report["steps"][0]["attempt_log"]], ["interrupted", "completed"])
        self.assertEqual(report["memory"]["constraints"], ["只用用户材料"])

    def test_opted_in_preflight_approval_is_owner_bound_and_audited_once(self):
        config = {"require_human_review": True}
        rid = self.submit(memory=config)
        before = runs.read("alice", rid)
        self.assertEqual(before["confirmation_reason"], "initial_approval")
        self.assertTrue(all(step["attempts"] == 0 for step in before["steps"]))
        self.assertIsNone(runs._claim())
        with self.assertRaisesRegex(runs.RunConflict, "执行前审核"):
            runs.resume("alice", rid)
        with self.assertRaises(KeyError):
            runs.resume("bob", rid, confirm=True)
        runs.resume("alice", rid, confirm=True)
        after = runs.resume("alice", rid, confirm=True)
        approvals = after["steps"][0]["attempt_log"]
        self.assertEqual(len(approvals), 1)
        self.assertEqual(approvals[0]["approved_by"], "alice")
        self.assertTrue(approvals[0]["approved_at"])
        self.assertEqual(after["memory"], config)
        self.assertEqual(self.submit(memory=config), rid)
        self.assertEqual(runs._claim().key, "prepare")

    def test_report_reissue_preserves_old_version_and_does_not_repeat_members(self):
        rid = self.submit()
        while claim := runs._claim():
            asyncio.run(runs.process(claim))
        original = runs.read("alice", rid)["result"]
        with self.session.begin() as db:
            run = db.get(ProfessionalRun, rid)
            report = next(s for s in run.steps if s.key == "report")
            report.result = {**report.result, "markdown": "原交付正文"}
        with patch.object(publications, "SessionLocal", self.session):
            with self.assertRaises(KeyError):
                publications.refresh("bob", rid)
            first = publications.refresh("alice", rid)
            second = publications.refresh("alice", rid)
        self.assertEqual(first["result"], original)
        self.assertEqual(second["steps"], first["steps"])
        with self.session() as db:
            saved = db.query(publications.PreviousPublication).one()
            self.assertEqual(saved.result["markdown"], "原交付正文")
        self.assertIsNone(runs._claim())

    def test_evidence_handoff_survives_worker_replacement(self):
        rid = self.submit(memory={"pause_after_evidence": True})
        for key in ("prepare", "snapshot"):
            claim = runs._claim()
            self.assertEqual(claim.key, key)
            asyncio.run(runs.process(claim))
        at_handoff = runs.read("alice", rid)
        self.assertEqual(at_handoff["status"], "paused")
        self.assertFalse(at_handoff["requires_confirmation"])
        self.assertIsNone(runs._claim())
        snapshot = next(s for s in at_handoff["steps"] if s["key"] == "snapshot")
        runs.resume("alice", rid)
        with patch.object(runs, "WORKER_INSTANCE", "replacement"):
            while claim := runs._claim():
                asyncio.run(runs.process(claim))
        final = runs.read("alice", rid)
        self.assertEqual(final["status"], "completed")
        self.assertEqual(next(s for s in final["steps"] if s["key"] == "snapshot"), snapshot)
        last = next(s for s in final["steps"] if s["key"] == "report")
        self.assertEqual(last["attempt_log"][-1]["worker_instance"], "replacement")

    def test_reaper_records_last_heartbeat_separately_from_detection(self):
        rid = self.submit()
        lost = runs._claim()
        last_seen = datetime.utcnow() - timedelta(minutes=5)
        with self.session.begin() as db:
            row = db.get(ProfessionalRun, rid)
            row.lease_until = last_seen + runs.LEASE
            step = next(s for s in row.steps if s.key == lost.key)
            step.started_at = last_seen - timedelta(seconds=22)
            step.attempt_log = [{**step.attempt_log[-1], "started_at": runs._utc(step.started_at)}]
        replacement = runs._claim()
        step = next(s for s in runs.read("alice", rid)["steps"] if s["key"] == lost.key)
        expired = step["attempt_log"][0]
        self.assertEqual(expired["last_seen_at"], runs._utc(last_seen))
        self.assertEqual(expired["detected_at"], expired["finished_at"])
        self.assertGreater(expired["detected_at"], expired["last_seen_at"])
        self.assertFalse(runs._commit(lost, result={}))
        self.assertTrue(runs._commit(replacement, interrupted=True))
        step = next(s for s in runs.read("alice", rid)["steps"] if s["key"] == lost.key)
        self.assertNotIn("detected_at", step["attempt_log"][1])

    def test_stale_chat_worker_cannot_delegate_work_but_can_recover_existing_run_id(self):
        args = dict(conversation_id="c", turn_id="t", require_active_turn=True)
        with self.assertRaises(runs.RunConflict):
            self.submit(**args)
        with self.session.begin() as db:
            turn = db.get(AssistantTurn, "t")
            turn.status, turn.lease_until = "running", datetime.utcnow() + timedelta(minutes=1)
        rid = self.submit(**args)
        with self.session.begin() as db:
            db.get(AssistantTurn, "t").status = "interrupted"
        self.assertEqual(self.submit(**args), rid)

    def test_external_unknown_requires_confirmation_without_repeating_completed_steps(self):
        rid = self.submit(sources=[{"title": "通知", "excerpt": "服务时间为周三上午九点。"}])
        for name in ("prepare", "snapshot"):
            item = runs._claim()
            self.assertEqual(item.key, name)
            asyncio.run(runs.process(item))
        specialist = runs._claim()
        self.assertEqual(specialist.key, "fact_check")
        self.expire(rid)
        self.assertIsNone(runs._claim())
        self.assertTrue(runs.read("alice", rid)["requires_confirmation"])
        attempts = next(step["attempt_log"] for step in runs.read("alice", rid)["steps"] if step["key"] == specialist.key)
        self.assertIsNone(attempts[0]["model_calls"])
        self.assertGreater(attempts[0]["output_token_limit"], 0)
        with self.assertRaises(runs.RunConflict):
            runs.resume("alice", rid)
        runs.resume("alice", rid, confirm=True)
        retry = runs._claim()
        self.assertEqual(retry.key, specialist.key)
        self.assertEqual(retry.completed, specialist.completed)
        self.assertFalse(runs._commit(specialist, result={"invalid": True}))
        self.assertFalse(runs._renew(specialist))
        authorized = next(s for s in runs.read("alice", rid)["steps"] if s["key"] == retry.key)
        self.assertEqual(authorized["attempt_log"][0]["retry_authorized_by"], "alice")
        self.assertTrue(authorized["attempt_log"][0]["retry_authorized_at"])
