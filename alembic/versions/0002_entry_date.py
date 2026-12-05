"""新增审批日字段：intel_alerts.entry_date 与 intel_alert_items.approved_date。

Revision ID: 0002_entry_date
Revises: 0001_init
Create Date: 2026-12-05

语义：entry_date 是这批条目的归属审批日（本地日期），digest_date 是投递日；
approved_date 记录每条明细条目自身的审批日，便于逐条追溯，避免日期错位。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0002_entry_date"
down_revision = "0001_init"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 1) 汇总表：先加可空列，用 digest_date 回填历史数据，再收紧为非空并加索引。
    with op.batch_alter_table("intel_alerts") as batch:
        batch.add_column(sa.Column("entry_date", sa.Date(), nullable=True))
    op.execute(
        "UPDATE intel_alerts SET entry_date = digest_date WHERE entry_date IS NULL"
    )
    with op.batch_alter_table("intel_alerts") as batch:
        batch.alter_column("entry_date", existing_type=sa.Date(), nullable=False)
        batch.create_index("ix_intel_alerts_entry_date", ["entry_date"])

    # 2) 明细表：审批日回填自所属汇总的 entry_date，逐条可追溯。
    with op.batch_alter_table("intel_alert_items") as batch:
        batch.add_column(sa.Column("approved_date", sa.Date(), nullable=True))
    op.execute(
        "UPDATE intel_alert_items SET approved_date = ("
        " SELECT a.entry_date FROM intel_alerts a WHERE a.id = intel_alert_items.alert_id"
        ") WHERE approved_date IS NULL"
    )
    with op.batch_alter_table("intel_alert_items") as batch:
        batch.alter_column("approved_date", existing_type=sa.Date(), nullable=False)
        batch.create_index("ix_intel_alert_items_approved_date", ["approved_date"])


def downgrade() -> None:
    with op.batch_alter_table("intel_alert_items") as batch:
        batch.drop_index("ix_intel_alert_items_approved_date")
        batch.drop_column("approved_date")
    with op.batch_alter_table("intel_alerts") as batch:
        batch.drop_index("ix_intel_alerts_entry_date")
        batch.drop_column("entry_date")
