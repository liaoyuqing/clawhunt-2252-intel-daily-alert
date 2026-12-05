"""汇总唯一键由投递日改为审批日：同一天审批的条目合并，跨天不混。

Revision ID: 0003_entry_key
Revises: 0002_entry_date
Create Date: 2026-12-05

背景：0001 的唯一键是 (org_id, manager_id, digest_date)。18:00 之后审批的条目
digest_date 顺延到次日，会与次日早上新审批的条目撞同一个键而被合并，
若合并后又按补发逻辑置 scheduled_at=now，就把前一天 19:30 的提醒提前到早上发出。
改为 (org_id, manager_id, entry_date)：entry_date 是审批日，跨天天然分开。
"""

from __future__ import annotations

from alembic import op

revision = "0003_entry_key"
down_revision = "0002_entry_date"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("intel_alerts", recreate="always") as batch:
        batch.drop_constraint("uq_intel_alert_manager_day", type_="unique")
        batch.create_unique_constraint(
            "uq_intel_alert_manager_entry", ["org_id", "manager_id", "entry_date"]
        )


def downgrade() -> None:
    with op.batch_alter_table("intel_alerts", recreate="always") as batch:
        batch.drop_constraint("uq_intel_alert_manager_entry", type_="unique")
        batch.create_unique_constraint(
            "uq_intel_alert_manager_day", ["org_id", "manager_id", "digest_date"]
        )
