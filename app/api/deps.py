"""FastAPI 依赖：会话、配置、时钟、通知器、当前登录账号。"""

from __future__ import annotations

import hashlib
import hmac
import uuid
from collections.abc import Iterator

from fastapi import Depends, Header, HTTPException, Request
from sqlalchemy.orm import Session

from app.config import Settings
from app.core.clock import Clock, as_utc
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


def _verify_gateway_signature(
    request: Request,
    staff_id: str,
    signature: str | None,
    timestamp: str | None,
) -> None:
    """校验平台网关注入的身份签名（HMAC-SHA256）。

    签名原文 = staff_id + "\n" + epoch 秒时间戳，密钥由 INTEL_GATEWAY_SECRET 注入。
    未配置密钥时只允许本地演示（README「对接点」已标注生产必须配置）。
    """

    settings: Settings = request.app.state.settings
    secret = settings.gateway_secret
    if not secret:
        return
    if not signature or not timestamp:
        raise HTTPException(
            status_code=401,
            detail="缺少网关签名头：需要 X-Staff-Signature 与 X-Gateway-Timestamp",
        )
    try:
        issued_at = int(timestamp)
    except (TypeError, ValueError):
        raise HTTPException(
            status_code=401, detail="X-Gateway-Timestamp 不是合法的 epoch 秒"
        ) from None
    now = int(as_utc(request.app.state.clock.now()).timestamp())
    if abs(now - issued_at) > settings.signature_window_seconds:
        raise HTTPException(
            status_code=401, detail="网关时间戳超出允许窗口，疑似重放请求"
        )
    expected = hmac.new(
        secret.encode("utf-8"),
        (staff_id + "\n" + str(issued_at)).encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    if not hmac.compare_digest(expected, signature.strip().lower()):
        raise HTTPException(status_code=401, detail="网关签名校验失败")


def current_staff(
    request: Request,
    x_staff_id: str | None = Header(default=None, alias="X-Staff-Id"),
    x_staff_signature: str | None = Header(default=None, alias="X-Staff-Signature"),
    x_gateway_timestamp: str | None = Header(default=None, alias="X-Gateway-Timestamp"),
    db: Session = Depends(get_db),
) -> Staff:
    """身份来自平台网关注入的 X-Staff-Id 头，并用 HMAC 签名防止伪造。

    对接点：正式环境由统一登录网关校验会话后注入 X-Staff-Id、X-Staff-Signature、
    X-Gateway-Timestamp；本服务不解析密码、不保存用户令牌，只保存一个共享密钥。
    """

    if not x_staff_id:
        raise HTTPException(
            status_code=401, detail="缺少 X-Staff-Id：应由平台网关注入当前登录员工身份"
        )
    _verify_gateway_signature(request, x_staff_id, x_staff_signature, x_gateway_timestamp)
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
