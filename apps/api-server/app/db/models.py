from __future__ import annotations

from datetime import datetime
from uuid import uuid4

from sqlalchemy import JSON, DateTime, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint, text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex[:12]}"


class Base(DeclarativeBase):
    pass


class AdminUser(Base):
    __tablename__ = "admin_user"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: new_id("u"))
    username: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    display_name: Mapped[str] = mapped_column(String(128), default="管理员")
    role: Mapped[str] = mapped_column(String(32), default="admin")
    is_active: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class LoginSession(Base):
    __tablename__ = "login_session"

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("admin_user.id"), index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime, index=True)


class AssistantConversation(Base):
    __tablename__ = "assistant_conversation"

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: uuid4().hex)
    owner_id: Mapped[str] = mapped_column(ForeignKey("admin_user.id"), index=True)
    title: Mapped[str] = mapped_column(String(128), default="新对话")
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class AssistantTurn(Base):
    __tablename__ = "assistant_turn"
    __table_args__ = (
        UniqueConstraint("conversation_id", "request_id"),
        Index("uq_assistant_active_turn", "conversation_id", unique=True,
              postgresql_where=text("status IN ('queued','running')"),
              sqlite_where=text("status IN ('queued','running')")),
    )

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: uuid4().hex)
    conversation_id: Mapped[str] = mapped_column(ForeignKey("assistant_conversation.id"), index=True)
    request_id: Mapped[str] = mapped_column(String(80))
    prompt: Mapped[str] = mapped_column(Text)
    content: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(16), default="queued", index=True)
    actions: Mapped[list] = mapped_column(JSON, default=list)
    sources: Mapped[list] = mapped_column(JSON, default=list)
    model: Mapped[str | None] = mapped_column(String(160))
    model_calls: Mapped[int] = mapped_column(Integer, default=0)
    report_title: Mapped[str | None] = mapped_column(Text)
    report_markdown: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime, index=True)


class ProfessionalRun(Base):
    __tablename__ = "professional_run"
    __table_args__ = (
        UniqueConstraint("owner_id", "request_id"),
        Index("ix_professional_run_queue", "status", "updated_at"),
    )

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: "pr_" + uuid4().hex)
    owner_id: Mapped[str] = mapped_column(ForeignKey("admin_user.id"), index=True)
    request_id: Mapped[str] = mapped_column(String(128))
    conversation_id: Mapped[str | None] = mapped_column(ForeignKey("assistant_conversation.id"), index=True)
    turn_id: Mapped[str | None] = mapped_column(ForeignKey("assistant_turn.id"), unique=True)
    workflow_type: Mapped[str] = mapped_column(String(24))
    goal: Mapped[str] = mapped_column(Text)
    evidence_policy: Mapped[str] = mapped_column(String(24))
    current_step: Mapped[str] = mapped_column(String(120), default="")
    report_title: Mapped[str] = mapped_column(String(256), default="")
    summary: Mapped[str] = mapped_column(Text, default="")
    sources: Mapped[list] = mapped_column(JSON, default=list)
    memory: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(16), default="queued")
    error: Mapped[str] = mapped_column(Text, default="")
    requires_confirmation: Mapped[bool] = mapped_column(default=False)
    pause_requested: Mapped[bool] = mapped_column(default=False)
    lease_token: Mapped[str | None] = mapped_column(String(40))
    lease_until: Mapped[datetime | None] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    steps: Mapped[list["ProfessionalStep"]] = relationship(back_populates="run", order_by="ProfessionalStep.sequence", cascade="all, delete-orphan")


class ProfessionalStep(Base):
    __tablename__ = "professional_step"
    run_id: Mapped[str] = mapped_column(ForeignKey("professional_run.id"), primary_key=True)
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    sequence: Mapped[int] = mapped_column(Integer)
    label: Mapped[str] = mapped_column(String(120))
    role: Mapped[str] = mapped_column(String(80), default="")
    external: Mapped[bool] = mapped_column(default=False)
    status: Mapped[str] = mapped_column(String(16), default="pending")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    result: Mapped[dict] = mapped_column(JSON, default=dict)
    error: Mapped[str] = mapped_column(Text, default="")
    attempt_log: Mapped[list] = mapped_column(JSON, default=list)
    started_at: Mapped[datetime | None] = mapped_column(DateTime)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime)
    run: Mapped[ProfessionalRun] = relationship(back_populates="steps")


class CrawlTask(Base):
    __tablename__ = "crawl_task"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: new_id("t"))
    source_type: Mapped[str] = mapped_column(String(32), default="keyword")
    platform: Mapped[str] = mapped_column(String(64), default="manual")
    keyword: Mapped[str | None] = mapped_column(String(255), nullable=True)
    url: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="pending")
    message: Mapped[str | None] = mapped_column(Text, nullable=True)
    total_items: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class ContentItem(Base):
    __tablename__ = "content_item"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: new_id("c"))
    crawl_task_id: Mapped[str | None] = mapped_column(String(32), ForeignKey("crawl_task.id"), nullable=True)
    platform: Mapped[str] = mapped_column(String(64), default="manual")
    content_type: Mapped[str] = mapped_column(String(32), default="text")
    title: Mapped[str] = mapped_column(String(255), default="未命名内容")
    text: Mapped[str] = mapped_column(Text, default="")
    author_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    source_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    publish_time: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    crawl_time: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    risk_status: Mapped[str] = mapped_column(String(32), default="pending")
    review_status: Mapped[str] = mapped_column(String(32), default="unreviewed")
    extra_metadata: Mapped[dict] = mapped_column(JSON, default=dict)

    assets: Mapped[list["ContentAsset"]] = relationship(back_populates="content", cascade="all, delete-orphan")
    risks: Mapped[list["RiskAnalysis"]] = relationship(back_populates="content", cascade="all, delete-orphan")
    reports: Mapped[list["Report"]] = relationship(back_populates="content", cascade="all, delete-orphan")


class ContentAsset(Base):
    __tablename__ = "content_asset"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: new_id("a"))
    content_id: Mapped[str] = mapped_column(String(32), ForeignKey("content_item.id"))
    asset_type: Mapped[str] = mapped_column(String(32), default="image")
    url: Mapped[str] = mapped_column(Text)
    storage_key: Mapped[str | None] = mapped_column(Text, nullable=True)
    extra_metadata: Mapped[dict] = mapped_column(JSON, default=dict)

    content: Mapped[ContentItem] = relationship(back_populates="assets")


class RiskAnalysis(Base):
    __tablename__ = "risk_analysis"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: new_id("r"))
    content_id: Mapped[str] = mapped_column(String(32), ForeignKey("content_item.id"))
    risk_score: Mapped[int] = mapped_column(Integer, default=0)
    risk_level: Mapped[str] = mapped_column(String(8), default="L1")
    risk_types: Mapped[list] = mapped_column(JSON, default=list)
    confidence: Mapped[float] = mapped_column(Float, default=0.0)
    evidence: Mapped[list] = mapped_column(JSON, default=list)
    sentiment: Mapped[dict] = mapped_column(JSON, default=dict)
    suggested_action: Mapped[str] = mapped_column(String(255), default="持续观察")
    model_explanation: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    content: Mapped[ContentItem] = relationship(back_populates="risks")


class Report(Base):
    __tablename__ = "report"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: new_id("p"))
    content_id: Mapped[str] = mapped_column(String(32), ForeignKey("content_item.id"))
    risk_id: Mapped[str | None] = mapped_column(String(32), ForeignKey("risk_analysis.id"), nullable=True)
    title: Mapped[str] = mapped_column(String(255))
    markdown: Mapped[str] = mapped_column(Text)
    html: Mapped[str] = mapped_column(Text)
    storage_key: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    content: Mapped[ContentItem] = relationship(back_populates="reports")


class WorkflowJob(Base):
    __tablename__ = "workflow_job"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: new_id("wf"))
    workflow_type: Mapped[str] = mapped_column(String(32), default="sentiment")
    input_type: Mapped[str] = mapped_column(String(32), default="keyword")
    input_value: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(32), default="queued")
    current_step: Mapped[str] = mapped_column(String(64), default="等待调度")
    progress: Mapped[int] = mapped_column(Integer, default=0)
    task_id: Mapped[str | None] = mapped_column(String(32), ForeignKey("crawl_task.id"), nullable=True)
    content_id: Mapped[str | None] = mapped_column(String(32), ForeignKey("content_item.id"), nullable=True)
    risk_id: Mapped[str | None] = mapped_column(String(32), ForeignKey("risk_analysis.id"), nullable=True)
    agent_run_id: Mapped[str | None] = mapped_column(String(32), ForeignKey("agent_run.id"), nullable=True)
    report_id: Mapped[str | None] = mapped_column(String(32), ForeignKey("report.id"), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    result: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class AgentRun(Base):
    __tablename__ = "agent_run"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: new_id("ar"))
    workflow_job_id: Mapped[str | None] = mapped_column(String(32), ForeignKey("workflow_job.id"), nullable=True)
    workflow_type: Mapped[str] = mapped_column(String(32), default="sentiment")
    query: Mapped[str] = mapped_column(Text, default="")
    orchestrator_backend: Mapped[str] = mapped_column(String(64), default="langgraph")
    status: Mapped[str] = mapped_column(String(32), default="queued")
    current_phase: Mapped[str] = mapped_column(String(128), default="等待调度")
    input_payload: Mapped[dict] = mapped_column(JSON, default=dict)
    context_snapshot: Mapped[dict] = mapped_column(JSON, default=dict)
    workflow_phases: Mapped[list] = mapped_column(JSON, default=list)
    agent_turns: Mapped[list] = mapped_column(JSON, default=list)
    forum_log: Mapped[dict] = mapped_column(JSON, default=dict)
    result_payload: Mapped[dict] = mapped_column(JSON, default=dict)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class KnowledgeBaseCollection(Base):
    __tablename__ = "knowledge_base_collection"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: new_id("kb"))
    slug: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(128), unique=True)
    domain: Mapped[str] = mapped_column(String(64), default="general")
    description: Mapped[str] = mapped_column(Text, default="")
    qdrant_collection: Mapped[str] = mapped_column(String(128), default="")
    enabled: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    documents: Mapped[list["KnowledgeDocumentRecord"]] = relationship(
        back_populates="collection",
        cascade="all, delete-orphan",
    )


class KnowledgeDocumentRecord(Base):
    __tablename__ = "knowledge_document"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: new_id("kd"))
    collection_id: Mapped[str] = mapped_column(String(32), ForeignKey("knowledge_base_collection.id"), index=True)
    title: Mapped[str] = mapped_column(String(255))
    filename: Mapped[str] = mapped_column(String(255))
    content_type: Mapped[str] = mapped_column(String(128), default="application/octet-stream")
    source_type: Mapped[str] = mapped_column(String(32), default="upload")
    storage_key: Mapped[str | None] = mapped_column(Text, nullable=True)
    text: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(32), default="stored")
    vector_status: Mapped[str] = mapped_column(String(32), default="pending")
    extra_metadata: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    collection: Mapped[KnowledgeBaseCollection] = relationship(back_populates="documents")


class UiPageSnapshot(Base):
    __tablename__ = "ui_page_snapshot"

    slug: Mapped[str] = mapped_column(String(64), primary_key=True)
    title: Mapped[str] = mapped_column(String(128))
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class AnnotationSession(Base):
    """Durable human-label state for a frozen benchmark pack."""

    __tablename__ = "annotation_session"

    pack_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    revision: Mapped[int] = mapped_column(Integer, default=0)
    annotations: Mapped[dict] = mapped_column(JSON, default=dict)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
