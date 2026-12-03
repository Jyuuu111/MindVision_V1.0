from __future__ import annotations

from collections import Counter
from typing import Iterable


class InsightEngineAdapter:
    """Aggregate MindVision records into dashboard-friendly insight summaries."""

    def summarize(self, contents: Iterable[dict], risks: Iterable[dict]) -> dict:
        content_list = list(contents)
        risk_list = list(risks)
        level_counter = Counter(r.get("risk_level", "L1") for r in risk_list)
        type_counter: Counter[str] = Counter()
        for risk in risk_list:
            type_counter.update(risk.get("risk_types") or [])

        return {
            "status": "ok",
            "content_total": len(content_list),
            "risk_total": len(risk_list),
            "high_risk_total": level_counter.get("L3", 0) + level_counter.get("L4", 0),
            "risk_level_distribution": dict(level_counter),
            "risk_type_distribution": dict(type_counter),
            "summary": self._summary_sentence(level_counter, type_counter),
            "source_reference": "services/insight-service/app/insight_engine",
        }

    def _summary_sentence(self, levels: Counter, types: Counter) -> str:
        high = levels.get("L3", 0) + levels.get("L4", 0)
        main_type = types.most_common(1)[0][0] if types else "normal"
        return f"当前高风险内容 {high} 条，主要风险类型为 {main_type}。"

    def capabilities(self) -> dict:
        return {
            "name": "InsightEngine",
            "source_path": "services/insight-service/app/insight_engine",
            "features": ["sentiment analyzer", "keyword optimizer", "insight reports", "collaboration context aggregation"],
            "mvp_mode": "aggregate-adapter",
        }
