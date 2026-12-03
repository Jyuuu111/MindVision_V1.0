from __future__ import annotations

import html
from datetime import datetime
from typing import Any


def generate_content_risk_report(content: dict[str, Any], risk: dict[str, Any] | None) -> dict[str, str]:
    risk = risk or {
        "risk_score": 0,
        "risk_level": "L1",
        "risk_types": ["unanalyzed"],
        "confidence": 0,
        "evidence": [],
        "suggested_action": "请先触发风险分析",
        "model_explanation": "尚未生成风险分析。",
    }
    title = f"{content.get('title') or '内容'} 风险报告"
    evidence_lines = []
    for idx, item in enumerate(risk.get("evidence") or [], start=1):
        evidence_lines.append(
            f"{idx}. **{item.get('reason', '证据')}**\n"
            f"   - 片段：{item.get('snippet', '')}\n"
            f"   - 规则：{item.get('rule', '-')}"
        )
    if not evidence_lines:
        evidence_lines.append("暂无命中证据。")

    markdown = f"""# {title}

生成时间：{datetime.utcnow().isoformat(timespec='seconds')}Z

## 内容概览

- 平台：{content.get('platform')}
- 类型：{content.get('content_type')}
- 作者：{content.get('author_name') or '-'}
- 来源：{content.get('source_url') or '-'}

## 风险结论

- 风险分：{risk.get('risk_score')}
- 风险等级：{risk.get('risk_level')}
- 风险类型：{', '.join(risk.get('risk_types') or [])}
- 置信度：{risk.get('confidence')}
- 建议动作：{risk.get('suggested_action')}

## 证据

{chr(10).join(evidence_lines)}

## 模型与规则解释

{risk.get('model_explanation')}

## 原文

> {content.get('text', '').replace(chr(10), chr(10) + '> ')}
"""
    body = html.escape(markdown).replace("\n", "<br />")
    report_html = f'<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>{html.escape(title)}</title><body>{body}</body></html>'
    return {"title": title, "markdown": markdown, "html": report_html}
