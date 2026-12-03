"""Real receipts, missing receipts and old budget records have different meanings."""
import os
import unittest
from datetime import datetime
from types import SimpleNamespace as Obj
from unittest.mock import patch

from app.services import run_operations as ops


def measured(conn, usage):
    with ops.capture() as trace:
        with ops.model_request(conn) as receipt:
            ops.model_response(receipt, Obj(usage=usage))
    return trace


class OperationsTests(unittest.TestCase):
    def test_cached_pricing_and_local_cost(self):
        conn = Obj(url="https://example.test/v1", model="test", is_local=False)
        usage = Obj(prompt_tokens=100, completion_tokens=20, prompt_tokens_details=Obj(cached_tokens=30))
        with patch.dict(os.environ, {"MINDVISION_MODEL_TARIFFS_CNY":
                '{"example.test/test":{"input":2,"output":6,"cached_input":0.5}}'}):
            self.assertAlmostEqual(measured(conn, usage)[0]["estimated_api_cny"], 0.000275)
            self.assertIsNone(measured(conn, None)[0]["estimated_api_cny"])
        conn.is_local = True
        self.assertEqual(measured(conn, None)[0]["estimated_api_cny"], 0)

    def test_retry_preserves_known_and_unknown_usage(self):
        base = {"attempt": 1, "started_at": "2026-12-02T01:00:00Z", "finished_at": "2026-12-02T01:00:01Z"}
        attempts = [dict(base, status="interrupted", output_token_limit=1400, model_calls=None),
                    dict(base, attempt=2, status="completed", model_receipts=[
                        {"model": "local", "local": True, "response_received": True,
                         "input_tokens": 55, "output_tokens": 8, "estimated_api_cny": 0}])]
        step = Obj(key="fact_check", label="事实核查", status="completed", attempts=2, attempt_log=attempts, result={})
        run = Obj(created_at=datetime(2026, 12, 2, 1), status="queued", steps=[step])
        obj = ops.summarize(run)
        self.assertEqual(obj["active_ms"], 1000)
        self.assertEqual(obj["unobserved_ms"], 1000)
        self.assertEqual(len(obj["incidents"]), 1)
        self.assertEqual(obj["usage"]["unknown_attempts"], 1)
        self.assertEqual(obj["usage"]["output_tokens"], 8)
        self.assertFalse(obj["delivered"])

    def test_legacy_budget_is_not_provider_usage(self):
        step = Obj(key="fact_check", label="事实核查", attempts=1, status="completed", result={},
                   attempt_log=[{"attempt": 1, "model_calls": 1, "output_token_charge": 1400}])
        run = Obj(created_at=datetime.utcnow(), status="paused", steps=[step])
        usage = ops.summarize(run)["usage"]
        self.assertEqual((usage["unpriced_calls"], usage["unmetered_responses"], usage["output_tokens"]), (1, 1, 0))

    def test_pending_response_becomes_unknown_only_at_loss_detection(self):
        entry = {"attempt": 1, "status": "running", "output_token_limit": 1400,
                 "started_at": "2026-12-02T01:00:00Z"}
        step = Obj(key="fact_check", label="事实核查", status="running", attempts=1, result={}, attempt_log=[entry])
        run = Obj(created_at=datetime(2026, 12, 2, 1), status="running", steps=[step],
                  memory={"model_profile": "local_ollama"})
        self.assertEqual(ops.summarize(run)["usage"]["pending_attempts"], 1)
        step.status = entry["status"] = "interrupted"
        entry.update(last_seen_at="2026-12-02T01:00:20Z", detected_at="2026-12-02T01:01:50Z",
                     finished_at="2026-12-02T01:01:50Z")
        summary = ops.summarize(run)
        self.assertEqual((summary["active_ms"], summary["unobserved_ms"]), (20000, 90000))
        self.assertEqual((summary["usage"]["pending_attempts"], summary["usage"]["unknown_attempts"],
                          summary["usage"]["unpriced_calls"]), (0, 1, 0))
