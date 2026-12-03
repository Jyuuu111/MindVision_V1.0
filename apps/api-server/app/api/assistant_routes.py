"""Authenticated conversations and the durable work queue used by the conversational homepage."""
from __future__ import annotations

import asyncio
import logging
import re
from contextlib import suppress
from datetime import datetime, timedelta
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field
from sqlalchemy import desc, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, defer

from app.core.auth import current_user
from app.db.models import AdminUser, AssistantConversation, AssistantTurn
from app.db.session import SessionLocal, get_db
from app.services import professional_runs, task_memory

router = APIRouter(prefix="/assistant", tags=["assistant"])
log = logging.getLogger(__name__)
LEASE = timedelta(minutes=2)
INTERRUPTED = "本轮执行已中断，已完成的步骤保留在执行记录中。可以重新发送任务。"


class TurnInput(BaseModel):
    text: str = Field(min_length=1, max_length=8000)
    request_id: str = Field(min_length=1, max_length=80, pattern=r"^[a-zA-Z0-9_:.\-]+$")


def owned(cid: str, user: AdminUser, db: Session, lock: bool = False):
    stmt = select(AssistantConversation).where(AssistantConversation.id == cid, AssistantConversation.owner_id == user.id)
    conversation = db.scalar(stmt.with_for_update() if lock else stmt)
    if not conversation:
        raise HTTPException(404, "会话不存在。")
    return conversation


def overview(c: AssistantConversation):
    return {"id": c.id, "title": c.title, "updated_at": c.updated_at.isoformat() + "Z"}


def messages(turn: AssistantTurn, run=None):
    pair = [
        {"id": "user_" + turn.id, "role": "user", "status": "completed", "content": turn.prompt, "created_at": turn.created_at.isoformat() + "Z",
         "request_id": turn.request_id, "actions": [], "sources": [], "report_id": None},
        {"id": turn.id, "role": "assistant", "status": turn.status, "content": turn.content, "created_at": turn.created_at.isoformat() + "Z",
         "request_id": turn.request_id, "model": turn.model, "model_calls": turn.model_calls, "actions": turn.actions,
         "sources": turn.sources, "report_id": turn.id if turn.report_title else None, "report_title": turn.report_title},
    ]
    if run:
        message = pair[1]
        message.update(run_id=run["run_id"], run_status=run["status"])
        result = run.get("result") or {}
        if run["status"] == "completed":
            message["content"] = result.get("summary") or "专业分析已完成，可查看成果与引用。"
        elif run["status"] in {"failed", "interrupted", "paused"}:
            message["content"] = run.get("error") or "任务已暂停，可在任务详情中继续。"
        elif turn.status == "interrupted":
            message["content"] = "专业任务已提交，可在任务详情继续查看执行进度。"
    return pair


def detail(c: AssistantConversation, db: Session):
    rows = db.scalars(select(AssistantTurn).options(defer(AssistantTurn.report_markdown)).where(
        AssistantTurn.conversation_id == c.id
    ).order_by(AssistantTurn.created_at, AssistantTurn.id)).all()
    linked = professional_runs.for_turns(c.owner_id, [t.id for t in rows], db=db)
    return {**overview(c), "messages": [m for t in rows for m in messages(t, linked.get(t.id))]}


@router.post("/conversations", status_code=201)
def create_conversation(user: AdminUser = Depends(current_user), db: Session = Depends(get_db)):
    c = AssistantConversation(owner_id=user.id)
    db.add(c)
    db.commit()
    return {**overview(c), "messages": []}


@router.get("/conversations")
def list_conversations(user: AdminUser = Depends(current_user), db: Session = Depends(get_db)):
    rows = db.scalars(select(AssistantConversation).where(AssistantConversation.owner_id == user.id).order_by(
        desc(AssistantConversation.updated_at), AssistantConversation.id))
    return {"items": [overview(c) for c in rows]}


@router.get("/conversations/{cid}")
def get_conversation(cid: str, user: AdminUser = Depends(current_user), db: Session = Depends(get_db)):
    return detail(owned(cid, user, db), db)


@router.post("/conversations/{cid}/messages", status_code=202)
def send_message(cid: str, payload: TurnInput, user: AdminUser = Depends(current_user), db: Session = Depends(get_db)):
    prompt = payload.text.strip()
    if not prompt:
        raise HTTPException(422, "请输入问题或任务。")
    c = owned(cid, user, db, lock=True)
    prior = select(AssistantTurn).where(AssistantTurn.conversation_id == cid, AssistantTurn.request_id == payload.request_id)
    existing = db.scalar(prior)
    if not existing:
        if c.title == "新对话" and not db.scalar(select(AssistantTurn.id).where(AssistantTurn.conversation_id == cid).limit(1)):
            c.title = " ".join(prompt.split())[:56]
        c.updated_at = datetime.utcnow()
        task_memory.remember(db, cid, prompt)
        db.add(AssistantTurn(conversation_id=cid, request_id=payload.request_id, prompt=prompt))
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            existing = db.scalar(prior)
            if not existing:
                raise HTTPException(409, "本会话已有任务正在执行。")
    if existing and existing.prompt != prompt:
        raise HTTPException(409, "该请求编号已用于另一条消息。")
    return detail(c, db)


@router.get("/conversations/{cid}/reports/{report_id}")
def download_report(cid: str, report_id: str, user: AdminUser = Depends(current_user), db: Session = Depends(get_db)):
    owned(cid, user, db)
    report = db.scalar(select(AssistantTurn).where(AssistantTurn.id == report_id, AssistantTurn.conversation_id == cid))
    if not report or not report.report_markdown:
        raise HTTPException(404, "报告不存在。")
    filename = quote((report.report_title or "分析报告")[:64] + ".md", safe="")
    markdown = report.report_markdown
    references = []
    for number in sorted({int(n) for n in re.findall(r"\[(\d{1,3})\]", markdown)}):
        if 1 <= number <= len(report.sources):
            source = report.sources[number - 1]
            title = " ".join(str(source.get("title") or "来源材料").split())
            location = source.get("url") or source.get("href") or source.get("document_id") or ""
            references.append(f"[{number}] {title} {location}".rstrip())
    if references:
        markdown = markdown.rstrip() + "\n\n## 引用材料\n\n" + "\n\n".join(references) + "\n"
    return Response(markdown, media_type="text/markdown; charset=utf-8",
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{filename}", "Cache-Control": "private, no-store"})


def _interrupt(turn: AssistantTurn):
    turn.status = "interrupted"
    turn.content = turn.content or INTERRUPTED
    turn.lease_until = None
    turn.updated_at = datetime.utcnow()
    turn.actions = [{**a, "status": "interrupted"} if a.get("status") in ("queued", "running") else a for a in turn.actions]


def claim():
    now = datetime.utcnow()
    with SessionLocal.begin() as db:
        stale = db.scalars(select(AssistantTurn).where(AssistantTurn.status == "running", AssistantTurn.lease_until < now)
                           .limit(20).with_for_update(skip_locked=True))
        for turn in stale:
            _interrupt(turn)
        candidate = db.scalar(select(AssistantTurn.id).where(AssistantTurn.status == "queued").order_by(
            AssistantTurn.created_at).limit(1).with_for_update(skip_locked=True))
        if candidate:
            result = db.execute(update(AssistantTurn).where(AssistantTurn.id == candidate, AssistantTurn.status == "queued")
                                .values(status="running", updated_at=now, lease_until=now + LEASE))
            return candidate if result.rowcount == 1 else None
    return None


def get_context(tid: str):
    with SessionLocal() as db:
        turn = db.get(AssistantTurn, tid)
        previous = db.scalars(select(AssistantTurn).options(defer(AssistantTurn.report_markdown)).where(
            AssistantTurn.conversation_id == turn.conversation_id,
            AssistantTurn.status.in_(("completed", "failed", "interrupted")), AssistantTurn.id != tid
        ).order_by(desc(AssistantTurn.created_at), desc(AssistantTurn.id)).limit(16)).all()
        owner = db.get(AssistantConversation, turn.conversation_id).owner_id
        linked = professional_runs.for_turns(owner, [t.id for t in previous], db=db)
        return turn.prompt, [m for t in reversed(previous) for m in messages(t, linked.get(t.id))]


def task_context(tid):
    with SessionLocal() as db:
        turn = db.get(AssistantTurn, tid)
        c = db.get(AssistantConversation, turn.conversation_id)
        memory = task_memory.context(db, c.id, turn.prompt)
        owner, cid = c.owner_id, c.id
    if task_memory.references_prior(turn.prompt):
        previous = professional_runs.list_runs(owner, conversation_id=cid, status="completed", limit=1)
        if previous:
            last = professional_runs.read(owner, previous[0]["run_id"])
            result = last.get("result") or {}
            memory["previous_run_id"] = last["run_id"]
            memory["previous_summary"] = str(result.get("summary") or "")[:1200]
            if not memory.get("sources") and (memory.get("evidence_policy") != "provided_only" or last["evidence_policy"] == "provided_only"):
                memory["sources"] = (result.get("sources") or [])[:12]
    return owner, cid, memory


def record_action(tid: str, action: dict):
    with SessionLocal.begin() as db:
        turn = db.scalar(select(AssistantTurn).where(AssistantTurn.id == tid).with_for_update())
        if turn.status != "running":
            raise RuntimeError("turn no longer running")
        actions = list(turn.actions)
        for i, old in enumerate(actions):
            if action.get("id") and old.get("id") == action["id"]:
                actions[i] = {**old, **action}
                break
        else:
            actions.append(action)
        turn.actions = actions
        turn.updated_at = datetime.utcnow()
        turn.lease_until = turn.updated_at + LEASE


def finish(tid: str, result: dict | None):
    with SessionLocal.begin() as db:
        turn = db.scalar(select(AssistantTurn).where(AssistantTurn.id == tid).with_for_update())
        if turn.status != "running":
            return
        if result is None:
            _interrupt(turn)
        else:
            turn.content = str(result.get("content") or "未取得回复，请重试。")
            turn.status = "failed" if result.get("status") == "failed" or not result.get("content") else "completed"
            if turn.status == "failed":
                turn.actions = [{**a, "status": "failed"} if a.get("status") == "running" else a for a in turn.actions]
            turn.sources = result.get("sources") or []
            turn.model = result.get("model")
            turn.model_calls = int(result.get("model_calls") or 0)
            if result.get("report_markdown"):
                turn.report_title = result.get("report_title") or "分析报告"
                turn.report_markdown = result["report_markdown"]
            turn.lease_until = None
            turn.updated_at = datetime.utcnow()
        db.execute(update(AssistantConversation).where(AssistantConversation.id == turn.conversation_id)
                   .values(updated_at=turn.updated_at))


def renew(tid: str):
    with SessionLocal.begin() as db:
        db.execute(update(AssistantTurn).where(AssistantTurn.id == tid, AssistantTurn.status == "running")
                   .values(lease_until=datetime.utcnow() + LEASE))


async def heartbeat(tid: str):
    while True:
        await asyncio.sleep(20)
        await asyncio.to_thread(renew, tid)


async def process(tid: str):
    from app.services.assistant_brain import run_assistant_turn
    from app.services.assistant_tools import execute_tool
    pulse = asyncio.create_task(heartbeat(tid))
    try:
        prompt, history = await asyncio.to_thread(get_context, tid)
        owner, cid, memory = await asyncio.to_thread(task_context, tid)
        async def on_action(action: dict):
            await asyncio.to_thread(record_action, tid, action)
        async def start_run(kind, goal, query, roles):
            policy = memory.get("evidence_policy", "platform")
            evidence = memory.get("sources") or []
            plan = {k: v for k, v in memory.items() if k not in {"sources", "evidence_policy"}}
            plan["user_instruction"] = prompt
            plan["extra_roles"] = list(dict.fromkeys(roles))
            plan["constraints"] = [f"受众为{memory['audience']}"] if memory.get("audience") else []
            plan["search_query"] = query if policy != "provided_only" else ""
            return await asyncio.to_thread(professional_runs.submit, owner, "chat:" + tid, kind, goal,
                                           sources=evidence, memory=plan, evidence_policy=policy,
                                           conversation_id=cid, turn_id=tid, require_active_turn=True)
        result = await run_assistant_turn(message=prompt, history=history, turn_id=tid, execute_tool=execute_tool,
                                          on_action=on_action, start_run=start_run, memory=memory)
        await asyncio.to_thread(finish, tid, result)
    except asyncio.CancelledError:
        await asyncio.to_thread(finish, tid, None)
        raise
    except Exception as error:
        log.error("Assistant turn %s failed (%s)", tid, type(error).__name__)
        await asyncio.to_thread(finish, tid, {"status": "failed", "content": "本轮执行失败。请查看已记录的步骤，稍后重试。"})
    finally:
        pulse.cancel()
        with suppress(asyncio.CancelledError):
            await pulse


async def worker(stopping=None):
    while stopping is None or not stopping.is_set():
        try:
            tid = await asyncio.to_thread(claim)
            if tid:
                await process(tid)
            else:
                await asyncio.sleep(1)
        except Exception as error:
            log.error("Assistant queue temporarily unavailable (%s)", type(error).__name__)
            await asyncio.sleep(3)

