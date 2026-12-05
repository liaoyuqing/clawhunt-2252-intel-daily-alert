"""通知发件箱增加投递状态列：status / attempts / last_error。

Revision ID: 0004_outbox_status
Revises: 0003_entry_key
Create Date: 2026-12-05

背景：内存桩与 HTTP 适配器都改成「先写发件箱（status=pending）再发送」，
成功后置 sent，失败置 failed 并记录 last_error、attempts+1；
进程崩溃或网络故障留下的 pending/failed 记录由重试器补发。
历史数据在回填时视为已送达（status=sent、attempts=1、last_error 空）。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0004_outbox_status"
down_revision = "0003_entry_key"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("notification_outbox", recreate="always") as batch:
        batch.add_column(
            sa.Column("status", sa.String(16), nullable=False, server_default="sent")
        )
        batch.add_column(
            sa.Column("attempts", sa.Integer(), nullable=False, server_default="1")
        )
        batch.add_column(
            sa.Column("last_error", sa.String(255), nullable=False, server_default="")
        )
    op.create_index(
        "ix_notification_outbox_status", "notification_outbox", ["status"]
    )


def downgrade() -> None:
    op.drop_index("ix_notification_outbox_status", table_name="notification_outbox")
    with op.batch_alter_table("notification_outbox", recreate="always") as batch:
        batch.drop_column("last_error")
        batch.drop_column("attempts")
        batch.drop_column("status")
