"""通知发件箱持久化：先落 pending 再发送，失败置 failed，重试器补发。"""

from __future__ import annotations

import urllib.error
from datetime import date

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.intel import IntelAlert, IntelItem, NotificationOutbox, Staff
from app.services import alerting
from app.services.notify import HttpInAppNotifier, RetryResult, retry_pending_outbox
from tests.conftest import ORG_ID, SITE_ID, make_item, shanghai

DAY = date(2026, 12, 5)
ENDPOINT = "https://intel.example.test/api/in-app/notify"


class _Response:
    def __init__(self, payload: bytes) -> None:
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self) -> bytes:
        return self.payload


class _FlakyOpener:
    """第一次投递抛网络错误，之后成功。"""

    def __init__(self) -> None:
        self.calls = 0

    def open(self, request, timeout=None):
        self.calls += 1
        if self.calls == 1:
            raise urllib.error.URLError("模拟网络中断")
        return _Response(b'{"message_id": "m-retry"}')


def _new_alert(session, manager):
    alert = alerting._insert_alert(
        session, ORG_ID, SITE_ID, manager, shanghai(2026, 12, 5, 10, 0), DAY, DAY
    )
    session.flush()
    return alert


def test_stub_records_sent_outbox_row(engine, seed, clock, notifier):
    with Session(engine) as session:
        manager = session.get(Staff, seed["manager_a"])
        alert = _new_alert(session, manager)
        alert_id = alert.id
        ref = notifier.send(session, manager, alert)
        session.commit()

    with Session(engine) as session:
        row = session.scalars(select(NotificationOutbox)).one()
        assert row.status == "sent"
        assert row.attempts == 1
        assert row.last_error == ""
        assert row.message_ref == ref
        assert row.delivered_at is not None
        assert row.alert_id == alert_id


def test_http_failure_marks_failed_then_retry_sends(engine, seed, clock, settings):
    opener = _FlakyOpener()
    notifier = HttpInAppNotifier(ENDPOINT, clock=clock, opener=opener)

    with Session(engine) as session:
        manager = session.get(Staff, seed["manager_a"])
        alert = _new_alert(session, manager)
        with pytest.raises(urllib.error.URLError):
            notifier.send(session, manager, alert)
        session.commit()

    with Session(engine) as session:
        row = session.scalars(select(NotificationOutbox)).one()
        assert row.status == "failed"
        assert row.attempts == 2
        assert "模拟网络中断" in row.last_error

        result = retry_pending_outbox(session, settings, notifier)
        session.commit()
        assert isinstance(result, RetryResult)
        assert result.scanned == 1 and result.sent == 1 and result.failed == 0

    with Session(engine) as session:
        row = session.scalars(select(NotificationOutbox)).one()
        assert row.status == "sent"
        assert row.message_ref == "m-retry"
        assert row.last_error == ""
        assert opener.calls == 2


def test_dispatch_keeps_alert_pending_when_delivery_fails(engine, seed, clock, settings):
    opener = _FlakyOpener()
    notifier = HttpInAppNotifier(ENDPOINT, clock=clock, opener=opener)
    manager = seed["manager_a"]
    clock.set(shanghai(2026, 12, 5, 10, 0))
    item_id, _ = make_item(engine, [(manager, 92)], title="网络故障条目")

    with Session(engine) as session:
        item = session.get(IntelItem, item_id)
        actor = session.get(Staff, seed["editor"])
        alerting.approve_item(session, item, actor, clock, settings)
        session.commit()

    with Session(engine) as session:
        first = alerting.dispatch_due_alerts(session, clock, settings, notifier)
        session.commit()
        assert first.delivered == 0 and first.failed == 1
        alert = session.scalars(select(IntelAlert)).one()
        assert alert.status == "pending" and alert.sent_at is None

    with Session(engine) as session:
        second = alerting.dispatch_due_alerts(session, clock, settings, notifier)
        session.commit()
        assert second.delivered == 1
        alert = session.scalars(select(IntelAlert)).one()
        assert alert.status == "sent"
        rows = session.scalars(select(NotificationOutbox)).all()
        assert [row.status for row in rows] == ["failed", "sent"]
