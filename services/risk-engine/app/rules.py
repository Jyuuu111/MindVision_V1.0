from __future__ import annotations

from dataclasses import dataclass

try:
    from sentiment_adapter import SentimentAdapter
except Exception:  # pragma: no cover - optional adapter path
    SentimentAdapter = None


@dataclass(frozen=True)
class Rule:
    name: str
    risk_type: str
    keywords: tuple[str, ...]
    weight: int
    reason: str


RULES = [
    Rule("rumor_claim", "rumor", ("网传", "据说", "内部消息", "未经证实", "爆料"), 22, "命中疑似未证实消息表达"),
    Rule("panic_incitement", "panic_incitement", ("封锁", "囤货", "抢购", "恐慌", "立即转发"), 30, "命中恐慌传播或煽动性表达"),
    Rule("public_safety", "public_safety", ("严重异常", "伤亡", "爆炸", "污染", "中毒"), 26, "命中公共安全相关风险词"),
    Rule("financial_risk", "financial_risk", ("暴雷", "挤兑", "崩盘", "跑路"), 24, "命中金融或经营风险词"),
]


def _level(score: int) -> str:
    if score >= 85:
        return "L4"
    if score >= 65:
        return "L3"
    if score >= 35:
        return "L2"
    return "L1"


def analyze_text(content_id: str, text: str, title: str = "") -> dict:
    target = f"{title}\n{text}".strip()
    evidence: list[dict] = []
    risk_types: list[str] = []
    score = 8
    sentiment = SentimentAdapter().analyze(target) if SentimentAdapter else {"sentiment_label": "neutral", "confidence": 0.0}

    for rule in RULES:
        hits = [kw for kw in rule.keywords if kw in target]
        if not hits:
            continue
        score += rule.weight + min(len(hits) - 1, 3) * 4
        if rule.risk_type not in risk_types:
            risk_types.append(rule.risk_type)
        first_hit = hits[0]
        idx = target.find(first_hit)
        start = max(idx - 18, 0)
        end = min(idx + len(first_hit) + 36, len(target))
        evidence.append(
            {
                "modality": "text",
                "rule": rule.name,
                "reason": rule.reason,
                "snippet": target[start:end],
                "matched_keywords": hits,
            }
        )

    score = min(score, 98)
    if sentiment.get("sentiment_label") == "negative":
        score = min(98, score + 6)
        if "negative_sentiment" not in risk_types:
            risk_types.append("negative_sentiment")
        evidence.append(
            {
                "modality": "text",
                "rule": "sentiment_signal",
                "reason": "命中负向情绪信号",
                "snippet": target[:90],
                "sentiment": sentiment,
            }
        )
    confidence = min(0.98, 0.45 + len(evidence) * 0.13)
    level = _level(score)
    action = {
        "L1": "持续观察",
        "L2": "建议运营人员抽查",
        "L3": "建议人工复核并关注传播范围",
        "L4": "建议立即人工复核并升级处置",
    }[level]
    explanation = "规则引擎依据关键词、表达强度、公共安全语义和迁移的情感分析能力进行加权评分；LLM 分类接口已预留。"

    return {
        "content_id": content_id,
        "risk_score": score,
        "risk_level": level,
        "risk_types": risk_types or ["normal"],
        "confidence": round(confidence, 2),
        "evidence": evidence,
        "suggested_action": action,
        "model_explanation": explanation,
        "sentiment": sentiment,
    }
