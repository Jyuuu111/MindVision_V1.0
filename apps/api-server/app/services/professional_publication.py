"""Re-publish a completed report from its original evidence and verified member receipts."""
import hashlib
import json
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, JSON, String, select
from sqlalchemy.orm import Mapped, mapped_column

from app.db.models import Base, ProfessionalRun
from app.db.session import SessionLocal
from app.services import professional_graph, professional_runs


class PreviousPublication(Base):
    __tablename__ = "professional_report_revision"
    run_id: Mapped[str] = mapped_column(ForeignKey("professional_run.id"), primary_key=True)
    digest: Mapped[str] = mapped_column(String(64), primary_key=True)
    result: Mapped[dict] = mapped_column(JSON)
    replaced_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


def _digest(result):
    return hashlib.sha256(json.dumps(result, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def refresh(owner_id, run_id):
    with SessionLocal.begin() as db:
        run = db.scalar(select(ProfessionalRun).where(ProfessionalRun.owner_id == owner_id,
                        ProfessionalRun.id == run_id).with_for_update())
        if not run:
            raise KeyError(run_id)
        if run.status != "completed":
            raise professional_runs.RunConflict("任务完成后才能从现有回执重新生成报告。")
        old_step = next(s for s in run.steps if s.key == "report")
        completed = {s.key: s.result for s in run.steps if s.key != "report" and s.status == "completed"}
        new = professional_graph._report(professional_runs._task(run), completed)
        if new["evidence_version"] != old_step.result["evidence_version"]:
            raise professional_runs.RunConflict("本次证据版本与原报告不一致。")
        previous = _digest(old_step.result)
        if previous != _digest(new):
            if db.get(PreviousPublication, (run_id, previous)) is None:
                db.add(PreviousPublication(run_id=run_id, digest=previous, result=old_step.result))
            old_step.result = new
            old_step.attempt_log = [*old_step.attempt_log, {"event": "report_reissued", "previous_digest": previous,
                                    "issued_at": datetime.utcnow().isoformat() + "Z"}]
            run.report_title, run.summary, run.updated_at = new["title"][:256], new["summary"], datetime.utcnow()
    return professional_runs.read(owner_id, run_id)
