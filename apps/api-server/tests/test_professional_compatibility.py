"""Regression checks for legacy submissions into owner-scoped professional runs."""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import HTTPException
from pydantic import ValidationError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.api import v2_routes_final as legacy


class CompatibilityTests(unittest.IsolatedAsyncioTestCase):
    def test_local_model_is_pinned_only_for_explicit_profile(self):
        api = legacy.professional
        form = dict(workflow_type="verification", request_id="check", goal="核查公告")
        user = SimpleNamespace(id="account-A")
        with patch.object(api.runs, "submit") as submit:
            api.create(api.RunInput(**form), user)
            default = submit.call_args.kwargs["memory"]
            self.assertEqual(default, {"search_query": "", "extra_roles": [], "require_human_review": False})
            api.create(api.RunInput(**form, model_profile="local_ollama", pause_after_evidence=True), user)
            local = submit.call_args.kwargs["memory"]
            self.assertEqual(local, {**default, "model_profile": "local_ollama", "local_model": api.LOCAL_MODEL,
                                     "pause_after_evidence": True})
        for untrusted in [{"model_profile": "custom"}, {"base_url": "https://external.invalid"},
                          {"local_model": "unregistered-model"}]:
            with self.assertRaises(ValidationError):
                api.RunInput(**form, **untrusted)

    def test_manual_input_is_evidence_and_does_not_enable_search(self):
        user = SimpleNamespace(id="account-A")
        with patch.object(legacy.professional, "create", side_effect=lambda form, _: form) as create:
            form = legacy.submit_legacy_professional({
                "workflow_type": "opinion", "source_type": "manual", "input": "公告规定自周三起实施。",
                "idempotency_key": "import-19",
            }, user)
            self.assertEqual(form.workflow_type, "sentiment")
            self.assertEqual(form.sources[0].excerpt, "公告规定自周三起实施。")
            self.assertEqual(form.evidence_policy, "provided_only")
            self.assertEqual(form.request_id, "import-19")
            with self.assertRaises(HTTPException) as blocked:
                legacy.submit_legacy_professional({"query": "核对", "use_search": False, "evidence_policy": "web"}, user)
            self.assertEqual(blocked.exception.status_code, 422)
            self.assertEqual(create.call_count, 1)

    async def test_legacy_approval_applies_to_initial_start_but_not_uncertain_paid_retries(self):
        user = SimpleNamespace(id="account-A")
        with patch.object(legacy.professional, "create", side_effect=lambda form, _: form):
            form = legacy.submit_legacy_professional({"query": "核对这份通知", "require_human_review": True}, user)
            self.assertTrue(form.require_human_review)
        with patch.object(legacy.professional, "read", return_value={"confirmation_reason": "initial_approval"}) as read, \
                patch.object(legacy.professional, "resume", side_effect=lambda rid, retry, actor: retry.confirm_retry) as resume:
            self.assertTrue(await legacy.resume("pr_wait", {"decision": {"approved": True}}, user))
            read.return_value = {"confirmation_reason": "ambiguous_execution"}
            self.assertFalse(await legacy.resume("pr_wait", {"decision": "approve"}, user))
            with self.assertRaises(HTTPException):
                await legacy.resume("pr_wait", {"decision": {"approved": False}}, user)
            self.assertEqual(resume.call_count, 2)

    async def test_private_routes_authenticate_before_any_runtime_read(self):
        with patch.object(legacy.runtime, "snapshot", side_effect=AssertionError("legacy state read")):
            for action in [legacy.get_run("pr_private", None), legacy.resume("pr_private", {}, None)]:
                with self.assertRaises(HTTPException) as blocked:
                    await action
                self.assertEqual(blocked.exception.status_code, 401)
        with self.assertRaises(HTTPException) as denied:
            await legacy.create_run({"task_type": "multi_agent", "query": "请核对"}, None)
        self.assertEqual(denied.exception.status_code, 401)
