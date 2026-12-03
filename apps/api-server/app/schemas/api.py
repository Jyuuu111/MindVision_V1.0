from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field


class Page(BaseModel):
    items: list[Any]
    total: int


class CrawlTaskCreate(BaseModel):
    source_type: Literal["keyword", "url", "manual"] = "keyword"
    platform: str = "manual"
    keyword: str | None = None
    url: str | None = None
    title: str | None = None
    text: str | None = None


class CrawlTaskOut(BaseModel):
    id: str
    source_type: str
    platform: str
    keyword: str | None
    url: str | None
    status: str
    message: str | None
    total_items: int
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class AssetOut(BaseModel):
    id: str
    asset_type: str
    url: str
    storage_key: str | None = None
    extra_metadata: dict[str, Any] = Field(default_factory=dict)

    model_config = {"from_attributes": True}


class ContentOut(BaseModel):
    id: str
    crawl_task_id: str | None = None
    platform: str
    content_type: str
    title: str
    text_preview: str
    author_name: str | None
    source_url: str | None = None
    publish_time: datetime | None
    crawl_time: datetime
    risk_status: str

    model_config = {"from_attributes": True}


class ContentDetailOut(ContentOut):
    text: str
    review_status: str
    extra_metadata: dict[str, Any]
    assets: list[AssetOut] = Field(default_factory=list)


class RiskOut(BaseModel):
    id: str
    content_id: str
    risk_score: int
    risk_level: str
    risk_types: list[str]
    confidence: float
    created_at: datetime

    model_config = {"from_attributes": True}


class RiskDetailOut(RiskOut):
    evidence: list[dict[str, Any]]
    sentiment: dict[str, Any] = Field(default_factory=dict)
    suggested_action: str
    model_explanation: str


class ReportOut(BaseModel):
    id: str
    content_id: str
    risk_id: str | None
    title: str
    created_at: datetime

    model_config = {"from_attributes": True}


class ReportDetailOut(ReportOut):
    markdown: str
    html: str

