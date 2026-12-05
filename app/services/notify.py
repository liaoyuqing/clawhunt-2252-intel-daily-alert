"""站内通知投递。

平台尚未提供正式的员工通知端点，这里用接口桩先行：
* StubInAppNotifier 只把投递记录写进 notification_outbox 表，不触达任何外部系统。
  **仅用于测试与本地演示**：投递计数保存在进程内存里，进程重启即丢，也不能补发；
  生产环境必须配置 INTEL_NOTIFY_ENDPOINT 切换到 HttpInAppNotifier（app.config
  validate_production_settings 会在启动时强制检查，缺失直接拒绝启动）。
* HttpInAppNotifier 是生产对接适配器，端点由 INTEL_NOTIFY_ENDPOINT 注入，只用标准库 urllib；
  端点必须是 https://，跟随重定向时也只允许 https（防止降级到明文泄露提醒内容）。

发件箱持久化（durability）：两条路径都先写 notification_outbox（status=pending、
attempts=1）再真正发送；成功后置 status=sent、写 delivered_at 与 message_ref；
失败置 status=failed、写 last_error 并 attempts+1。进程崩溃或网络故障留下的
pending / failed 记录由 retry_pending_outbox 补发（入口 scripts/retry_outbox.py）。

两者都强制校验收件人必须是员工账号（account_type=employee），会员账号直接抛
NonEmployeeRecipient，不会被静默投递。
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Protocol

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import NonEmployeeRecipient
from app.models.intel import (
    EMPLOYEE,
    OUTBOX_FAILED,
    OUTBOX_PENDING,
    OUTBOX_RETRYABLE,
    OUTBOX_SENT,
    IntelAlert,
    NotificationOutbox,
    Staff,
)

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

    def resend(
        self, session: Session, record: NotificationOutbox, recipient: Staff, alert: IntelAlert
    ) -> str: ...


class _OutboxMixin:
    """发件箱状态机：先落 pending，再置 sent / failed。"""

    channel = CHANNEL_STUB

    def _open_record(
        self, session: Session, recipient: Staff, alert: IntelAlert, payload: dict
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
            delivered_at=datetime.now(timezone.utc),
            message_ref="",
            status=OUTBOX_PENDING,
            attempts=1,
            last_error="",
        )
        session.add(record)
        session.flush()
        return record

    @staticmethod
    def _mark_sent(
        record: NotificationOutbox, message_ref: str, delivered_at: datetime
    ) -> NotificationOutbox:
        record.status = OUTBOX_SENT
        record.message_ref = message_ref
        record.delivered_at = delivered_at
        record.last_error = ""
        return record

    @staticmethod
    def _mark_failed(record: NotificationOutbox, error: BaseException) -> NotificationOutbox:
        record.status = OUTBOX_FAILED
        record.last_error = (str(error) or error.__class__.__name__)[:255]
        record.attempts = record.attempts + 1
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

    def _now(self) -> datetime:
        clock = getattr(self, "clock", None)
        return clock.now() if clock is not None else datetime.now(timezone.utc)


class StubInAppNotifier(_OutboxMixin):
    """站内通知接口桩：只落发件箱表，不触达任何外部系统。

    仅用于单元测试与本地演示；生产环境必须配置 INTEL_NOTIFY_ENDPOINT 改用
    HttpInAppNotifier，否则 app.main.create_app 启动时直接抛 RuntimeError。
    """

    channel = CHANNEL_STUB

    def __init__(self, clock=None) -> None:
        self.clock = clock
        self.calls: list[dict] = []

    def send(self, session: Session, recipient: Staff, alert: IntelAlert) -> str:
        recipient = self._guard(recipient)
        payload = build_alert_payload(alert)
        record = self._open_record(session, recipient, alert, payload)
        return self._deliver(session, record, recipient, alert)

    def resend(
        self, session: Session, record: NotificationOutbox, recipient: Staff, alert: IntelAlert
    ) -> str:
        recipient = self._guard(recipient)
        return self._deliver(session, record, recipient, alert)

    def _deliver(
        self, session: Session, record: NotificationOutbox, recipient: Staff, alert: IntelAlert
    ) -> str:
        ref = "stub-" + uuid.uuid4().hex[:12]
        self._mark_sent(record, ref, self._now())
        session.flush()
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
        record = self._open_record(session, recipient, alert, payload)
        return self._deliver(session, record, recipient, alert)

    def resend(
        self, session: Session, record: NotificationOutbox, recipient: Staff, alert: IntelAlert
    ) -> str:
        recipient = self._guard(recipient)
        return self._deliver(session, record, recipient, alert)

    def _deliver(
        self, session: Session, record: NotificationOutbox, recipient: Staff, alert: IntelAlert
    ) -> str:
        envelope = dict(record.payload)
        envelope["recipient_id"] = str(recipient.id)
        envelope["type"] = "intel_alert"
        try:
            message_ref = self._post(envelope)
        except BaseException as exc:  # 失败也要落盘，交给重试器
            self._mark_failed(record, exc)
            session.flush()
            raise
        self._mark_sent(record, message_ref, self._now())
        session.flush()
        return message_ref

    def _post(self, envelope: dict) -> str:
        body = json.dumps(envelope, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(
            self.endpoint,
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with self._opener.open(request, timeout=self.timeout) as response:
            raw = response.read().decode("utf-8")
        try:
            return str(json.loads(raw).get("message_id", ""))
        except (ValueError, AttributeError):
            return ""


@dataclass
class RetryResult:
    scanned: int = 0
    sent: int = 0
    failed: int = 0
    skipped: int = 0
    refs: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "scanned": self.scanned,
            "sent": self.sent,
            "failed": self.failed,
            "skipped": self.skipped,
            "refs": self.refs,
        }


def retry_pending_outbox(
    session: Session,
    settings,
    notifier,
    max_attempts: int = 3,
    limit: int = 200,
) -> RetryResult:
    """补发发件箱里 pending / failed 的记录（进程崩溃、网络故障后的兜底）。

    只处理 attempts < max_attempts 的记录；超过上限保留 failed 供人工核查。
    """

    result = RetryResult()
    records = session.scalars(
        select(NotificationOutbox)
        .where(
            NotificationOutbox.status.in_(OUTBOX_RETRYABLE),
            NotificationOutbox.attempts < max_attempts,
            NotificationOutbox.deleted_at.is_(None),
        )
        .order_by(NotificationOutbox.delivered_at)
        .limit(limit)
    ).all()
    for record in records:
        result.scanned += 1
        recipient = session.get(Staff, record.recipient_id)
        alert = session.get(IntelAlert, record.alert_id)
        if recipient is None or alert is None:
            result.skipped += 1
            continue
        if record.status == OUTBOX_PENDING:
            record.attempts = record.attempts + 1
        try:
            notifier.resend(session, record, recipient, alert)
        except Exception as exc:  # noqa: BLE001 - 单条失败不影响其它记录
            if record.status != OUTBOX_FAILED:
                notifier._mark_failed(record, exc)
            result.failed += 1
            continue
        result.sent += 1
        result.refs.append(record.message_ref)
    session.flush()
    return result


def build_notifier(settings, clock) -> InAppNotifier:
    if settings.notify_endpoint:
        return HttpInAppNotifier(
            settings.notify_endpoint,
            clock=clock,
            allow_insecure=getattr(settings, "allow_insecure_notify", False),
        )
    return StubInAppNotifier(clock=clock)
