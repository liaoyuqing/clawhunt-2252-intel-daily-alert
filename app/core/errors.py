"""领域异常：由 API 层翻译成 4xx。"""

from __future__ import annotations


class IntelError(RuntimeError):
    """本模块所有业务异常的基类。"""


class NonEmployeeRecipient(IntelError):
    """提醒只允许发给员工账号；会员账号一律拒绝。"""


class AlertNotSent(IntelError):
    """提醒尚未发出，不能标记已读。"""


class AlertNotFound(IntelError):
    pass
