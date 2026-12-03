"""Deterministic context budgeting for V2 runs.

This module deliberately does not depend on an LLM.  It makes the context
contract observable and testable before a provider is available.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Any, Iterable


@dataclass(frozen=True)
class ContextBudget:
    max_chars: int = 12_000
    system_ratio: float = 0.20
    evidence_ratio: float = 0.50
    working_ratio: float = 0.30

    @property
    def max_tokens(self) -> int:
        return max(1, self.max_chars // 4)


def _source_key(value: str) -> str:
    return re.sub(r"[?#].*$", "", value.strip().lower()).rstrip("/")


def deduplicate_evidence(items: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Remove duplicate evidence while preserving retrieval order."""
    seen: set[tuple[str, str, str]] = set()
    result: list[dict[str, Any]] = []
    for item in items:
        key = (
            str(item.get("document_id") or item.get("id") or ""),
            str(item.get("chunk_id") or ""),
            _source_key(str(item.get("source") or item.get("source_url") or "")),
        )
        if key in seen:
            continue
        seen.add(key)
        result.append(dict(item))
    return result


def compact_context(
    *,
    system: str = "",
    working: str = "",
    evidence: Iterable[dict[str, Any]] = (),
    budget: ContextBudget | None = None,
) -> dict[str, Any]:
    """Clip system/working/evidence sections to one deterministic budget."""
    budget = budget or ContextBudget()
    limits = {
        "system": int(budget.max_chars * budget.system_ratio),
        "working": int(budget.max_chars * budget.working_ratio),
        "evidence": int(budget.max_chars * budget.evidence_ratio),
    }
    evidence_items = deduplicate_evidence(evidence)
    evidence_text = "\n".join(
        str(item.get("text") or item.get("snippet") or item.get("content") or "")
        for item in evidence_items
    )
    sections = {
        "system": str(system)[: limits["system"]],
        "working": str(working)[: limits["working"]],
        "evidence": evidence_text[: limits["evidence"]],
    }
    rendered = "\n\n".join(value for value in sections.values() if value)
    return {
        "sections": sections,
        "evidence": evidence_items,
        "chars": len(rendered),
        "estimated_tokens": len(rendered) // 4 if rendered else 0,
        "budget_tokens": budget.max_tokens,
        "content_hash": hashlib.sha256(rendered.encode("utf-8")).hexdigest(),
    }
