"""Read operational facts from the same durable attempts that produced the report."""
import json
import math
import os
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from time import monotonic
from urllib.parse import urlsplit

_active = ContextVar("professional_model_receipts", default=None)


@contextmanager
def capture():
    receipts = []
    token = _active.set(receipts)
    try:
        yield receipts
    finally:
        _active.reset(token)


def _fee(conn, usage):
    if getattr(conn, "is_local", False):
        return 0.0
    # Operators may supply an agreed flat CNY tariff per million tokens.
    # Leave tiered plans and unconfigured providers unpriced.
    try:
        plans = json.loads(os.environ.get("MINDVISION_MODEL_TARIFFS_CNY", "{}"))
        tariff = plans[(urlsplit(conn.url).hostname or "") + "/" + conn.model]
        inp, out = usage["input_tokens"], usage["output_tokens"]
        cache = usage.get("cached_input_tokens", 0)
        rates = [float(tariff[k]) for k in ("input", "output")]
        cached_rate = float(tariff.get("cached_input", rates[0]))
        if not all(math.isfinite(v) and v >= 0 for v in [*rates, cached_rate]) or cache > inp:
            return None
        return round(((inp - cache) * rates[0] + cache * cached_rate + out * rates[1]) / 1_000_000, 9)
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
        return None


@contextmanager
def model_request(conn):
    """Observe a single dispatch. No prompts, keys or endpoint paths are recorded."""
    receipts = _active.get()
    row = {}
    if receipts is not None:
        row.update(model=conn.model, local=bool(getattr(conn, "is_local", False)), response_received=False)
        receipts.append(row)
    started = monotonic()
    try:
        yield row
    finally:
        if receipts is not None:
            row["duration_ms"] = round((monotonic() - started) * 1000)
            row["estimated_api_cny"] = _fee(conn, row)


def model_response(row, response):
    row["response_received"] = True
    usage = getattr(response, "usage", None)
    details = getattr(usage, "prompt_tokens_details", None)
    for key, value in (("input_tokens", getattr(usage, "prompt_tokens", None)),
                       ("output_tokens", getattr(usage, "completion_tokens", None)),
                       ("cached_input_tokens", getattr(details, "cached_tokens", None))):
        if type(value) is int and value >= 0:
            row[key] = value


def _stamp(value):
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if not isinstance(value, datetime):
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _ms(start, end):
    a, b = _stamp(start), _stamp(end)
    return max(0, round((b - a).total_seconds() * 1000)) if a and b else None


def summarize(run):
    now = datetime.now(timezone.utc)
    usage = {"confirmed_calls": 0, "unknown_attempts": 0, "unmetered_responses": 0,
             "input_tokens": 0, "output_tokens": 0, "known_api_cny": 0.0,
             "unpriced_calls": 0, "local_calls": 0, "pending_attempts": 0}
    durations, incidents = [], []
    unobserved_ms = 0
    for step in run.steps:
        total_ms = 0
        previous_incident = None
        for entry in step.attempt_log or []:
            if not entry.get("attempt"):
                continue  # approvals and publication events have no execution interval
            end = entry.get("finished_at") or (now if entry.get("status") == "running" else None)
            if previous_incident is not None:
                previous_incident["retry_wait_ms"] = _ms(previous_incident["time"], entry.get("started_at"))
                previous_incident = None
            if entry.get("detected_at") and entry.get("last_seen_at"):
                unobserved_ms += _ms(entry["last_seen_at"], entry["detected_at"]) or 0
                end = entry["last_seen_at"]
            elif entry.get("status") == "interrupted" and "model_receipts" not in entry:
                # Older interruptions contain no last-live signal. A recovery timestamp
                # only bounds the attempt, and cannot establish member execution time.
                unobserved_ms += _ms(entry.get("started_at"), end) or 0
                end = None
            total_ms += _ms(entry.get("started_at"), end) or 0
            if entry.get("status") in ("failed", "interrupted"):
                previous_incident = {"step": step.label, "attempt": entry["attempt"], "status": entry["status"],
                                     "time": entry.get("detected_at") or entry.get("finished_at"),
                                     "error": entry.get("error") or ""}
                incidents.append(previous_incident)
            receipts = entry.get("model_receipts")
            if receipts is None:
                # Older rows may have a confirmed call count, but the budget debit
                # is not a usage or price receipt. A hard stop leaves the call unknown.
                calls = entry.get("model_calls")
                if isinstance(calls, int) and calls > 0:
                    usage["confirmed_calls"] += calls
                    usage["unmetered_responses"] += calls
                    usage["unpriced_calls"] += calls
                elif entry.get("status") == "running" and "output_token_limit" in entry:
                    usage["pending_attempts"] += 1
                elif calls is None and "output_token_limit" in entry:
                    usage["unknown_attempts"] += 1
                    if (getattr(run, "memory", None) or {}).get("model_profile") != "local_ollama":
                        usage["unpriced_calls"] += 1
            for receipt in receipts or []:
                if receipt.get("response_received"):
                    usage["confirmed_calls"] += 1
                    if receipt.get("local"):
                        usage["local_calls"] += 1
                    if "input_tokens" not in receipt or "output_tokens" not in receipt:
                        usage["unmetered_responses"] += 1
                else:
                    usage["unknown_attempts"] += 1
                for key in ("input_tokens", "output_tokens"):
                    usage[key] += receipt.get(key, 0)
                fee = receipt.get("estimated_api_cny")
                if fee is None:
                    usage["unpriced_calls"] += 1
                else:
                    usage["known_api_cny"] += fee
        if step.attempts:
            durations.append({"key": step.key, "label": step.label, "duration_ms": total_ms})
    usage["known_api_cny"] = round(usage["known_api_cny"], 9)
    report = next((s for s in run.steps if s.key == "report" and s.status == "completed"), None)
    snapshot = next((s.result for s in run.steps if s.key == "snapshot" and s.status == "completed"), {})
    sources = snapshot.get("sources") or []
    excerpt_chars = sum(len(row.get("excerpt", "")) for row in sources)
    visible_chars = sum(sum(end - start for start, end in row["windows"]) if row.get("windows")
                        else len(row.get("excerpt", "")) for row in sources)
    reviewed = sum(len((s.result or {}).get("reviews") or []) for s in run.steps if s.status == "completed")
    elapsed_ms = _ms(run.created_at, report.finished_at if report else now)
    active_ms = sum(s["duration_ms"] for s in durations)
    return {"delivered": bool(report and run.status == "completed"), "elapsed_ms": elapsed_ms,
            "active_ms": active_ms, "unobserved_ms": unobserved_ms,
            "other_ms": max(0, elapsed_ms - active_ms - unobserved_ms) if elapsed_ms is not None else None,
            "slowest": max(durations, key=lambda s: s["duration_ms"], default=None),
            "usage": usage, "incidents": sorted(incidents, key=lambda i: i["time"] or ""),
            "completed_steps": sum(s.status == "completed" for s in run.steps),
            "evidence_version": snapshot.get("evidence_version"), "source_count": len(sources),
            "reviewed_findings": reviewed, "excerpt_chars": excerpt_chars, "visible_chars": visible_chars}
