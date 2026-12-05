"""站内通知端点强制 HTTPS：明文端点直接拒配，只有显式开关才放行，重定向也不允许降级。"""

from __future__ import annotations

import urllib.error
import urllib.request
from datetime import date

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.intel import IntelAlert, NotificationOutbox, Staff
from app.services.notify import HttpInAppNotifier, _HttpsOnlyRedirectHandler
from tests.conftest import ORG_ID, SITE_ID


class _FakeResponse:
    status = 200

    def __init__(self, body: bytes) -> None:
        self._body = body

    def read(self) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _FakeOpener:
    def __init__(self, body: bytes = b'{"message_id": "msg-1"}') -> None:
        self.requests: list[urllib.request.Request] = []
        self._body = body

    def open(self, request, timeout=None):
        self.requests.append(request)
        return _FakeResponse(self._body)


def test_http_endpoint_rejected_without_flag():
    with pytest.raises(ValueError) as excinfo:
        HttpInAppNotifier("http://intel.example.test/notify")
    assert "https://" in str(excinfo.value)


def test_https_endpoint_accepted():
    notifier = HttpInAppNotifier("https://intel.example.test/notify")
    assert notifier.endpoint.startswith("https://")


def test_https_notifier_refuses_plain_http_redirect():
    handler = _HttpsOnlyRedirectHandler()
    request = urllib.request.Request("https://intel.example.test/notify")
    with pytest.raises(urllib.error.URLError):
        handler.redirect_request(request, None, 302, "Found", {}, "http://intel.example.test/notify")


def test_insecure_flag_allows_http_and_records_outbox(engine, clock, seed):
    opener = _FakeOpener()
    notifier = HttpInAppNotifier(
        "http://intel.example.test/notify",
        clock=clock,
        allow_insecure=True,
        opener=opener,
    )
    with Session(engine) as session:
        recipient = session.get(Staff, seed["manager_a"])
        alert = IntelAlert(
            org_id=ORG_ID,
            site_id=SITE_ID,
            manager_id=recipient.id,
            entry_date=date(2026, 12, 5),
            digest_date=date(2026, 12, 5),
            scheduled_at=clock.now(),
            status="pending",
            item_count=1,
            urgent_count=0,
            title="情报简报",
            body="测试正文",
        )
        session.add(alert)
        session.flush()
        ref = notifier.send(session, recipient, alert)
        session.commit()

        assert ref == "msg-1"
        assert opener.requests[0].full_url == "http://intel.example.test/notify"
        rows = session.scalars(select(NotificationOutbox)).all()
        assert len(rows) == 1
        assert rows[0].alert_id == alert.id
