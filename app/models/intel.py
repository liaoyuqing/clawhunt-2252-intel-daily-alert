"""情报简报相关表：条目、匹配、提醒汇总、提醒明细、站内通知发件箱。"""

from __future__ import annotations

import uuid
from datetime import date, datetime

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, OrgScopedMixin, utcnow

EMPLOYEE = "employee"
MEMBER = "member"

ROLE_MEMBER_MANAGER = "member_manager"
ROLE_INTEL_EDITOR = "intel_editor"
ROLE_ADMIN = "admin"

ITEM_STATUS_DRAFT = "draft"
ITEM_STATUS_SUGGESTED = "suggested"
ITEM_STATUS_CONFIRMED = "confirmed"
ITEM_STATUS_APPROVED = "approved"
ITEM_STATUS_REJECTED = "rejected"

MATCH_STATUS_SUGGESTED = "suggested"
MATCH_STATUS_CONFIRMED = "confirmed"
MATCH_STATUS_DISMISSED = "dismissed"
MATCH_QUALIFIED_STATUSES = (MATCH_STATUS_SUGGESTED, MATCH_STATUS_CONFIRMED)

ALERT_STATUS_PENDING = "pending"
ALERT_STATUS_SENT = "sent"
ALERT_STATUS_READ = "read"

OUTBOX_PENDING = "pending"
OUTBOX_SENT = "sent"
OUTBOX_FAILED = "failed"
OUTBOX_RETRYABLE = (OUTBOX_PENDING, OUTBOX_FAILED)


class Staff(OrgScopedMixin, Base):
    """员工与会员账号。account_type 决定某账号是否允许接收员工提醒。"""

    __tablename__ = "staff"

    name: Mapped[str] = mapped_column(String(128), nullable=False)
    role: Mapped[str] = mapped_column(String(32), nullable=False)
    account_type: Mapped[str] = mapped_column(String(16), nullable=False, default=EMPLOYEE)
    email: Mapped[str | None] = mapped_column(String(255), nullable=True)

    @property
    def is_employee(self) -> bool:
        return self.account_type == EMPLOYEE


class IntelItem(OrgScopedMixin, Base):
    """情报条目（政策/情报原文）。"""

    __tablename__ = "intel_items"

    title: Mapped[str] = mapped_column(String(255), nullable=False)
    company_name: Mapped[str] = mapped_column(String(255), nullable=False)
    deadline: Mapped[date | None] = mapped_column(Date, nullable=True)
    source_url: Mapped[str] = mapped_column(String(1000), nullable=False, default="")
    score: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default=ITEM_STATUS_SUGGESTED)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    approved_by: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)


class IntelMatch(OrgScopedMixin, Base):
    """条目与会员经理的匹配结果（含与会员企业的相关度分）。"""

    __tablename__ = "intel_matches"
    __table_args__ = (
        UniqueConstraint("org_id", "intel_item_id", "manager_id", name="uq_intel_match_item_manager"),
    )

    intel_item_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("intel_items.id", ondelete="CASCADE"), nullable=False, index=True
    )
    manager_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("staff.id", ondelete="CASCADE"), nullable=False, index=True
    )
    score: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default=MATCH_STATUS_SUGGESTED)


class IntelAlert(OrgScopedMixin, Base):
    """会员经理汇总提醒：同一经理同一审批日只有一条，多条条目合并进同一条汇总。

    entry_date 是这批条目的归属审批日（本地日期），唯一键 (org_id, manager_id, entry_date)
    以它为合并与去重的键；digest_date 只是投递日。18:00 之后审批时两者相差一天
    （12-05 19:30 审批 → entry_date 12-05、digest_date 12-06、09:00 投递），
    因此 12-06 早上审批的条目会新建另一条汇总，不会把 12-05 那条提前发走。
    """

    __tablename__ = "intel_alerts"
    __table_args__ = (
        UniqueConstraint("org_id", "manager_id", "entry_date", name="uq_intel_alert_manager_entry"),
    )

    manager_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("staff.id", ondelete="CASCADE"), nullable=False, index=True
    )
    entry_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    digest_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    scheduled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default=ALERT_STATUS_PENDING)
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    item_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    urgent_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    title: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    body: Mapped[str] = mapped_column(Text, nullable=False, default="")


class IntelAlertItem(Base):
    """提醒与条目的一次性绑定：(经理, 条目) 唯一，保证同一条目不重复提醒。"""

    __tablename__ = "intel_alert_items"
    __table_args__ = (
        UniqueConstraint("org_id", "manager_id", "intel_item_id", name="uq_intel_alert_item_once"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    org_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False, index=True)
    site_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    alert_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("intel_alerts.id", ondelete="CASCADE"), nullable=False, index=True
    )
    intel_item_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("intel_items.id", ondelete="CASCADE"), nullable=False, index=True
    )
    manager_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False, index=True)
    approved_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    is_urgent: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    matched_score: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )


class NotificationOutbox(OrgScopedMixin, Base):
    """站内通知接口桩的投递台账：记录发给哪个员工、什么内容、何时发出。"""

    __tablename__ = "notification_outbox"

    alert_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("intel_alerts.id", ondelete="CASCADE"), nullable=False, index=True
    )
    recipient_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False, index=True)
    recipient_account_type: Mapped[str] = mapped_column(String(16), nullable=False)
    channel: Mapped[str] = mapped_column(String(32), nullable=False, default="in_app_stub")
    payload: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    delivered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    message_ref: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    # 投递状态机：pending 待发送 / sent 已送达 / failed 送出失败（可重试）。
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default=OUTBOX_SENT, index=True
    )
    # 已尝试次数（每次失败 +1），重试器超过上限后放弃并保留 failed 供人工核查。
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    # 最近一次失败原因摘要（最多 255 字符），成功发送时清空。
    last_error: Mapped[str] = mapped_column(String(255), nullable=False, default="")
