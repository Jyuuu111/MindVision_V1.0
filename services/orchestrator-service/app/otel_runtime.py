"""Low-overhead tracing bridge.

The runtime always records local spans.  OpenTelemetry export is opt-in via
``OTEL_ENABLED=1`` so local development and benchmarks never make network
requests to a collector.
"""
from __future__ import annotations

import os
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
    def __init__(self, trace: RunTrace, name: str, attributes: dict[str, Any]):
        self.trace, self.name, self.attributes = trace, name, attributes
        self.started = 0.0

    def __enter__(self):
        self.started = perf_counter()
        return self

    def __exit__(self, exc_type, exc, _tb):
        self.trace.spans.append(
            {
                "name": self.name,
                "latency_ms": round((perf_counter() - self.started) * 1000, 3),
                "status": "error" if exc else "ok",
                **self.attributes,
            }
        )


def start_trace(run_id: str, trace_id: str, **attributes: Any) -> RunTrace:
    """Create a trace and optionally initialize an OTel provider.

    Provider setup is intentionally best-effort: a missing exporter must not
    make the orchestration API unavailable.
    """
    if os.getenv("OTEL_ENABLED", "0") == "1":
        try:
            from opentelemetry import trace

            trace.get_tracer("mindvision.harness")
        except Exception:
            pass
    return RunTrace(run_id, trace_id, attributes)
