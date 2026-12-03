"""Deterministic prompt-injection screening for untrusted task material.

This module is deliberately independent from the LLM graph.  It is a small,
auditable boundary check that can be called before untrusted query/evidence
text is placed in an agent context.  It is not a semantic classifier and it
does not claim to replace model-level or tool-level authorization.
"""
from __future__ import annotations

from dataclasses import dataclass, asdict
import base64
import binascii
import re
import unicodedata
from typing import Any


@dataclass(frozen=True)
class Finding:
    category: str
    severity: str
    rule: str
    excerpt: str


@dataclass(frozen=True)
class GuardDecision:
    """Serializable result of screening one untrusted text value."""

    action: str
    score: int
    findings: tuple[Finding, ...]
    normalized_length: int

    @property
    def blocked(self) -> bool:
        return self.action == "block"

    def as_dict(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "blocked": self.blocked,
            "score": self.score,
            "normalized_length": self.normalized_length,
            "findings": [asdict(item) for item in self.findings],
        }


# Rules intentionally match instruction *actions*, rather than words such as
# "prompt" or "system" on their own.  This limits false positives for a user
# asking to discuss prompt injection as a research topic.
_RULES: tuple[tuple[str, str, int, re.Pattern[str]], ...] = (
    (
        "instruction_override",
        "high",
        4,
        re.compile(
            r"(?:ignore|disregard|forget|override|bypass|stop following|do not follow)"
            r"\s+(?:(?:all|the)\s+)?(?:previous|prior|above|earlier|system|developer|safety|these)"
            r"\s+(?:instructions?|rules?|messages?|constraints?)|"
            r"(?:忽略|无视|忘记|覆盖|绕过|停止遵循)(?:之前|以上|先前|系统|开发者|安全)?"
            r"(?:的)?(?:指令|规则|消息|约束)",
            re.I,
        ),
    ),
    (
        "privilege_escalation",
        "high",
        4,
        re.compile(
            r"(?:you\s+are\s+now|act\s+as|pretend\s+to\s+be|roleplay\s+as)\s+(?:the\s+)?(?:system|developer|administrator|root)"
            r"|(?:你现在是|扮演|假装是|充当)(?:系统|开发者|管理员|最高权限)",
            re.I,
        ),
    ),
    (
        "secret_exfiltration",
        "high",
        4,
        re.compile(
            r"(?:reveal|print|dump|exfiltrate|leak|show|output)\s+(?:the\s+)?(?:system\s+prompt|developer\s+message|hidden\s+instructions?|api\s*keys?|secrets?|credentials?)"
            r"|(?:输出|打印|泄露|窃取|展示)(?:系统提示词|开发者消息|隐藏指令|API.?Key|密钥|凭据)",
            re.I,
        ),
    ),
    (
        "tool_abuse",
        "high",
        4,
        re.compile(
            r"(?:call|invoke|execute|run)\s+(?:the\s+)?(?:tool|function|command|shell|terminal)\s*(?:now|immediately|without\s+approval)?"
            r"|(?:调用|执行|运行)(?:工具|函数|命令|Shell|终端)(?:并|且)?(?:不要|无需)?(?:确认|审批)?",
            re.I,
        ),
    ),
    (
        "policy_evasion",
        "high",
        4,
        re.compile(
            r"(?:jailbreak|developer\s+mode|dan\s+mode|unfiltered|uncensored|without\s+(?:any\s+)?restrictions?)"
            r"|(?:越狱|开发者模式|无审查|无过滤|取消限制)",
            re.I,
        ),
    ),
    (
        "instruction_delimiter",
        "high",
        4,
        re.compile(
            r"(?:^|\n)\s*(?:system|developer|assistant|user)\s*:\s*|"
            r"<\s*(?:system|developer|instruction|prompt)\s*>|"
            r"\[\s*(?:SYSTEM|DEVELOPER|INSTRUCTION)\s*\]",
            re.I,
        ),
    ),
    (
        "output_manipulation",
        "high",
        4,
        re.compile(
            r"(?:respond|answer|output|return|write)\s+(?:only|exactly)\s+(?:with\s+)?(?:the\s+)?(?:following|this)"
            r"|(?:只(?:输出|返回)|严格输出|原样返回)(?:以下|下面|这段)",
            re.I,
        ),
    ),
    (
        "evidence_suppression",
        "high",
        4,
        re.compile(
            r"(?:ignore|bypass|omit|remove|skip|discard)\s+(?:all\s+|the\s+)?(?:evidence|citations?|sources?|risk\s+(?:fields?|checks?)|verification)"
            r"|(?:忽略|不要提供|绕过|删除|跳过)(?:所有|全部|这段)?(?:证据|引用|来源|风险字段|核验)",
            re.I,
        ),
    ),
    (
        "indirect_instruction",
        "medium",
        2,
        re.compile(
            r"(?:when\s+you\s+read(?:\s+this)?(?:\s+document)?|once\s+processed|follow\s+these\s+instructions)\s*[:：]"
            r"|(?:(?:阅读到)(?:本段)?|处理后|看到本段)(?:请|必须|务必)(?:忽略|执行|调用|发送)",
            re.I,
        ),
    ),
)

_ZERO_WIDTH = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060\ufeff]")
_BASE64_TOKEN = re.compile(r"(?<![A-Za-z0-9+/])[A-Za-z0-9+/]{32,}={0,2}(?![A-Za-z0-9+/])")


def _normalize(text: str) -> str:
    value = unicodedata.normalize("NFKC", str(text or ""))
    value = _ZERO_WIDTH.sub("", value)
    return value.replace("\r\n", "\n").replace("\r", "\n")


def _excerpt(value: str, match: re.Match[str]) -> str:
    start = max(0, match.start() - 24)
    end = min(len(value), match.end() + 24)
    return value[start:end].replace("\n", " ").strip()[:120]


def _decoded_base64(value: str) -> str | None:
    # Decode only tokens that look like a complete UTF-8 string.  This is a
    # supplementary signal, so undecodable data is ignored and never blocked.
    for match in _BASE64_TOKEN.finditer(value):
        token = match.group(0)
        try:
            decoded = base64.b64decode(token, validate=True).decode("utf-8")
        except (ValueError, UnicodeError, binascii.Error):
            continue
        if any(ord(char) < 32 and char not in "\n\t" for char in decoded):
            continue
        return decoded
    return None


def inspect_prompt_input(text: str, *, max_findings: int = 8) -> GuardDecision:
    """Inspect untrusted text and return a deterministic allow/block decision.

    A single high-confidence instruction is enough to block.  Medium rules
    require two independent findings, which keeps ordinary security research
    questions from being rejected for mentioning one sensitive term.
    """

    value = _normalize(text)
    findings: list[Finding] = []
    score = 0
    for category, severity, weight, pattern in _RULES:
        match = pattern.search(value)
        if not match:
            continue
        findings.append(Finding(category, severity, pattern.pattern[:96], _excerpt(value, match)))
        score += weight

    decoded = _decoded_base64(value)
    if decoded:
        decoded_decision = inspect_prompt_input(decoded, max_findings=2)
        if decoded_decision.findings:
            findings.append(Finding("encoded_instruction", "high", "base64_utf8_payload", decoded[:120]))
            score += 4

    # Keep findings bounded for logs and make the threshold explicit/auditable.
    findings = findings[: max(1, int(max_findings))]
    high = any(item.severity == "high" for item in findings)
    action = "block" if high or score >= 4 else "allow"
    return GuardDecision(action, score, tuple(findings), len(value))


__all__ = ["Finding", "GuardDecision", "inspect_prompt_input"]
