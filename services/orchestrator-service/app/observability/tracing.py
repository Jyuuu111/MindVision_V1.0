from __future__ import annotations

from dataclasses import dataclass, field
from time import perf_counter
from typing import Any


@dataclass
class RunTrace:
    run_id: str
    trace_id: str
    attributes: dict[str, Any] = field(default_factory=dict)
    spans: list[dict[str, Any]] = field(default_factory=list)

    def span(self, name: str, **attributes: Any):
        return _Span(self, name, attributes)


class _Span:
    def __init__(self, trace: RunTrace, name: str, attributes: dict[str, Any]) -> None:
        self.trace, self.name, self.attributes = trace, name, attributes
        self.started = 0.0

    def __enter__(self):
        self.started = perf_counter()
        return self

    def __exit__(self, exc_type, exc, _tb):
        self.trace.spans.append({
            "name": self.name,
            "latency_ms": round((perf_counter() - self.started) * 1000, 3),
            "status": "error" if exc else "ok",
            **self.attributes,
        })


def start_trace(run_id: str, trace_id: str, **attributes: Any) -> RunTrace:
    return RunTrace(run_id, trace_id, attributes)
