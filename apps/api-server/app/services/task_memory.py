"""Conversation-scoped instructions and evidence retained outside the model window."""
import re

from sqlalchemy import ForeignKey, JSON, select
from sqlalchemy.orm import Mapped, mapped_column

from app.db.models import AssistantTurn, Base
from app.services.assistant_brain import _provided_material, _request_text


class ConversationMemory(Base):
    __tablename__ = "assistant_task_memory"
    conversation_id: Mapped[str] = mapped_column(ForeignKey("assistant_conversation.id"), primary_key=True)
    data: Mapped[dict] = mapped_column(JSON, default=dict)


def references_prior(text):
    return bool(re.search(r"刚才|沿用|上述|上[轮次述]|前[述面]|此前|接着|继续|之前|这些材料|这批|这两|上份|同一批", _request_text(text)))


def supplied(text):
    # Preserve provenance when a user pastes a labelled source on one line.
    rows = []
    for line in text.splitlines():
        m = re.match(r"\s*(?:来源|材料|原文)\s*[0-9A-Z一二三甲乙丙]*\s*[：:]\s*(.+)", line)
        if m:
            field = m[1].strip()
            url = re.search(r"https?://[^\s<>，。；）\]]+", field)
            excerpt = field.replace(url[0], "").strip(" \t|｜：:") if url else field
            if excerpt:
                rows.append({"title": "用户提供的材料 " + str(len(rows) + 1), "excerpt": excerpt[:8000],
                             **({"url": url[0]} if url else {})})
    return rows[:12] or _provided_material(text)


def update_memory(old, prompt):
    result = dict(old)
    instructions = _request_text("\n".join(line for line in prompt.splitlines()
                          if not re.match(r"^\s*(?:材料|来源|原文)\s*[0-9A-Z一二三甲乙丙]*\s*[：:]", line)))
    if re.search(r"(?:只|仅|只允许|限于).{0,8}(?:我[给提]|用户[给提]|指定材料|现有材料|这些材料|上述材料|所给材料|给定材料|所附材料)|provided.only", instructions, re.I):
        result["evidence_policy"] = "provided_only"
    elif re.search(r"(?:不(?:要|能|许|得|用)?|禁止|无需|不要再)\s*(?:对外搜索|外网检索|联网)|(?:仅|只).{0,4}平台", instructions):
        if result.get("evidence_policy") != "provided_only":
            result["evidence_policy"] = "platform"
    elif re.search(r"(?:允许|可以|请|用|需要|启用|开启|帮我)(?:去)?联网|联网(?:搜索|检索|查找)", instructions):
        result["evidence_policy"] = "web"
    if re.search(r"管理层|管理人员|决策者|领导", instructions):
        result["audience"] = "管理人员"
    elif re.search(r"面向公众|写给公众|面向读者", instructions):
        result["audience"] = "公众"
    if re.search(r"(?:不用|不必|无需|取消)(?:我|人工)?(?:审批|确认)|可以直接执行", instructions):
        result.pop("require_human_review", None)
    elif re.search(r"等我(?:审批|批准|确认)|(?:审批|批准|确认)(?:之?后|通过后|后再)(?:再)?(?:运行|执行)|先.{0,8}(?:给我审批|让我确认)", instructions):
        result["require_human_review"] = True
    evidence = supplied(prompt)
    if evidence:
        if re.search(r"补充|追加|再加", instructions):
            evidence = list(result.get("sources", [])) + evidence
        unique = {(r.get("url", ""), r["excerpt"]): r for r in evidence}
        result["sources"] = list(unique.values())[-12:]
    elif re.search(r"另一个事件|换个专题|新的主题|换个事件|改为分析", instructions):
        result.pop("sources", None)
    return result


def remember(db, cid, prompt):
    row = db.get(ConversationMemory, cid)
    if row is None:
        value = {}
        for text in db.scalars(select(AssistantTurn.prompt).where(AssistantTurn.conversation_id == cid)
                               .order_by(AssistantTurn.created_at, AssistantTurn.id)):
            value = update_memory(value, text)
        row = ConversationMemory(conversation_id=cid)
        db.add(row)
    else:
        value = row.data
    row.data = update_memory(value, prompt)


def context(db, cid, prompt):
    row = db.get(ConversationMemory, cid)
    memory = dict(row.data) if row else update_memory({}, prompt)
    if not supplied(prompt) and not references_prior(prompt):
        memory.pop("sources", None)
    return memory
