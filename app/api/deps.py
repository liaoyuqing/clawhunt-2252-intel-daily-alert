"""FastAPI 依赖：会话、配置、时钟、通知器、当前登录账号。"""

from __future__ import annotations

import uuid
from collections.abc import Iterator

from fastapi import Depends, Header, HTTPException, Request
from sqlalchemy.orm import Session

from app.config import Settings
from app.core.clock import Clock
from app.models.intel import EMPLOYEE, Staff


def get_db(request: Request) -> Iterator[Session]:
    factory = request.app.state.session_factory
    session = factory()
    try:
        yield session
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_clock(request: Request) -> Clock:
    return request.app.state.clock


def get_notifier(request: Request):
    return request.app.state.notifier


def current_staff(
    request: Request,
    x_staff_id: str | None = Header(default=None, alias="X-Staff-Id"),
    db: Session = Depends(get_db),
) -> Staff:
    """身份来自平台网关注入的 X-Staff-Id 头。

    对接点：正式环境由统一登录网关校验会话后注入，本服务不解析密码、不保存令牌。
    """

    if not x_staff_id:
        raise HTTPException(
            status_code=401, detail="缺少 X-Staff-Id：应由平台网关注入当前登录员工身份"
        )
    try:
        staff_id = uuid.UUID(x_staff_id)
    except ValueError:
        raise HTTPException(status_code=401, detail="X-Staff-Id 不是合法 UUID") from None
    staff = db.get(Staff, staff_id)
    if staff is None or staff.deleted_at is not None:
        raise HTTPException(status_code=401, detail="账号不存在或已停用")
    return staff


def current_employee(staff: Staff = Depends(current_staff)) -> Staff:
    """会员经理工作台只对员工账号开放，会员账号一律 403。"""

    if staff.account_type != EMPLOYEE:
        raise HTTPException(status_code=403, detail="会员账号无权访问会员经理工作台")
    return staff


def require_role(*roles: str):
    def guard(staff: Staff = Depends(current_staff)) -> Staff:
        if staff.account_type != EMPLOYEE or staff.role not in roles:
            raise HTTPException(status_code=403, detail="当前账号无权执行该操作")
        return staff

    return guard
