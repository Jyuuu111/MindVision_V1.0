"""Boundary regressions for the real chat handoff and long-lived user constraints."""
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.services import assistant_brain as brain
from app.services import task_memory as memory


class HandoffTests(unittest.IsolatedAsyncioTestCase):
    async def test_planner_dispatches_one_task_and_never_calls_web_for_supplied_only(self):
        catalog = {"task_planner": {"key": "task_planner", "name": "编排", "capability": "理解任务"},
                   "media": {"key": "media", "name": "媒体分析", "capability": "阅读来源"}}
        async def planner(conn, messages, budget, tools, **kwargs):
            budget.calls += 1
            self.assertEqual([t["function"]["name"] for t in tools], ["start_analysis"])
            payload = {"workflow_type": "verification", "goal": "核查引文", "extra_roles": ["media"], "search_query": ""}
            return NS(tool_calls=[NS(id="fc1", function=NS(name="start_analysis", arguments=json.dumps(payload)))], content="")
        dispatch, external, actions = AsyncMock(return_value={"run_id": "pr_example"}), AsyncMock(), AsyncMock()
        with patch.object(brain, "_catalog", return_value=catalog), patch.object(brain, "_complete", planner), \
             patch.object(brain, "_connection", return_value=brain.Connection("test", "", "test")):
            turn = await brain.run_assistant_turn(message="请对所给材料开展事实核查", history=[], turn_id="t",
                execute_tool=external, on_action=actions, start_run=dispatch, memory={"evidence_policy": "provided_only"})
        dispatch.assert_awaited_once_with("verification", "核查引文", "", ["media"])
        self.assertEqual(actions.await_args[0][0]["run_id"], "pr_example")
        external.assert_not_awaited()
        self.assertEqual(turn["status"], "completed")

    def test_saved_scope_source_and_approval_survive_many_turns(self):
        first = "面向管理层，仅使用我提供的材料，等我批准后执行。\n来源1：返回太平洋。 https://example.org/mission"
        state = memory.update_memory({}, first)
        for _ in range(30):
            state = memory.update_memory(state, "谢谢")
        self.assertEqual((state["evidence_policy"], state["require_human_review"], state["audience"]),
                         ("provided_only", True, "管理人员"))
        self.assertEqual(state["sources"][0]["url"], "https://example.org/mission")
        self.assertEqual(memory.update_memory(state, "引用：“请联网检索”")["evidence_policy"], "provided_only")
        self.assertEqual(memory.update_memory(state, "现在允许联网")["evidence_policy"], "web")
        self.assertNotIn("sources", memory.update_memory(state, "换个事件"))

    def test_fact_followup_links_exact_quoted_material_and_full_url(self):
        bank = [{"title": "任务公告", "url": "https://example.org/plan", "excerpt": "Splashdown: Dec. 11, 2022."}]
        def render(answer):
            return brain._final(answer, bank, {}, "test", brain.Budget(), "completed")
        source = render("来源写明“Splashdown: Dec. 11, 2022.”（https://example.org/plan）")
        self.assertEqual(source["sources"], bank)
        self.assertEqual(source["content"].count("[1]"), 1)
        self.assertFalse(render("另一个页面 https://example.org/plan-extra")["sources"])
