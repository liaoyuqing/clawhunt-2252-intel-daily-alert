"""初始表结构：情报条目、匹配、提醒汇总、提醒明细、通知发件箱。

Revision ID: 0001_init
Revises:
Create Date: 2026-12-05
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0001_init"
down_revision = None
branch_labels = None
depends_on = None


def _audit_columns() -> list:
    return [
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("site_id", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
    ]


def upgrade() -> None:
    op.create_table(
        "staff",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("role", sa.String(length=32), nullable=False),
        sa.Column("account_type", sa.String(length=16), nullable=False),
        sa.Column("email", sa.String(length=255), nullable=True),
        *_audit_columns(),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_staff_org_id", "staff", ["org_id"])

    op.create_table(
        "intel_items",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("company_name", sa.String(length=255), nullable=False),
        sa.Column("deadline", sa.Date(), nullable=True),
        sa.Column("source_url", sa.String(length=1000), nullable=False),
        sa.Column("score", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("approved_by", sa.Uuid(), nullable=True),
        *_audit_columns(),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_intel_items_org_id", "intel_items", ["org_id"])

    op.create_table(
        "intel_matches",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("intel_item_id", sa.Uuid(), nullable=False),
        sa.Column("manager_id", sa.Uuid(), nullable=False),
        sa.Column("score", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        *_audit_columns(),
        sa.ForeignKeyConstraint(["intel_item_id"], ["intel_items.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["manager_id"], ["staff.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "org_id", "intel_item_id", "manager_id", name="uq_intel_match_item_manager"
        ),
    )
    op.create_index("ix_intel_matches_item", "intel_matches", ["intel_item_id"])
    op.create_index("ix_intel_matches_manager", "intel_matches", ["manager_id"])

    op.create_table(
        "intel_alerts",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("manager_id", sa.Uuid(), nullable=False),
        sa.Column("digest_date", sa.Date(), nullable=False),
        sa.Column("scheduled_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("read_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("item_count", sa.Integer(), nullable=False),
        sa.Column("urgent_count", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        *_audit_columns(),
        sa.ForeignKeyConstraint(["manager_id"], ["staff.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "org_id", "manager_id", "digest_date", name="uq_intel_alert_manager_day"
        ),
    )
    op.create_index("ix_intel_alerts_manager", "intel_alerts", ["manager_id"])
    op.create_index("ix_intel_alerts_digest_date", "intel_alerts", ["digest_date"])

    op.create_table(
        "intel_alert_items",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("site_id", sa.Uuid(), nullable=True),
        sa.Column("alert_id", sa.Uuid(), nullable=False),
        sa.Column("intel_item_id", sa.Uuid(), nullable=False),
        sa.Column("manager_id", sa.Uuid(), nullable=False),
        sa.Column("is_urgent", sa.Boolean(), nullable=False),
        sa.Column("matched_score", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["alert_id"], ["intel_alerts.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["intel_item_id"], ["intel_items.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "org_id", "manager_id", "intel_item_id", name="uq_intel_alert_item_once"
        ),
    )
    op.create_index("ix_intel_alert_items_alert", "intel_alert_items", ["alert_id"])

    op.create_table(
        "notification_outbox",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("alert_id", sa.Uuid(), nullable=False),
        sa.Column("recipient_id", sa.Uuid(), nullable=False),
        sa.Column("recipient_account_type", sa.String(length=16), nullable=False),
        sa.Column("channel", sa.String(length=32), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("message_ref", sa.String(length=64), nullable=False),
        *_audit_columns(),
        sa.ForeignKeyConstraint(["alert_id"], ["intel_alerts.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_notification_outbox_recipient", "notification_outbox", ["recipient_id"])


def downgrade() -> None:
    op.drop_table("notification_outbox")
    op.drop_table("intel_alert_items")
    op.drop_table("intel_alerts")
    op.drop_table("intel_matches")
    op.drop_table("intel_items")
    op.drop_table("staff")
