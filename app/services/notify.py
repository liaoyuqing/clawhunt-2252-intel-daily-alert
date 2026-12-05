"""站内通知接口桩。

平台尚未提供正式的员工通知端点，这里用接口桩先行：
* StubInAppNotifier 只把投递记录写进 notification_outbox 表，不触达任何外部系统；
* HttpInAppNotifier 是生产对接适配器，端点由 INTEL_NOTIFY_ENDPOINT 注入，只用标准库 urllib；
  端点必须是 https://，跟随重定向时也只允许 https（防止降级到明文泄露提醒内容）。

两者都强制校验收件人必须是员工账号（account_type=employee），会员账号直接抛
NonEmployeeRecipient，不会被静默投递。
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone
from typing import Protocol

from sqlalchemy.orm import Session

from app.core.errors import NonEmployeeRecipient
from app.models.intel import EMPLOYEE, IntelAlert, NotificationOutbox, Staff

CHANNEL_STUB = "in_app_stub"
CHANNEL_HTTP = "in_app_http"


class _HttpsOnlyRedirectHandler(urllib.request.HTTPRedirectHandler):
    """只跟随 https 重定向：任何降级到 http 的跳转都直接拒绝。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not newurl.lower().startswith("https://"):
            raise urllib.error.URLError(
                "拒绝跟随非 HTTPS 重定向（可能泄露提醒内容）：" + newurl
            )
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def build_alert_payload(alert: IntelAlert) -> dict:
    """站内通知正文：与工作台 GET /api/intel/alerts 返回的字段保持一致。"""

    return {
        "alert_id": str(alert.id),
        "title": alert.title,
        "body": alert.body,
        "digest_date": alert.digest_date.isoformat(),
        "item_count": alert.item_count,
        "urgent_count": alert.urgent_count,
        "deep_link": "/workbench/intel/alerts/" + str(alert.id),
    }


class InAppNotifier(Protocol):
    def send(self, session: Session, recipient: Staff, alert: IntelAlert) -> str: ...


class _OutboxMixin:
    channel = CHANNEL_STUB

    def _record(
        self,
        session: Session,
        recipient: Staff,
        alert: IntelAlert,
        payload: dict,
        delivered_at: datetime,
        message_ref: str,
    ) -> NotificationOutbox:
        record = NotificationOutbox(
            org_id=alert.org_id,
            site_id=alert.site_id,
            created_by=recipient.id,
            alert_id=alert.id,
            recipient_id=recipient.id,
            recipient_account_type=recipient.account_type,
            channel=self.channel,
            payload=payload,
            delivered_at=delivered_at,
            message_ref=message_ref,
        )
        session.add(record)
        session.flush()
        return record

    @staticmethod
    def _guard(recipient: Staff | None) -> Staff:
        if recipient is None:
            raise NonEmployeeRecipient("收件人不存在，拒绝投递")
        if recipient.account_type != EMPLOYEE:
            raise NonEmployeeRecipient(
                "收件人 " + str(recipient.id) + " 不是员工账号，拒绝投递提醒"
            )
        if recipient.deleted_at is not None:
            raise NonEmployeeRecipient("收件人已停用，拒绝投递")
        return recipient


class StubInAppNotifier(_OutboxMixin):
    """接口桩：只落通知发件箱，测试与本地演示使用。"""

    channel = CHANNEL_STUB

    def __init__(self, clock=None) -> None:
        self.clock = clock
        self.calls: list[dict] = []

    def send(self, session: Session, recipient: Staff, alert: IntelAlert) -> str:
        recipient = self._guard(recipient)
        payload = build_alert_payload(alert)
        delivered_at = (
            self.clock.now() if self.clock is not None else datetime.now(timezone.utc)
        )
        ref = "stub-" + uuid.uuid4().hex[:12]
        self._record(session, recipient, alert, payload, delivered_at, ref)
        self.calls.append(
            {
                "recipient_id": str(recipient.id),
                "recipient_account_type": recipient.account_type,
                "alert_id": str(alert.id),
                "message_ref": ref,
            }
        )
        return ref


class HttpInAppNotifier(_OutboxMixin):
    """生产适配器：POST 到平台员工站内通知接口（由环境变量注入地址）。

    对接点（平台侧待实现）：POST {INTEL_NOTIFY_ENDPOINT}
    body: {"recipient_id": "<员工 UUID>", "type": "intel_alert", "title": ..., "body": ...,
           "deep_link": ..., "alert_id": ...}
    header: Content-Type: application/json；鉴权头由平台网关注入，本服务不保存任何密钥。
    """

    channel = CHANNEL_HTTP

    def __init__(
        self,
        endpoint: str,
        clock=None,
        timeout: float = 5.0,
        allow_insecure: bool = False,
        opener=None,
    ) -> None:
        if not endpoint.lower().startswith("https://") and not allow_insecure:
            raise ValueError(
                "站内通知端点必须是 https://（仅本机演示可设置 INTEL_ALLOW_INSECURE_NOTIFY=1 放行 http）："
                + endpoint
            )
        self.endpoint = endpoint
        self.clock = clock
        self.timeout = timeout
        self.allow_insecure = allow_insecure
        self._opener = opener or urllib.request.build_opener(_HttpsOnlyRedirectHandler())

    def send(self, session: Session, recipient: Staff, alert: IntelAlert) -> str:
        recipient = self._guard(recipient)
        payload = build_alert_payload(alert)
        envelope = dict(payload)
        envelope["recipient_id"] = str(recipient.id)
        envelope["type"] = "intel_alert"
        body = json.dumps(envelope, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(
            self.endpoint,
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with self._opener.open(request, timeout=self.timeout) as response:
            raw = response.read().decode("utf-8")
        message_ref = ""
        try:
            message_ref = str(json.loads(raw).get("message_id", ""))
        except (ValueError, AttributeError):
            message_ref = ""
        delivered_at = self.clock.now() if self.clock is not None else datetime.now(timezone.utc)
        self._record(session, recipient, alert, payload, delivered_at, message_ref)
        return message_ref


def build_notifier(settings, clock) -> InAppNotifier:
    if settings.notify_endpoint:
        return HttpInAppNotifier(
            settings.notify_endpoint,
            clock=clock,
            allow_insecure=getattr(settings, "allow_insecure_notify", False),
        )
    return StubInAppNotifier(clock=clock)
