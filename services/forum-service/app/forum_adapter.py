from __future__ import annotations

import os
import re
from datetime import datetime
from typing import Any


class ForumEngineAdapter:
    """Forum host adapter for BettaFish-style multi-agent discussion."""

    def moderate(self, risk: dict) -> dict:
        score = int(risk.get("risk_score") or 0)
        level = risk.get("risk_level") or "L1"
        evidence_count = len(risk.get("evidence") or [])
        if level in {"L3", "L4"} or score >= 65:
            host_action = "升级人工复核，并要求补充权威来源核验。"
        elif evidence_count:
            host_action = "安排运营抽查，持续观察传播扩散。"
        else:
            host_action = "保持自动监测。"
        return {
            "risk_id": risk.get("id"),
            "host_summary": f"风险等级 {level}，证据 {evidence_count} 条。",
            "host_action": host_action,
            "source_reference": "services/forum-service/app/forum_engine",
        }

    def host_discussion(self, turns: list[dict[str, Any]], query: str = "") -> dict[str, Any]:
        """Generate a host synthesis from Query/Media/Insight agent turns."""
        parsed = self._parse_turns(turns)
        fallback = self._fallback_host_speech(parsed, query)
        if not self._configured():
            return {
                "status": "config_required",
                "host": "ForumEngine",
                "required": ["FORUM_HOST_API_KEY", "FORUM_HOST_BASE_URL", "FORUM_HOST_MODEL_NAME"],
                "speech": fallback,
                "parsed_turns": parsed,
            }

        try:
            from openai import OpenAI
        except ImportError:
            return {
                "status": "dependency_missing",
                "host": "ForumEngine",
                "required_package": "openai",
                "speech": fallback,
                "parsed_turns": parsed,
            }

        try:
            client_kwargs: dict[str, Any] = {
                "api_key": os.getenv("FORUM_HOST_API_KEY", ""),
                "max_retries": 0,
            }
            base_url = os.getenv("FORUM_HOST_BASE_URL", "https://api.openai.com/v1")
            if base_url:
                client_kwargs["base_url"] = base_url
            client = OpenAI(**client_kwargs)
            response = client.chat.completions.create(
                model=os.getenv("FORUM_HOST_MODEL_NAME", "gpt-4o-mini"),
                messages=[
                    {"role": "system", "content": self._system_prompt()},
                    {"role": "user", "content": self._user_prompt(parsed, query)},
                ],
                temperature=0.4,
                top_p=0.9,
                timeout=float(os.getenv("FORUM_HOST_REQUEST_TIMEOUT", "1800")),
            )
            speech = response.choices[0].message.content if response.choices else ""
            return {
                "status": "ok",
                "host": "ForumEngine",
                "model": os.getenv("FORUM_HOST_MODEL_NAME", "gpt-4o-mini"),
                "speech": self._format_speech(speech) or fallback,
                "parsed_turns": parsed,
            }
        except Exception as exc:
            return {
                "status": "error",
                "host": "ForumEngine",
                "error": str(exc),
                "speech": fallback,
                "parsed_turns": parsed,
            }

    def build_forum_log(self, turns: list[dict[str, Any]], host_speech: str | None = None) -> str:
        lines: list[str] = []
        for turn in turns:
            timestamp = turn.get("timestamp") or datetime.utcnow().strftime("%H:%M:%S")
            speaker = (turn.get("agent") or "AGENT").upper()
            content = self._stringify(turn.get("summary") or turn.get("output") or "")
            lines.append(f"[{timestamp}] [{speaker}] {content}")
        if host_speech:
            lines.append(f"[{datetime.utcnow().strftime('%H:%M:%S')}] [HOST] {host_speech}")
        return "\n".join(lines)

    def capabilities(self) -> dict:
        return {
            "name": "ForumEngine",
            "source_path": "services/forum-service/app/forum_engine",
            "features": [
                "agent log monitor",
                "host moderation",
                "multi-agent discussion traces",
                "OpenAI-compatible host synthesis",
            ],
            "mvp_mode": "llm-host-ready" if self._configured() else "host-config-required",
        }

    @staticmethod
    def _configured() -> bool:
        return bool(os.getenv("FORUM_HOST_API_KEY") and os.getenv("FORUM_HOST_MODEL_NAME"))

    @staticmethod
    def _parse_turns(turns: list[dict[str, Any]]) -> list[dict[str, str]]:
        parsed: list[dict[str, str]] = []
        for turn in turns:
            agent = str(turn.get("agent") or "AGENT").upper()
            if agent not in {"QUERY", "MEDIA", "INSIGHT"}:
                continue
            parsed.append(
                {
                    "agent": agent,
                    "role": str(turn.get("role") or ""),
                    "summary": ForumEngineAdapter._stringify(turn.get("summary") or turn.get("output") or ""),
                    "status": str(turn.get("status") or ""),
                    "timestamp": str(turn.get("timestamp") or ""),
                }
            )
        return parsed

    @staticmethod
    def _fallback_host_speech(parsed: list[dict[str, str]], query: str) -> str:
        if not parsed:
            return "主持人总结：当前没有可用的 Agent 发言，建议先补齐 Query、Media、Insight 三类证据。"
        agents = ", ".join(item["agent"] for item in parsed)
        statuses = ", ".join(f"{item['agent']}={item['status'] or 'unknown'}" for item in parsed)
        return (
            f"主持人总结：本轮围绕“{query or '舆情主题'}”收到了 {agents} 的发言。"
            f"当前运行状态为 {statuses}。建议优先核对三类信息是否互相印证："
            "一是外部搜索证据，二是媒体传播线索，三是本地内容与风险聚合结论。"
            "如果任一 Agent 返回 config_required，需要先补齐对应 API key 或模型配置。"
        )

    @staticmethod
    def _system_prompt() -> str:
        return (
            "你是 MindVision/BettaFish 多 Agent 舆情分析系统的论坛主持人。"
            "你需要综合 QUERY、MEDIA、INSIGHT 三个 Agent 的发言，梳理事实链、对比观点、"
            "指出冲突和缺口，并给出下一轮工具调用和报告写作建议。保持中文、客观、结构清晰。"
        )

    @staticmethod
    def _user_prompt(parsed: list[dict[str, str]], query: str) -> str:
        speeches = "\n\n".join(
            f"[{item['timestamp']}] {item['agent']} status={item['status']} role={item['role']}\n{item['summary']}"
            for item in parsed
        )
        return (
            f"主题：{query or '舆情风险'}\n\n"
            f"Agent 发言：\n{speeches}\n\n"
            "请按四段输出：1. 事件与证据链梳理；2. 三个 Agent 的共识与分歧；"
            "3. 风险趋势和信息缺口；4. 下一轮搜索、媒体分析、洞察聚合和报告写作建议。"
        )

    @staticmethod
    def _format_speech(speech: str | None) -> str:
        cleaned = re.sub(r"\n{3,}", "\n\n", speech or "")
        return cleaned.strip().strip("\"'")

    @staticmethod
    def _stringify(value: Any) -> str:
        if value is None:
            return ""
        if isinstance(value, str):
            return value
        if isinstance(value, dict):
            parts = []
            for key in ("report", "summary", "answer", "message", "error", "status"):
                if value.get(key):
                    parts.append(f"{key}: {value[key]}")
            if not parts and value.get("results"):
                parts.append(f"results: {len(value.get('results') or [])}")
            return "\n".join(parts) or str(value)
        return str(value)
