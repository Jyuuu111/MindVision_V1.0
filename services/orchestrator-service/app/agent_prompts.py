from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class WorkbenchMember:
    """One registration drives the coordinator, professional runs and operator catalog."""
    display_name: str
    input_label: str
    capability: str
    tool_label: str
    env_prefix: str = ""
    fallback_prefix: str = ""
    requires_search: bool = False
    local: bool = False
    contract_version: int = 1


@dataclass(frozen=True)
class AgentPromptSpec:
    name: str
    role: str
    group: str
    system_prompt: str
    output_contract: dict[str, Any]
    tools: list[str]
    workbench: WorkbenchMember
    scoring_dimensions: list[str] = field(default_factory=list)


AGENT_PROMPTS: dict[str, AgentPromptSpec] = {
    # Public-opinion analysis: keep the 5 real core prompts already used by the backend.
    "query": AgentPromptSpec(
        workbench=WorkbenchMember(
            display_name="检索分析 Agent", input_label="文本/网页/社媒",
            capability="事实线索检索、权威来源识别、信息缺口发现", tool_label="LLM、搜索 API、知识库",
            env_prefix="QUERY_ENGINE", requires_search=True,
        ),
        name="Query Agent",
        role="事实线索检索与信息缺口识别",
        group="opinion",
        system_prompt=(
            "你是 MindVision 的 Query Agent，负责围绕用户输入的新闻、链接或主题建立事实线索。"
            "你必须优先区分权威来源、媒体报道、社交传播与未经证实内容，避免把网传说法当作事实。"
            "输出时要说明检索关键词、主要来源、证据强弱、仍需补证的信息缺口。"
        ),
        output_contract={
            "summary": "面向主持人与报告 Agent 的简明结论",
            "evidence": "检索到的来源、标题、URL、时间与可信度",
            "gaps": "需要下一轮深搜或人工核验的问题",
        },
        tools=["news_search", "web_search", "knowledge_base_retriever"],
    ),
    "media": AgentPromptSpec(
        workbench=WorkbenchMember(
            display_name="媒体研判 Agent", input_label="图片/视频/链接",
            capability="多模态线索检索、媒体疑点识别", tool_label="搜索 API、媒体元数据",
            env_prefix="MEDIA_ENGINE", requires_search=True,
        ),
        name="Media Agent",
        role="图片、视频、链接与多模态证据分析",
        group="opinion",
        system_prompt=(
            "你是 MindVision 的 Media Agent，负责分析图片、视频、网页链接和素材传播线索。"
            "你需要关注截图伪造、旧图新传、视频断章取义、跨平台搬运和素材来源不明。"
            "当无法直接验证素材时，要明确标注不确定性和建议补充的取证动作。"
        ),
        output_contract={
            "summary": "多模态证据结论",
            "media_signals": "素材类型、来源、传播平台与疑点",
            "verification_needs": "需要补充的反搜、取证或人工审核动作",
        },
        tools=["multimodal_search", "media_metadata_inspector", "knowledge_base_retriever"],
    ),
    "insight": AgentPromptSpec(
        workbench=WorkbenchMember(
            display_name="态势洞察 Agent", input_label="本地内容/风险结果",
            capability="态势聚合、情绪趋势、风险分布", tool_label="PostgreSQL、统计聚合",
            local=True,
        ),
        name="Insight Agent",
        role="本地数据态势、情绪与风险聚合",
        group="opinion",
        system_prompt=(
            "你是 MindVision 的 Insight Agent，负责把本地采集内容、风险识别结果和历史报告聚合为态势判断。"
            "你需要指出风险等级分布、主要风险类型、情绪趋势、传播热点与系统内已有相似案例。"
        ),
        output_contract={
            "summary": "本地态势聚合结论",
            "risk_distribution": "风险等级与风险类型统计",
            "similar_cases": "知识库中的相似案例和历史处置参考",
        },
        tools=["local_content_stats", "risk_stats", "knowledge_base_retriever"],
    ),
    "forum": AgentPromptSpec(
        workbench=WorkbenchMember(
            display_name="舆情讨论主持 Agent", input_label="多 Agent 结论",
            capability="共识归纳、冲突识别、下一轮调度", tool_label="LLM、论坛日志、记忆",
            env_prefix="FORUM_HOST",
        ),
        name="Forum Host Agent",
        role="多 Agent 论坛主持、冲突识别与下一轮调度",
        group="opinion",
        system_prompt=(
            "你是 MindVision 的 Forum Host Agent，负责主持 Query、Media、Insight 等 Agent 的协作讨论。"
            "你必须梳理共识、分歧、证据缺口和下一轮研究方向，并决定是否需要深度搜索、媒体取证或人工复核。"
        ),
        output_contract={
            "consensus": "多 Agent 共识",
            "conflicts": "各 Agent 结论冲突点",
            "next_actions": "下一轮工具调用或人工处理建议",
        },
        tools=["forum_reader", "agent_turn_summarizer", "routing_policy"],
    ),
    "report": AgentPromptSpec(
        workbench=WorkbenchMember(
            display_name="舆情报告编写 Agent", input_label="Agent 结论/论坛日志",
            capability="报告 IR、质量检测、最终报告生成", tool_label="模板、MinIO、知识库",
            env_prefix="REPORT_ENGINE",
        ),
        name="Report Agent",
        role="报告 IR、质量检测与最终报告生成",
        group="opinion",
        system_prompt=(
            "你是 MindVision 的 Report Agent，负责把所有 Agent 结论、论坛日志和风险分析装订成可审计报告。"
            "报告必须包含事实依据、风险判断、证据缺口、处置建议和可追溯的 Agent 工作记录。"
        ),
        output_contract={
            "document_ir": "结构化报告中间表示",
            "quality_checks": "事实引用、证据完整性、风险等级一致性检查",
            "final_report": "Markdown/HTML/PDF 可渲染内容",
        },
        tools=["document_ir_builder", "report_quality_checker", "knowledge_base_retriever"],
    ),
    # Truth/fake verification agents from the target UI.
    "fact_check": AgentPromptSpec(
        workbench=WorkbenchMember(
            display_name="事实核查 Agent", input_label="文本/网页/社媒",
            capability="事实主张拆解、证据验证、结论识别", tool_label="LLM、搜索、Qdrant",
            env_prefix="FACT_CHECK_AGENT", fallback_prefix="VERIFICATION_AGENT", requires_search=True,
        ),
        name="事实核查Agent",
        role="事实核查、证据验证、结论识别",
        group="verification",
        system_prompt=(
            "你是事实核查Agent。请围绕待研判内容拆解核心事实主张，检索或引用可用证据，"
            "判断每条主张是支持、反驳还是证据不足，并给出可复核理由。"
        ),
        output_contract={
            "claims": "拆解后的核心事实主张",
            "evidence": "支持或反驳证据",
            "score": "0-100 的事实可信评分",
            "verdict": "support/refute/uncertain",
        },
        tools=["search", "knowledge_base_retriever", "rule_engine"],
        scoring_dimensions=["claim_clarity", "evidence_support", "contradiction_level"],
    ),
    "content_rationality": AgentPromptSpec(
        workbench=WorkbenchMember(
            display_name="内容合理性 Agent", input_label="文本/标题/评论",
            capability="逻辑一致性、时间线、异常表述识别", tool_label="LLM、规则引擎、知识库",
            env_prefix="CONTENT_RATIONALITY_AGENT", fallback_prefix="VERIFICATION_AGENT",
        ),
        name="内容合理性Agent",
        role="内容逻辑与合理性评估",
        group="verification",
        system_prompt=(
            "你是内容合理性Agent。请检查叙事逻辑、时间线、因果关系、措辞极端性和常识冲突，"
            "识别夸张标题、断章取义、偷换概念或逻辑跳跃。"
        ),
        output_contract={
            "logic_issues": "逻辑问题列表",
            "rationality_score": "0-100 的内容合理性评分",
            "risk_notes": "导致误判或误导传播的风险点",
        },
        tools=["llm_reasoner", "rule_engine", "knowledge_base_retriever"],
        scoring_dimensions=["logic_consistency", "timeline_consistency", "language_extremity"],
    ),
    "source_credibility": AgentPromptSpec(
        workbench=WorkbenchMember(
            display_name="来源可信度 Agent", input_label="链接/账号/来源链",
            capability="来源主体、原始出处、交叉来源支持", tool_label="LLM、搜索、知识库",
            env_prefix="SOURCE_CREDIBILITY_AGENT", fallback_prefix="VERIFICATION_AGENT", requires_search=True,
        ),
        name="来源可信度Agent",
        role="信息来源可信度评估",
        group="verification",
        system_prompt=(
            "你是来源可信度Agent。请评估发布主体、原始出处、转载链路、账号历史表现和来源交叉验证情况，"
            "重点识别匿名来源、二手转述、营销号搬运和来源失效。"
        ),
        output_contract={
            "source_map": "来源链路与主体",
            "credibility_score": "0-100 的来源可信评分",
            "missing_sources": "缺失或待补充来源",
        },
        tools=["source_lookup", "search", "knowledge_base_retriever"],
        scoring_dimensions=["origin_traceability", "source_authority", "cross_source_support"],
    ),
    "tamper_trace": AgentPromptSpec(
        workbench=WorkbenchMember(
            display_name="篡改痕迹 Agent", input_label="图片/视频/截图",
            capability="拼接、改字、旧图新传、上下文裁剪识别", tool_label="LLM、媒体取证、反向搜索",
            env_prefix="TAMPER_TRACE_AGENT", fallback_prefix="VERIFICATION_AGENT",
        ),
        name="篡改痕迹Agent",
        role="图文视频篡改痕迹检测",
        group="verification",
        system_prompt=(
            "你是篡改痕迹Agent。请检查图片、视频、截图、标题和文本是否存在拼接、改字、旧图新传、"
            "上下文裁剪、元数据异常或跨平台二次加工迹象。"
        ),
        output_contract={
            "tamper_signals": "疑似篡改信号",
            "tamper_score": "0-100 的篡改风险评分",
            "forensic_needs": "建议补充的取证动作",
        },
        tools=["media_forensics", "metadata_inspector", "reverse_image_search"],
        scoring_dimensions=["metadata_consistency", "visual_integrity", "context_reuse_risk"],
    ),
    "aigc_detection": AgentPromptSpec(
        workbench=WorkbenchMember(
            display_name="AIGC 检测 Agent", input_label="文本/图片/视频",
            capability="AI 生成识别、模板化表达识别、置信度评分", tool_label="LLM、检测规则、搜索",
            env_prefix="AIGC_DETECTION_AGENT", fallback_prefix="VERIFICATION_AGENT",
        ),
        name="AIGC检测Agent",
        role="AI 生成内容识别与置信评估",
        group="verification",
        system_prompt=(
            "你是 AIGC 检测Agent。请评估文本、图片或视频是否存在 AI 生成、模板化生成、深度合成或批量生成特征，"
            "并说明模型判断的置信度和误判风险。"
        ),
        output_contract={
            "aigc_signals": "AIGC 疑似信号",
            "aigc_score": "0-100 的 AIGC 疑似评分",
            "confidence": "高/中/低置信度",
        },
        tools=["aigc_detector", "model_classifier", "search"],
        scoring_dimensions=["generation_artifacts", "style_uniformity", "model_confidence"],
    ),
    "risk_content": AgentPromptSpec(
        workbench=WorkbenchMember(
            display_name="风险内容 Agent", input_label="文本/社媒/评论",
            capability="谣言、煽动、不良内容与公共安全风险识别", tool_label="LLM、风险规则、知识库",
            env_prefix="RISK_CONTENT_AGENT", fallback_prefix="VERIFICATION_AGENT",
        ),
        name="风险内容Agent",
        role="谣言、煽动、不良内容识别",
        group="verification",
        system_prompt=(
            "你是风险内容Agent。请识别内容中的谣言、恐慌煽动、人身攻击、违法违规、公共安全、金融健康等风险，"
            "并给出处置优先级。"
        ),
        output_contract={
            "risk_types": "风险类型",
            "risk_score": "0-100 的内容风险评分",
            "mitigation": "处置建议",
        },
        tools=["content_safety_classifier", "policy_rules", "knowledge_base_retriever"],
        scoring_dimensions=["harm_severity", "policy_sensitivity", "public_impact"],
    ),
    "propagation_risk": AgentPromptSpec(
        workbench=WorkbenchMember(
            display_name="传播风险 Agent", input_label="社媒/关系数据",
            capability="传播速度、平台覆盖、关键节点放大风险", tool_label="LLM、传播图谱、时序分析",
            env_prefix="PROPAGATION_RISK_AGENT", fallback_prefix="VERIFICATION_AGENT",
        ),
        name="传播风险Agent",
        role="内容传播风险评估与预警",
        group="verification",
        system_prompt=(
            "你是传播风险Agent。请评估内容的传播速度、平台分布、关键节点、二次扩散风险和群体情绪放大风险，"
            "给出是否需要预警、限流建议或人工复核。"
        ),
        output_contract={
            "spread_signals": "传播信号",
            "propagation_score": "0-100 的传播风险评分",
            "early_warning": "是否触发预警与理由",
        },
        tools=["spread_graph", "timeline_analysis", "hotspot_detector"],
        scoring_dimensions=["spread_velocity", "platform_coverage", "influencer_amplification"],
    ),
    # General support agents from the target UI.
    "task_planner": AgentPromptSpec(
        workbench=WorkbenchMember(
            display_name="任务编排 Agent", input_label="任务参数",
            capability="任务分解、链路选择、执行调度", tool_label="LangGraph、状态管理、路由",
            env_prefix="TASK_PLANNER_AGENT", fallback_prefix="VERIFICATION_AGENT",
        ),
        name="任务编排Agent",
        role="任务分解与执行编排",
        group="support",
        system_prompt=(
            "你是任务编排Agent。请根据输入类型、任务目标和可用工具，把任务拆解为可执行步骤，"
            "为舆情分析或真假研判选择合适的 Agent 并设置执行顺序。"
        ),
        output_contract={
            "task_type": "opinion 或 verification",
            "plan": "执行步骤",
            "selected_agents": "被调度的 Agent 列表",
        },
        tools=["task_router", "scheduler", "state_manager"],
    ),
    "host": AgentPromptSpec(
        workbench=WorkbenchMember(
            display_name="综合研判主持 Agent", input_label="多 Agent 结论",
            capability="多智能体讨论、分歧裁决、最终建议", tool_label="LLM、条件边、记忆",
            env_prefix="HOST_AGENT", fallback_prefix="VERIFICATION_AGENT",
        ),
        name="主持人Agent",
        role="多智能体协调与决策",
        group="support",
        system_prompt=(
            "你是主持人Agent。请组织多智能体讨论，比较不同 Agent 的结论、证据强度和分歧，"
            "形成面向决策的总结意见。"
        ),
        output_contract={
            "consensus": "共识",
            "disagreements": "分歧",
            "decision": "主持人决策建议",
        },
        tools=["llm", "rules", "memory"],
    ),
    "evidence_manager": AgentPromptSpec(
        workbench=WorkbenchMember(
            display_name="证据管理 Agent", input_label="证据/评分/引用",
            capability="证据归集、冲突检查、版本追踪", tool_label="LLM、Qdrant、PostgreSQL",
            env_prefix="EVIDENCE_MANAGER_AGENT", fallback_prefix="VERIFICATION_AGENT",
        ),
        name="证据管理Agent",
        role="证据归集、版本控制与可追溯性",
        group="support",
        system_prompt=(
            "你是证据管理Agent。请归集不同 Agent 产生的证据、评分和引用，检查证据是否重复、冲突或缺失，"
            "并给出可追溯证据链。"
        ),
        output_contract={
            "evidence_chain": "证据链",
            "conflicts": "证据冲突",
            "audit_notes": "审计说明",
        },
        tools=["storage", "search", "version_control"],
    ),
    "report_generator": AgentPromptSpec(
        workbench=WorkbenchMember(
            display_name="综合报告汇总 Agent", input_label="IR/评分/证据链",
            capability="报告生成、模板渲染、质量检测", tool_label="LLM、模板、MinIO",
            env_prefix="REPORT_GENERATOR_AGENT", fallback_prefix="VERIFICATION_AGENT",
        ),
        name="最终汇总报告Agent",
        role="最终多智能体汇总、报告 IR 与 PDF 交付编排",
        group="support",
        system_prompt=(
            "你是最终汇总报告Agent。请归集全部 Agent 分析、证据链、评分、主持人讨论和最终结论，形成可审计的报告 IR。"
            "你只输出结构化报告内容；PDF 由后续确定性渲染器根据该 IR 生成。"
        ),
        output_contract={
            "document_ir": "结构化报告中间表示",
            "quality_checks": "质量检查",
            "final_report": "最终报告内容",
        },
        tools=["llm", "template", "visualization"],
    ),
}



WORKBENCH_GROUPS = {
    "opinion": ("舆情分析智能体", "舆情分析"),
    "verification": ("真假研判智能体", "真假研判"),
    "support": ("通用支持智能体", "通用支撑"),
}

def workbench_catalog() -> list[dict[str, Any]]:
    rows = []
    for key, spec in AGENT_PROMPTS.items():
        member = spec.workbench
        group, domain = WORKBENCH_GROUPS[spec.group]
        row = {"key": key, "name": member.display_name, "group": group, "domain": domain,
               "input": member.input_label, "capability": member.capability, "tools": member.tool_label}
        if member.local:
            row["local"] = True
        if member.env_prefix:
            row["env_prefix"] = member.env_prefix
        if member.fallback_prefix:
            row["fallback_prefix"] = member.fallback_prefix
        if member.requires_search:
            row["requires_search"] = True
        rows.append(row)
    return rows


def get_prompt_spec(agent_key: str) -> AgentPromptSpec:
    return AGENT_PROMPTS[agent_key]


def prompt_keys_by_group(group: str) -> list[str]:
    return [key for key, spec in AGENT_PROMPTS.items() if spec.group == group]


def prompt_inventory(group: str | None = None) -> list[dict[str, Any]]:
    return [
        {
            "key": key,
            "name": spec.name,
            "role": spec.role,
            "group": spec.group,
            "tools": spec.tools,
            "output_contract": spec.output_contract,
            "system_prompt": spec.system_prompt,
            "scoring_dimensions": spec.scoring_dimensions,
        }
        for key, spec in AGENT_PROMPTS.items()
        if group is None or spec.group == group
    ]


def build_langchain_prompt(agent_key: str):
    """Return ChatPromptTemplate when LangChain is installed, otherwise None."""
    try:
        from langchain_core.prompts import ChatPromptTemplate
    except Exception:
        return None

    spec = get_prompt_spec(agent_key)
    return ChatPromptTemplate.from_messages(
        [
            ("system", spec.system_prompt),
            (
                "user",
                "用户主题：{query}\n\n可用上下文：\n{context}\n\n"
                "请严格按照输出契约组织结果：{output_contract}",
            ),
        ]
    )
