"""Owner-scoped durable graph execution. Each transaction claims or commits ONE step."""
from __future__ import annotations

import asyncio
import logging
from contextlib import nullcontext, suppress
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import uuid4

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import defer, selectinload

from app.db.models import AssistantConversation, AssistantTurn, ProfessionalRun, ProfessionalStep
from app.db.session import SessionLocal
from app.services import run_operations

log = logging.getLogger(__name__)
LEASE = timedelta(seconds=90)
WORKER_INSTANCE = uuid4().hex[:12]
RECOVERY_WARNING = "上一步的外部请求可能已执行。确认后会重新调用该步骤，可能再次产生费用。"
APPROVAL_NOTICE = "本任务已启用执行前审核。请确认目标和材料范围，批准后开始执行。"


class RunConflict(ValueError):
    """Request-key conflict, or an action that needs explicit user confirmation."""


def _graph():
    from app.services import professional_graph
    return professional_graph


def _utc(value):
    return value.isoformat(timespec="milliseconds") + "Z" if value else None


def _summary(run):
    reason = ("initial_approval" if run.status == "paused" else "external_retry") if run.requires_confirmation else None
    return {
        "run_id": run.id, "workflow_type": run.workflow_type, "goal": run.goal[:240],
        "conversation_id": run.conversation_id, "turn_id": run.turn_id,
        "status": run.status, "current_step": run.current_step,
        "evidence_policy": run.evidence_policy, "error": run.error,
        "can_resume": run.status in ("paused", "failed", "interrupted"), "requires_confirmation": run.requires_confirmation,
        "confirmation_reason": reason,
        "pause_requested": run.pause_requested,
        "created_at": _utc(run.created_at), "updated_at": _utc(run.updated_at),
        "result": {"title": run.report_title, "summary": run.summary} if run.status == "completed" else {},
    }


def _detail(run):
    view = _summary(run)
    view["operations"] = run_operations.summarize(run)
    view["goal"] = run.goal
    view["memory"] = run.memory
    view["sources"] = run.sources
    view["steps"] = [{
        "key": s.key, "label": s.label, "role": s.role, "status": s.status, "attempts": s.attempts,
        "result": s.result, "error": s.error, "attempt_log": s.attempt_log,
        "started_at": _utc(s.started_at), "finished_at": _utc(s.finished_at),
    } for s in run.steps]
    if run.status == "completed":
        report = next(s.result for s in run.steps if s.key == "report")
        view["result"].update(markdown=report["markdown"], sources=report["sources"],
                              evidence_version=report.get("evidence_version"))
    return view


def _owned(owner_id, rid):
    return select(ProfessionalRun).where(ProfessionalRun.owner_id == owner_id, ProfessionalRun.id == rid)


def read(owner_id, run_id):
    with SessionLocal() as db:
        run = db.scalar(_owned(owner_id, run_id).options(selectinload(ProfessionalRun.steps)))
        if run is None:
            raise KeyError(run_id)
        return _detail(run)


def list_runs(owner_id, *, conversation_id=None, status=None, limit=50, offset=0):
    stmt = select(ProfessionalRun).where(ProfessionalRun.owner_id == owner_id).options(
        defer(ProfessionalRun.sources), defer(ProfessionalRun.memory))
    if conversation_id:
        stmt = stmt.where(ProfessionalRun.conversation_id == conversation_id)
    if status:
        stmt = stmt.where(ProfessionalRun.status == status)
    with SessionLocal() as db:
        rows = db.scalars(stmt.order_by(ProfessionalRun.created_at.desc(), ProfessionalRun.id.desc())
                          .limit(min(201, max(1, limit))).offset(max(0, offset)))
        return [_summary(row) for row in rows]


def for_turns(owner_id, turn_ids, *, db=None):
    """Lightweight chat links; fetch the full evidence and receipts only when a run is opened."""
    if not turn_ids:
        return {}
    with (nullcontext(db) if db is not None else SessionLocal()) as session:
        rows = session.scalars(select(ProfessionalRun).where(
            ProfessionalRun.owner_id == owner_id, ProfessionalRun.turn_id.in_(turn_ids)
        ).options(defer(ProfessionalRun.sources), defer(ProfessionalRun.memory)))
        return {row.turn_id: _summary(row) for row in rows}


def _assert_link(db, owner_id, cid, tid):
    if tid and not cid:
        raise ValueError("关联对话任务时需要有效会话。")
    if cid and not db.scalar(select(AssistantConversation.id).where(
            AssistantConversation.id == cid, AssistantConversation.owner_id == owner_id)):
        raise KeyError(cid)
    if tid and not db.scalar(select(AssistantTurn.id).where(
            AssistantTurn.id == tid, AssistantTurn.conversation_id == cid)):
        raise KeyError(tid)


def submit(owner_id, request_id, workflow_type, goal, *, evidence_policy="platform", sources=None,
           memory=None, conversation_id=None, turn_id=None, require_active_turn=False):
    goal = goal.strip()
    if not goal or len(goal) > 16000 or not request_id or len(request_id) > 128:
        raise ValueError("任务需要有效的目标与请求编号。")
    if workflow_type not in ("verification", "sentiment") or evidence_policy not in ("provided_only", "platform", "web"):
        raise ValueError("未知的分析类型或材料范围。")
    if (sources is not None and not isinstance(sources, list)) or (memory is not None and not isinstance(memory, dict)):
        raise ValueError("任务记忆或来源材料的格式不正确。")
    values = dict(workflow_type=workflow_type, goal=goal, evidence_policy=evidence_policy,
                  sources=sources or [], memory=memory or {}, conversation_id=conversation_id, turn_id=turn_id)
    stmt = select(ProfessionalRun).where(ProfessionalRun.owner_id == owner_id, ProfessionalRun.request_id == request_id)

    def existing_id(db):
        existing = db.scalar(stmt)
        if existing is None and turn_id:
            existing = db.scalar(select(ProfessionalRun).where(
                ProfessionalRun.owner_id == owner_id, ProfessionalRun.turn_id == turn_id))
        if existing and any(getattr(existing, key) != value for key, value in values.items()):
            raise RunConflict("该请求已关联不同的任务输入。")
        return existing.id if existing else None

    try:
        with SessionLocal.begin() as db:
            _assert_link(db, owner_id, conversation_id, turn_id)
            rid = existing_id(db)
            if rid is None:
                if require_active_turn:
                    # A delayed chat worker may wake after another worker has closed its
                    # expired turn. Serialize delegation with recovery of that turn.
                    active = db.scalar(select(AssistantTurn.id).where(
                        AssistantTurn.id == turn_id, AssistantTurn.status == "running",
                        AssistantTurn.lease_until > datetime.utcnow()).with_for_update())
                    if not active:
                        raise RunConflict("会话步骤已中断，本次委派未执行。")
                run = ProfessionalRun(owner_id=owner_id, request_id=request_id, **values)
                if run.memory.get("require_human_review") is True:
                    run.status, run.requires_confirmation = "paused", True
                graph = _graph()
                extras = run.memory.get("extra_roles", ())
                keys = graph.plan_steps(workflow_type, extras) if extras else graph.plan_steps(workflow_type)
                for index, key in enumerate(keys):
                    spec = graph.step_definition(key)
                    run.steps.append(ProfessionalStep(key=key, sequence=index, label=spec["label"],
                        external=spec["external"], role=spec.get("role") or ""))
                db.add(run)
                db.flush()
                rid = run.id
    except IntegrityError:
        # Another submitter committed the same user request while this transaction was inserting.
        with SessionLocal() as db:
            rid = existing_id(db)
            if rid is None:
                raise
    return read(owner_id, rid)


def resume(owner_id, run_id, *, confirm=False):
    with SessionLocal.begin() as db:
        run = db.scalar(_owned(owner_id, run_id).with_for_update())
        if run is None:
            raise KeyError(run_id)
        approval = run.status == "paused" and run.requires_confirmation
        external_retry = run.requires_confirmation and not approval
        if run.requires_confirmation and not confirm:
            raise RunConflict(APPROVAL_NOTICE if approval else RECOVERY_WARNING)
        if run.status in ("paused", "failed", "interrupted"):
            # The already completed steps and the original evidence policy stay immutable.
            changed = db.execute(update(ProfessionalRun).where(
                ProfessionalRun.id == run_id, ProfessionalRun.status == run.status,
                ProfessionalRun.requires_confirmation == run.requires_confirmation
            ).values(status="queued", error="", requires_confirmation=False, pause_requested=False, updated_at=datetime.utcnow()))
            if approval and changed.rowcount:
                first = db.get(ProfessionalStep, (run_id, "prepare"))
                first.attempt_log = [*first.attempt_log, {"event": "initial_approval", "approved_by": owner_id,
                                                         "approved_at": _utc(datetime.utcnow())}]
            if external_retry and changed.rowcount:
                step = next(s for s in run.steps if s.status in ("interrupted", "failed") and s.external)
                step.attempt_log = [*step.attempt_log[:-1], dict(step.attempt_log[-1],
                    retry_authorized_by=owner_id, retry_authorized_at=_utc(datetime.utcnow()))]
    return read(owner_id, run_id)


def pause(owner_id, run_id):
    with SessionLocal.begin() as db:
        match = (ProfessionalRun.owner_id == owner_id, ProfessionalRun.id == run_id)
        # Two CAS operations also serialize correctly on SQLite when a worker has just finished a step.
        db.execute(update(ProfessionalRun).where(*match, ProfessionalRun.status == "running")
                   .values(pause_requested=True, updated_at=datetime.utcnow()))
        db.execute(update(ProfessionalRun).where(*match, ProfessionalRun.status == "queued")
                   .values(status="paused", pause_requested=False, updated_at=datetime.utcnow()))
    return read(owner_id, run_id)


@dataclass
class Claim:
    run_id: str
    token: str
    key: str
    task: dict
    completed: dict


def _task(run):
    return {"run_id": run.id, "workflow_type": run.workflow_type, "kind": run.workflow_type,
            "goal": run.goal, "evidence_policy": run.evidence_policy,
            "sources": run.sources, "memory": run.memory, "conversation_id": run.conversation_id,
            "constraints": {**run.memory, "materials_only": run.evidence_policy == "provided_only"}}


def _end_attempt(step, status, error="", *, finished_at=None):
    now = finished_at or datetime.utcnow()
    step.finished_at, step.status, step.error = now, status, error
    entry = dict(step.attempt_log[-1], status=status, finished_at=_utc(now), error=error)
    step.attempt_log = [*step.attempt_log[:-1], entry]


def _interrupt(run, step, *, last_seen_at=None, detected_at=None):
    _end_attempt(step, "interrupted", "执行中断，尚未收到可持久化的结果。", finished_at=detected_at)
    if detected_at is not None:
        step.attempt_log = [*step.attempt_log[:-1], dict(step.attempt_log[-1],
            last_seen_at=_utc(last_seen_at), detected_at=_utc(detected_at))]
    run.lease_until, run.lease_token = None, None
    run.status = "interrupted" if step.external else ("paused" if run.pause_requested else "queued")
    run.pause_requested = False
    run.requires_confirmation = step.external
    run.error = RECOVERY_WARNING if step.external else ""
    run.updated_at = datetime.utcnow()


def _recover_stale(db, now):
    stale = db.scalars(select(ProfessionalRun).where(
        ProfessionalRun.status == "running", ProfessionalRun.lease_until <= now
    ).limit(20).with_for_update(skip_locked=True)).all()
    for run in stale:
        # Capture before the fenced update clears the deadline. A lease lasts
        # LEASE from claim or last renewal. The actual moment of a crash is unknown.
        last_seen_at = run.lease_until - LEASE
        # Fence the expired lease before allowing a replacement attempt.
        guard = db.execute(update(ProfessionalRun).where(
            ProfessionalRun.id == run.id, ProfessionalRun.lease_token == run.lease_token,
            ProfessionalRun.lease_until <= now, ProfessionalRun.status == "running",
        ).values(lease_until=None))
        if guard.rowcount:
            step = next(s for s in run.steps if s.status == "running")
            _interrupt(run, step, last_seen_at=max(last_seen_at, step.started_at or last_seen_at),
                       detected_at=now)


def _claim():
    now, token = datetime.utcnow(), uuid4().hex
    with SessionLocal.begin() as db:
        _recover_stale(db, now)
        db.flush()
        run = db.scalar(select(ProfessionalRun).where(ProfessionalRun.status == "queued").order_by(
            ProfessionalRun.updated_at, ProfessionalRun.id).limit(1).with_for_update(skip_locked=True))
        if run is None:
            return None
        guard = db.execute(update(ProfessionalRun).where(
            ProfessionalRun.id == run.id, ProfessionalRun.status == "queued"
        ).values(status="running", lease_token=token, lease_until=now + LEASE, updated_at=now))
        if not guard.rowcount:
            return None
        completed = {s.key: s.result for s in run.steps if s.status == "completed"}
        task = _task(run)
        try:
            key = _graph().next_step(task, completed)
            step = next(s for s in run.steps if s.key == key and s.status != "completed")
        except Exception:
            log.exception("Cannot plan next step for %s", run.id)
            run.status, run.error = "failed", "任务图与已保存步骤不一致，请检查版本后重试。"
            run.lease_until, run.lease_token = None, None
            return None
        step.attempts += 1
        step.started_at, step.finished_at = now, None
        step.status, step.error = "running", ""
        attempt = {"attempt": step.attempts, "status": "running", "started_at": _utc(now),
                   "worker_instance": WORKER_INSTANCE}
        spec = _graph().step_definition(key)
        if spec.get("model_calls"):
            # A lost or rejected response may be billed, but has no confirmed usage receipt.
            attempt.update(model_calls=None, output_token_charge=None, output_token_limit=spec["max_output_tokens"])
        step.attempt_log = [*step.attempt_log, attempt]
        run.current_step, run.error = step.label, ""
        return Claim(run.id, token, key, task, completed)


def _commit(claim, *, result=None, error="", interrupted=False, trace=None):
    with SessionLocal.begin() as db:
        # Updating the fenced row before modifying the step also orders writes across workers.
        guard = db.execute(update(ProfessionalRun).where(
            ProfessionalRun.id == claim.run_id, ProfessionalRun.lease_token == claim.token,
            ProfessionalRun.status == "running"
        ).values(updated_at=datetime.utcnow()))
        if not guard.rowcount:
            return False
        run = db.get(ProfessionalRun, claim.run_id)
        step = db.get(ProfessionalStep, (run.id, claim.key))
        if trace is not None:
            step.attempt_log = [*step.attempt_log[:-1], dict(step.attempt_log[-1], model_receipts=trace)]
        if interrupted:
            _interrupt(run, step)
            return True
        run.lease_token, run.lease_until = None, None
        if error:
            _end_attempt(step, "failed", error)
            run.status, run.error = "failed", error
            run.pause_requested = False
            # An explicit resume is required; observed failures remain in the attempt log.
            run.requires_confirmation = step.external
            return True
        _end_attempt(step, "completed")
        step.result = result
        if "model_calls" in result:
            step.attempt_log = [*step.attempt_log[:-1], dict(step.attempt_log[-1],
                model_calls=result["model_calls"], output_token_charge=result.get("output_token_charge"))]
        if claim.key != "report":
            evidence_handoff = claim.key == "snapshot" and run.memory.get("pause_after_evidence") is True
            run.status = "paused" if run.pause_requested or evidence_handoff else "queued"
            run.pause_requested = False
            return True
        run.status = "completed"
        run.pause_requested = False
        run.report_title, run.summary = result["title"][:256], result["summary"]
        for candidate in run.steps:
            if candidate.status == "pending":
                candidate.status = "skipped"
        return True


def _renew(claim):
    with SessionLocal.begin() as db:
        guard = db.execute(update(ProfessionalRun).where(
            ProfessionalRun.id == claim.run_id, ProfessionalRun.lease_token == claim.token,
            ProfessionalRun.status == "running"
        ).values(lease_until=datetime.utcnow() + LEASE))
        return bool(guard.rowcount)


async def _heartbeat(claim):
    while True:
        await asyncio.sleep(20)
        if not await asyncio.to_thread(_renew, claim):
            return


async def process(claim):
    graph = _graph()
    heartbeat = asyncio.create_task(_heartbeat(claim))
    trace = None
    try:
        with run_operations.capture() as trace:
            result = await graph.execute_step(claim.key, claim.task, claim.completed)
        if not isinstance(result, dict):
            raise ValueError("invalid receipt")
        if claim.key == "report" and not (
            isinstance(result.get("markdown"), str) and result["markdown"].strip()
            and isinstance(result.get("title"), str) and result["title"].strip()
            and isinstance(result.get("sources"), list) and isinstance(result.get("summary"), str)
        ):
            raise ValueError("invalid final receipt")
        await asyncio.to_thread(_commit, claim, result=result, trace=trace)
    except asyncio.CancelledError:
        await asyncio.to_thread(_commit, claim, interrupted=True, trace=trace)
        raise
    except graph.ProfessionalStepError as exc:
        await asyncio.to_thread(_commit, claim, error=str(exc)[:600] or "本步骤未能完成。", trace=trace)
    except Exception as exc:
        # Provider errors may contain credentials or sensitive request material.
        log.error("Run %s step %s failed (%s)", claim.run_id, claim.key, type(exc).__name__)
        await asyncio.to_thread(_commit, claim, error="步骤执行发生异常，已保留前序结果。", trace=trace)
    finally:
        heartbeat.cancel()
        with suppress(asyncio.CancelledError):
            await heartbeat


async def worker(stopping=None):
    while stopping is None or not stopping.is_set():
        try:
            claim = await asyncio.to_thread(_claim)
            if claim is None:
                await asyncio.sleep(1)
            else:
                await process(claim)
        except Exception as exc:
            log.error("Professional task queue temporarily unavailable (%s)", type(exc).__name__)
            await asyncio.sleep(2)
