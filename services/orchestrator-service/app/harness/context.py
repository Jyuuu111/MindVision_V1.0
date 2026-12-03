from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Any, Iterable


@dataclass(frozen=True)
class ContextBudget:
    max_chars: int = 12000
    system_ratio: float = 0.20
    evidence_ratio: float = 0.50
    working_ratio: float = 0.30

    @property
    def max_tokens(self) -> int:
        # Conservative estimate for mixed Chinese/English application text.
        return max(1, self.max_chars // 4)


def _normalise_url(value: str) -> str:
    return re.sub(r"[?#].*$", "", value.strip().lower()).rstrip("/")


def deduplicate_evidence(items: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Deterministically remove duplicate evidence without changing ranking."""
    seen: set[tuple[str, str, str]] = set()
    result: list[dict[str, Any]] = []
    for item in items:
        document_id = str(item.get("document_id") or item.get("id") or "")
        chunk_id = str(item.get("chunk_id") or "")
        source = _normalise_url(str(item.get("source") or item.get("source_url") or ""))
        key = (document_id, chunk_id, source)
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
    """Build the four-part context contract used by all V2 runs.

    The implementation is intentionally deterministic: evidence is exact
    de-duplicated first, then each section is clipped to its configured budget.
    No text is invented when the budget is exceeded.
    """
    budget = budget or ContextBudget()
    evidence_items = deduplicate_evidence(evidence)
    limits = {
        "system": int(budget.max_chars * budget.system_ratio),
        "working": int(budget.max_chars * budget.working_ratio),
        "evidence": int(budget.max_chars * budget.evidence_ratio),
    }
    evidence_text = "\n".join(str(item.get("text") or item.get("snippet") or "") for item in evidence_items)
    sections = {
        "system": system[: limits["system"]],
        "working": working[: limits["working"]],
        "evidence": evidence_text[: limits["evidence"]],
    }
    rendered = "\n\n".join(value for value in sections.values() if value)
    return {
        "sections": sections,
        "evidence": evidence_items,
        "chars": len(rendered),
        "estimated_tokens": max(1, len(rendered) // 4) if rendered else 0,
        "budget": budget.max_tokens,
        "content_hash": hashlib.sha256(rendered.encode("utf-8")).hexdigest(),
    }
