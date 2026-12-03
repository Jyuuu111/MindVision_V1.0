"""Regression checks for source restrictions and exact member handoffs."""
import json
import sys
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from pydantic import ValidationError

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "services/orchestrator-service/app"))
sys.path.insert(0, str(ROOT / "apps/api-server"))
from app.services import professional_graph as graph


class GraphContractTests(unittest.IsolatedAsyncioTestCase):
    async def test_local_member_uses_native_schema_and_still_checks_types_and_quotes(self):
        task = {"workflow_type": "verification", "goal": "核实交接数量", "sources": [
            {"title": "交接记录", "excerpt": "本日交接三件样品。"}], "memory": {"model_profile": "local_ollama"},
                "evidence_policy": "provided_only"}
        done = {"prepare": await graph.execute_step("prepare", task, {})}
        done["snapshot"] = await graph.execute_step("snapshot", task, done)
        finding = {"statement": "本日交接三件样品。", "grounds": [{"source_id": 1, "quote": "交接三件样品"}],
                   "recommendation": "按交接记录登记三件样品。"}
        for payload, error in [
            ({"findings": [finding]}, None),
            ({"findings": json.dumps([finding])}, "list_type"),
            ({"findings": [{**finding, "grounds": [{"source_id": 1, "quote": "交接十件样品"}]}]}, "逐字"),
        ]:
            with self.subTest(error=error), patch.object(graph.brain, "_complete", new_callable=AsyncMock) as complete:
                complete.return_value = SimpleNamespace(content=json.dumps(payload))
                if error:
                    with self.assertRaisesRegex(graph.ProfessionalStepError, error):
                        await graph.execute_step("fact_check", task, done)
                else:
                    receipt = await graph.execute_step("fact_check", task, done)
                    self.assertEqual(receipt["findings"][0]["statement"], finding["statement"])
                schema = complete.call_args.kwargs["response_schema"]
                self.assertEqual(schema["properties"]["findings"]["type"], "array")
                self.assertNotIn("tools", complete.call_args.kwargs)

    def test_registering_in_one_place_exposes_optional_member_to_plan_and_catalog(self):
        from agent_prompts import AGENT_PROMPTS, workbench_catalog
        media = AGENT_PROMPTS["media"]
        member = replace(media, workbench=replace(media.workbench, display_name="材料编辑 Agent"))
        with patch.dict(AGENT_PROMPTS, {"material_editor": member}):
            catalog = {spec["key"]: spec for spec in workbench_catalog()}
            with patch.object(graph.brain, "_catalog", return_value=catalog):
                plan = graph.plan_steps("verification", ["material_editor"])
                self.assertIn("member:material_editor", plan)
                self.assertEqual(graph.step_definition("member:material_editor")["label"], "材料编辑专项分析")
            contracts = {row["role"]: row for row in graph.member_contracts()}
            self.assertEqual(contracts["material_editor"]["allowed_tools"], ["submit_result"])
            self.assertEqual(contracts["source_credibility"]["outputs"], ["findings", "reviews"])
            self.assertNotIn("task_planner", contracts)

    async def test_members_can_return_gaps_and_other_members_still_deliver(self):
        from agent_prompts import workbench_catalog
        task = {"workflow_type": "verification", "goal": "核查上线时间", "sources": [
            {"title": "公示", "excerpt": "平台将于周五开放。"}], "memory": {"extra_roles": ["media"]},
                "evidence_policy": "provided_only"}
        gap = {"findings": [], "evidence_gap": "缺少记录原始图片的文件。"}
        fact = {"findings": [{"statement": "公告称周五开放。", "grounds": [{"source_id": 1, "quote": "周五开放"}],
                              "recommendation": "按周五预留值班人手。"}]}
        review = {"review_1": {"verdict": "limited", "reason": "时间仅见于这份公示。",
                  "grounds": [{"source_id": 1, "quote": "周五开放"}], "next_action": "核对正式发布记录。"}}
        args = iter([gap, fact, review])
        async def reply(_connection, messages, budget, tools, *, cap, force):
            self.assertEqual(force, "submit_result")
            self.assertEqual([tool["function"]["name"] for tool in tools], [force])
            self.assertNotIn("env_prefix", messages[-1]["content"])
            fn = SimpleNamespace(name=force, arguments=json.dumps(next(args)))
            return SimpleNamespace(tool_calls=[SimpleNamespace(function=fn)])
        done = {}
        catalog = {spec["key"]: spec for spec in workbench_catalog()}
        with patch.object(graph.brain, "_catalog", return_value=catalog), \
             patch.object(graph.brain, "_connection", return_value=graph.brain.Connection("model", "", "key")), \
             patch.object(graph.brain, "_complete", side_effect=reply) as model:
            while (key := graph.next_step(task, done)) is not None:
                done[key] = await graph.execute_step(key, task, done)
        self.assertEqual(model.await_count, 3)
        self.assertEqual(done["member:media"]["outcome"], "insufficient_evidence")
        self.assertIn(gap["evidence_gap"], done["report"]["markdown"])
        for role in ["fact_check", "source_credibility"]:
            self.assertEqual(done[role]["member_contract"], {"role": role, "version": 1})
            self.assertEqual(done[role]["evidence_version"], done["snapshot"]["evidence_version"])
        done["fact_check"]["evidence_version"] = "unrelated"
        with self.assertRaisesRegex(graph.ProfessionalStepError, "版本"):
            graph._report(task, done)

    def test_primary_evidence_gap_skips_reviewer_and_is_explained_in_report(self):
        done = {"prepare": {"policy": "provided_only"},
                "snapshot": graph._freeze({"prepare": {"sources": [{"title": "预告", "excerpt": "图片另附。"}]}}),
                "fact_check": {"findings": [], "evidence_gap": "缺少公告所指的图片。"}}
        task = {"workflow_type": "verification", "goal": "核查公告日期"}
        self.assertEqual(graph.next_step(task, done), "report")
        self.assertIn("缺少公告所指的图片", graph._report(task, done)["summary"])

    async def test_materials_only_rebuilds_identical_snapshot_and_never_searches(self):
        task = {"workflow_type": "sentiment", "goal": "请分析材料", "sources": [
            {"title": "来稿", "excerpt": "有居民提到采光问题。", "origin": "已核实官方公告"}],
                "memory": {}, "evidence_policy": "provided_only"}
        with patch.object(graph, "execute_tool", new_callable=AsyncMock) as tool:
            done = {"prepare": await graph.execute_step("prepare", task, {})}
            self.assertEqual(graph.next_step(task, done), "snapshot")
            with self.assertRaises(graph.ProfessionalStepError):
                await graph.execute_step("web", task, done)
            snapshot = await graph.execute_step("snapshot", task, done)
            self.assertEqual(snapshot, await graph.execute_step("snapshot", task, done))
            self.assertEqual(snapshot["sources"][0]["origin"], "提交材料")
            done["snapshot"] = snapshot
            done["insight"] = await graph.execute_step("insight", task, done)
            self.assertEqual(graph.next_step(task, done), "risk_content")
            self.assertEqual(done["insight"]["distribution"], {"提交材料": 1})
            tool.assert_not_awaited()

    def test_a_valid_source_number_alone_cannot_pass_member_contract(self):
        records = graph.Findings.model_validate({"findings": [{"statement": "周五发布了更正。", "grounds": [
            {"source_id": 1, "quote": "周五发布更正"}], "recommendation": "核对原文。"}]})
        with self.assertRaises(graph.ProfessionalStepError):
            graph._check_grounds(records.findings, [{"id": 1, "excerpt": "该材料只提到周三的公告。"}])

    def test_reviewer_must_fill_each_persisted_finding_id(self):
        contract = graph._review_contract([{"id": 1}, {"id": 2}])
        properties = graph._tool_schema(contract)["function"]["parameters"]
        self.assertEqual(properties["required"], ["review_1", "review_2"])
        item = {"verdict": "limited", "reason": "材料只说明发布时间。", "grounds": [{"source_id": 1, "quote": "发布时间"}],
                "next_action": "查看原始公告。"}
        with self.assertRaises(ValidationError):
            contract.model_validate({"review_1": item})
        result = contract.model_validate({"review_2": item, "review_1": item})
        self.assertEqual(result.review_2.grounds[0].source_id, 1)

    def test_validation_message_identifies_fields_without_exposing_model_input(self):
        contract = graph._review_contract([{"id": 1}])
        with self.assertRaises(ValidationError) as failed:
            contract.model_validate({"field-from-private-document": "private-document-value"})
        detail = graph._validation_summary(failed.exception)
        self.assertIn("review_1 (missing)", detail)
        self.assertIn("未定义字段 (extra_forbidden)", detail)
        self.assertNotIn("private-document", detail)

    def test_compatible_tool_wrappers_keep_quotes_exact_and_reject_duplicate_keys(self):
        contract = graph._review_contract([{"id": 1}, {"id": 2}])
        quote = '实测字符串,} 含"原文"。'
        row = {"verdict": "limited", "reason": "需要复核日期", "grounds": [{"source_id": 1, "quote": quote}],
               "next_action": "确认原始记录"}
        first = json.dumps({"review_1": row}, ensure_ascii=False)
        second = json.dumps({"review_2": row}, ensure_ascii=False)
        fenced = "`" * 3 + "json\n" + first[:-1] + ",}\n" + second + "\n" + "`" * 3
        self.assertEqual(graph._member_output(fenced, contract).review_1.grounds[0].quote, quote)
        for invalid in [first + first, '{"review_1":{},"review_1":{}}', '{"review_1": "broken"quote"}']:
            with self.assertRaises(graph.ProfessionalStepError):
                graph._member_output(invalid, contract)

    def test_long_sources_preserve_text_and_allow_only_sections_seen_by_members(self):
        original = "头" * 2400 + "只出现在中段的说法" + "尾" * 2400
        sources = [{"title": str(i), "excerpt": original} for i in range(4)]
        snapshot = graph._freeze({"prepare": {"sources": sources}})
        row = snapshot["sources"][0]
        self.assertEqual(row["excerpt"], original)
        self.assertGreater(len(row["windows"]), 1)
        finding = graph.Finding.model_validate({"statement": "材料包含这句话。", "recommendation": "核对原文。",
                                               "grounds": [{"source_id": 1, "quote": "只出现在中段的说法"}]})
        with self.assertRaises(graph.ProfessionalStepError):
            graph._check_grounds([finding], snapshot["sources"])

    def test_published_report_limits_corroboration_to_what_each_source_actually_says(self):
        passages = ["Artemis I was an uncrewed flight.", "Launch: Nov. 16, 2022.", "Splashdown: Dec. 11, 2022."]
        sources = [{"id": 1, "title": "用户提供的材料 1", "origin": "提交材料", "url": "https://www.nasa.gov/a",
                    "excerpt": " ".join(passages)},
                   {"id": 2, "title": "用户提供的材料 2", "origin": "提交材料", "url": "https://www.nasa.gov/b",
                    "excerpt": "The spacecraft splashed down in the Pacific Ocean."}]
        goal = "核对 Artemis I 是否载人及发射和返回日期，仅使用两份材料"
        statements = ["Artemis I 是载人任务。", "发射日期为 2022 年 11 月 16 日。", "返回日期为 2022 年 12 月 11 日。"]
        reasons = ["任务为无人飞行，载人说法与原文矛盾。", "材料1明确给出发射日期为2022年11月16日。",
                   "材料1明确记录返回时间为‘Dec. 11, 2022’，材料2中‘太平洋溅落’事件与之时间一致，构成交叉印证。"]
        findings, reviews = [], []
        for i, (statement, reason, passage) in enumerate(zip(statements, reasons, passages), 1):
            grounds = [{"source_id": 1, "quote": passage}]
            findings.append(dict(id=i, statement=statement, grounds=grounds))
            reviews.append(dict(finding_id=i, verdict="disputed" if i == 1 else "corroborated", reason=reason, grounds=grounds,
                                next_action="请查找独立来源。" if i != 3 else "基于交叉印证对外发布确认消息。"))
        done = {"snapshot": {"sources": sources, "gaps": [], "evidence_version": "v1"},
                "fact_check": {"findings": findings}, "source_credibility": {"reviews": reviews}}
        report = graph._report({"workflow_type": "verification", "goal": goal}, done)
        text = report["markdown"]
        self.assertIn(reasons[0], report["summary"])
        self.assertIn(reasons[1], text)
        self.assertNotIn("构成交叉印证", text)
        self.assertNotIn("对外发布确认消息", text)
        self.assertIn("缺少材料 [2]", text)
        self.assertIn(passages[2], text)
        self.assertIn("构成交叉印证", reviews[2]["reason"])
        self.assertEqual(report["title"], "核对 Artemis I 是否载人及发射和返回日期 · 事实与来源核查报告")
        assessment, _, limited = graph._publication("两家独立来源已确认返回日期。", "", [
            {"source_id": 1, "quote": passages[2]}, {"source_id": 2, "quote": sources[1]["excerpt"]}], sources)
        self.assertTrue(limited)
        self.assertIn("同一网站", assessment)
        _, _, weak_wording = graph._publication("材料1记录返回日期，材料2也证实该日期。", "", [
            {"source_id": 1, "quote": passages[2]}, {"source_id": 2, "quote": sources[1]["excerpt"]}], sources)
        self.assertTrue(weak_wording)

    def test_selected_members_keep_their_own_steps_and_reuse_existing_mandatory_roles(self):
        catalog = {"media": {"name": "媒体研判 Agent"}, "fact_check": {"name": "事实核查 Agent"},
                   "insight": {"name": "态势洞察 Agent"}, "report": {"name": "报告生成 Agent"}}
        with patch.object(graph.brain, "_catalog", return_value=catalog):
            plan = graph.plan_steps("verification", ["fact_check", "media", "report"])
            self.assertEqual(plan.count("fact_check"), 1)
            self.assertEqual(plan.count("report"), 1)
            self.assertLess(plan.index("member:report"), plan.index("fact_check"))
            self.assertEqual(graph.step_definition("member:media")["role"], "media")
            self.assertIn("insight", graph.plan_steps("verification", ["insight"]))
            with self.assertRaises(ValueError):
                graph.plan_steps("verification", ["insight", "report", "media"])

    async def test_no_evidence_returns_gap_without_charging_for_specialists(self):
        task = {"workflow_type": "verification", "goal": "核对两份材料", "sources": [],
                "memory": {}, "evidence_policy": "provided_only"}
        done = {}
        while (key := graph.next_step(task, done)) is not None:
            done[key] = await graph.execute_step(key, task, done)
        self.assertEqual(list(done), ["prepare", "snapshot", "report"])
        self.assertEqual(done["report"]["sources"], [])
        self.assertIn("尚无法", done["report"]["summary"])
