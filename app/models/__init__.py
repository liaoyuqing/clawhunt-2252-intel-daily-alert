"""模型包：导入即注册全部表映射。"""

from app.models.base import Base
from app.models.intel import (
    IntelAlert,
    IntelAlertItem,
    IntelItem,
    IntelMatch,
    NotificationOutbox,
    Staff,
)

__all__ = [
    "Base",
    "Staff",
    "IntelItem",
    "IntelMatch",
    "IntelAlert",
    "IntelAlertItem",
    "NotificationOutbox",
]
