"""请求/响应模型。"""

from __future__ import annotations

import uuid
from datetime import date, datetime

from pydantic import BaseModel, Field


class MatchInput(BaseModel):
    manager_id: uuid.UUID
    score: int = Field(ge=0, le=100)
    status: str = "suggested"


class ItemCreate(BaseModel):
    title: str = Field(min_length=1, max_length=255)
    company_name: str = Field(min_length=1, max_length=255)
    deadline: date | None = None
    source_url: str = ""
    score: int = Field(default=0, ge=0, le=100)
    status: str = "suggested"
    matches: list[MatchInput] = Field(default_factory=list)


class ItemOut(BaseModel):
    id: uuid.UUID
    title: str
    company_name: str
    deadline: date | None
    source_url: str
    score: int
    status: str
    approved_at: datetime | None


class AlertItemOut(BaseModel):
    intel_item_id: uuid.UUID
    approved_date: date
    title: str
    company_name: str
    deadline: date | None
    source_url: str
    is_urgent: bool
    matched_score: int


class AlertOut(BaseModel):
    id: uuid.UUID
    entry_date: date
    digest_date: date
    scheduled_at: datetime
    sent_at: datetime | None
    read_at: datetime | None
    status: str
    revision: int
    item_count: int
    urgent_count: int
    title: str
    body: str
    items: list[AlertItemOut]


class AlertListOut(BaseModel):
    total: int
    server_time: datetime
    items: list[AlertOut]


class GenerationOut(BaseModel):
    item_id: str
    created_alerts: int
    merged_items: int
    duplicate_skipped: int
    low_relevance_skipped: int
    non_employee_skipped: int
    alert_ids: list[str]
    manager_ids: list[str]


class DispatchOut(BaseModel):
    scanned: int
    delivered: int
    refused: int
    not_due: int
    failed: int = 0
    alert_ids: list[str]


class OkOut(BaseModel):
    ok: bool = True
    detail: str = ""
