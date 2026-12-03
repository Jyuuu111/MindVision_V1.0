"""Exercise the real coordinator/SDK boundary without external requests or credentials."""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch
import json

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "services/orchestrator-service/app"))
sys.path.insert(0, str(ROOT / "apps/api-server"))
from app.services import assistant_brain as brain


def result(text="", *, tool=None, args=None):
    calls = [NS(id="call_a", function=NS(name=tool, arguments=json.dumps(args or {})))] if tool else []
    return NS(choices=[NS(message=NS(content=text, tool_calls=calls))], usage=NS(completion_tokens=100))


class BrainTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        registry = {"task_planner": {"key": "task_planner", "name": "主智能体", "capability": "规划"},
                    "fact_check": {"key": "fact_check", "name": "事实核查 Agent", "capability": "核查"}}
        self.answers = AsyncMock()

        class Client:
            def __init__(client, **opts):
                self.assertEqual(opts["max_retries"], 0)
                client.chat = NS(completions=NS(create=self.answers))

            async def __aenter__(client):
                return client

            async def __aexit__(client, *_):
                return

        for mock in [patch.object(brain, "_catalog", return_value=registry), patch.object(brain, "AsyncOpenAI", Client),
                     patch.object(brain, "_connection", side_effect=lambda r: brain.Connection(r["key"], "https://mock.invalid/v1", "test"))]:
            mock.start()
            self.addCleanup(mock.stop)
        self.events = []
        self.execute = AsyncMock()

    async def run_turn(self, msg, history=None):
        async def emit(action):
            self.events.append(action)
        return await brain.run_assistant_turn(message=msg, history=history or [], turn_id="t1",
                                               execute_tool=self.execute, on_action=emit)

    async def test_identity_and_clarification_do_not_delegate(self):
        answer = await self.run_turn("你是什么模型？")
        self.assertIn("task_planner", answer["content"])
        self.assertEqual(answer["model_calls"], 0)
        self.answers.side_effect = [result("请发一下要核对的原文。")]
        answer = await self.run_turn("帮我核查那个")
        self.assertEqual(answer["model_calls"], 1)
        self.assertFalse(self.events)
        self.execute.assert_not_awaited()

    async def test_follow_up_search_delegation_and_document(self):
        history = [{"role": "user", "content": "会议改到几号？"}, {"role": "assistant", "content": "先参考旧版安排 [1]。",
                   "sources": [{"title": "旧通知", "excerpt": "18日开会"}]}]
        self.answers.side_effect = [
            result(tool="find_records", args={"kind": "materials", "query": "会议通知"}),
            result(tool="delegate", args={"role": "fact_check", "assignment": "核对两个日期"}),
            result("新通知写明改为20日 [2]。"),
            result(tool="save_report", args={"title": "日期核查", "markdown": "改为20日 [2]"}),
            result("会议改为20日 [2]。报告已保存。")]
        self.execute.side_effect = [
            {"ok": True, "summary": "一条记录", "sources": [{"title": "新通知", "href": "/contents/n", "excerpt": "改为20日"}]},
            {"ok": True, "summary": "日期核查", "report_id": "t1"}]
        answer = await self.run_turn("核对新日期，写一份报告", history)
        self.assertEqual(answer["model_calls"], 3)
        self.assertEqual(answer["sources"], [{"title": "新通知", "href": "/contents/n", "excerpt": "改为20日"}])
        self.assertIn("[1]", answer["report_markdown"])
        self.assertIn("[1]", answer["content"])
        self.assertIn("新通知", self.events[3]["summary"])
        self.assertEqual(self.events[3]["id"], self.events[2]["id"])
        self.assertEqual(self.answers.await_args_list[2].kwargs["model"], "fact_check")
        self.assertIn("事实核查", self.answers.await_args_list[2].kwargs["messages"][0]["content"])

    def test_report_preview_skips_decorative_lines(self):
        preview = brain._report_delivery({"report_title": "核查", "report_markdown": "# 核查\n---\n> ***\n> 两份材料给出的开放时间相差一小时。"})
        self.assertIn("正文摘录\n两份材料", preview)
        self.assertNotIn("---", preview)

    async def test_deliver_only_actual_format_and_scope(self):
        advertised = "支持 PDF/Markdown，点击分享链接。"
        self.answers.side_effect = [
            result(advertised, tool="save_report", args={
                "title": "时间核查", "markdown": "fact_check 核对了时间。\n" + advertised,
                "user_excerpt": "会议改在周五举行"}),
            result(advertised)]
        self.execute.return_value = {"ok": True, "summary": advertised, "report_id": "t1"}
        answer = await self.run_turn("会议改在周五举行，根据这段话写一份报告。")
        self.assertEqual(answer["model_calls"], 1)
        self.assertEqual(answer["report_id"], "t1")
        for text in (answer["content"], self.events[-1]["summary"]):
            self.assertIn("Markdown（.md）", text)
            self.assertIn("会话", text)
            self.assertIn("下载报告", text)
            self.assertNotIn("PDF", text)
            self.assertNotIn("分享", text)
        self.assertIn("事实核查", answer["content"])
        self.assertNotIn("fact_check", answer["content"])

    async def test_refuse_unregistered_tools_or_unrequested_document(self):
        self.answers.side_effect = [result(tool="delete_user"), result(tool="save_report", args={"title":"X","markdown":"Y"}), result("仅解释。")]
        await self.run_turn("不要生成报告，解释一下流程")
        self.execute.assert_not_awaited()
        self.assertEqual([a["status"] for a in self.events], ["running", "failed", "running", "failed"])

    async def test_report_requires_traceable_input(self):
        self.answers.side_effect = [result(tool="save_report", args={"title":"盘点","markdown":"已有十五次"}), result("请补充材料。")]
        answer = await self.run_turn("写一份盘点报告")
        self.execute.assert_not_awaited()
        self.assertNotIn("report_id", answer)
        self.answers.side_effect = [result(tool="save_report", args={"title":"盘点","markdown":"有十五次","user_excerpt":"本周进行了十五次盘点"}),
                                    result("整理好了。")]
        self.execute.return_value = {"ok": True, "report_id": "t1", "summary": "盘点"}
        answer = await self.run_turn("本周进行了十五次盘点。仅用这句话写一份报告。")
        self.assertEqual(answer["report_id"], "t1")

    async def test_premature_reply_must_obtain_both_receipts(self):
        history = [{"role": "user", "content": "图书馆通知说周五闭馆，网站却写周五开放。"}]
        self.answers.side_effect = [
            result("核查成员已完成比较，报告也已完成。"),
            result(tool="delegate", args={"role": "fact_check", "assignment": "核查两条通知逻辑冲突"}),
            result("同一个周五的两则说明相互矛盾。建议馆方核对两条通知的适用日期。"),
            result("馆方简报已经生成。"),
            result(tool="save_report", args={"title": "开放时间核查", "markdown": "建议馆方核对两条通知的适用日期。",
                                            "user_excerpt": "图书馆通知说周五闭馆"})]
        self.execute.return_value = {"ok": True, "report_id": "t1", "summary": "开放时间核查"}
        answer = await self.run_turn("请独立核查刚才图书馆两条开放时间的逻辑冲突，然后根据原材料出一份给馆方的简报。只用当前对话，给出一个具体下一步。", history)
        self.assertEqual(answer["report_id"], "t1")
        self.assertEqual(answer["status"], "completed")
        self.assertEqual(answer["model_calls"], 3)
        options = [c.kwargs.get("tool_choice") for c in self.answers.await_args_list]
        self.assertEqual(options[1]["function"]["name"], "delegate")
        self.assertEqual(self.execute.await_args.args[0], "save_report")
        self.assertIn("核对两条通知", answer["content"])

    async def test_deliver_member_finding_with_two_user_sources_without_model_recopy(self):
        history = [{"role":"user", "content":"通知甲写着“图书馆周五17点闭馆”，公告乙又写“图书馆周五20点闭馆”。"}]
        self.answers.side_effect = [
            result(tool="delegate", args={"role":"fact_check","assignment":"核查两条开放时间并提出下一步"}),
            result("两条用户原文就同一天的闭馆时间相差三小时 [1][2]。建议馆方核对适用日期并发布统一说明。")]
        self.execute.return_value = {"ok":True, "report_id":"t1"}
        answer = await self.run_turn("请独立核查刚才图书馆两条开放时间的逻辑冲突，然后根据原材料出一份给馆方的简报。", history)
        self.assertEqual(answer["model_calls"], 2)
        self.assertEqual(answer["report_id"], "t1")
        self.assertIn("相差三小时", answer["report_markdown"])
        self.assertEqual([s["excerpt"] for s in answer["sources"]], ["图书馆周五17点闭馆","图书馆周五20点闭馆"])
        self.assertTrue(all(s["title"] == "用户提供的原文" for s in answer["sources"]))
        self.assertEqual([s["status"] for s in self.events], ["running","completed","running","completed"])
        self.assertEqual(self.execute.await_count, 1)

    async def test_ignored_forced_delegation_is_incomplete(self):
        self.answers.side_effect = [result("已完成核查。"), result("已完成核查。")]
        answer = await self.run_turn("请独立核查刚才的两条通知。")
        self.assertEqual(answer["status"], "failed")
        self.assertIn("尚无专业成员", answer["content"])
        self.assertEqual(self.answers.await_count, 2)
        self.execute.assert_not_awaited()

    async def test_method_and_capability_queries_remain_conversational(self):
        self.answers.side_effect = [result("可以先比对来源日期。")]
        answer = await self.run_turn("怎么做事实核查？如何写一份核查报告？")
        self.assertEqual(answer["model_calls"], 1)
        self.assertEqual(answer["status"], "completed")
        answer = await self.run_turn("你能帮我完成哪些分析？")
        self.assertEqual(answer["model_calls"], 0)
        self.execute.assert_not_awaited()

    async def test_failure_is_not_reported_as_a_success(self):
        self.answers.side_effect = TimeoutError("private provider details")
        answer = await self.run_turn("找一下近期进展")
        self.assertEqual(answer["status"], "failed")
        self.assertEqual(answer["model_calls"], 1)
        self.assertNotIn("private", answer["content"])

    async def test_loop_budget(self):
        self.answers.side_effect = [result(tool="web_search", args={"query": str(i)}) for i in range(7)]
        self.execute.return_value = {"ok": True, "summary": "未命中", "sources": []}
        answer = await self.run_turn("查一下报道")
        self.assertEqual(answer["model_calls"], brain.MAX_CALLS)
        self.assertEqual(answer["status"], "failed")
        self.assertLessEqual(self.execute.await_count, brain.MAX_ACTIONS)

