"""AC4：提醒接收人只有员工账号，不含会员账号。"""

from __future__ import annotations

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import NonEmployeeRecipient
from app.models.intel import EMPLOYEE, IntelAlert, IntelItem, NotificationOutbox, Staff
from app.services import alerting
from app.services.notify import StubInAppNotifier
from tests.conftest import ORG_ID, make_item


def test_member_account_never_becomes_recipient(engine, clock, settings, seed, notifier):
    member = seed["member"]
    manager = seed["manager_a"]
    item_id, _ = make_item(
        engine,
        [(manager, 96), (member, 99)],
        title="同时匹配员工与会员账号的条目",
    )

    with Session(engine) as session:
        item = session.get(IntelItem, item_id)
        actor = session.get(Staff, seed["editor"])
        result = alerting.approve_item(session, item, actor, clock, settings)
        session.commit()

        assert result.created_alerts == 1
        assert result.non_employee_skipped == 1, "会员账号匹配必须被跳过并计数"

        alerts = session.scalars(select(IntelAlert)).all()
        assert len(alerts) == 1
        assert alerts[0].manager_id == manager

        alerting.dispatch_due_alerts(session, clock, settings, notifier)
        session.commit()

        outbox = session.scalars(select(NotificationOutbox)).all()
        assert len(outbox) == 1
        assert outbox[0].recipient_id == manager
        assert outbox[0].recipient_account_type == EMPLOYEE
        assert all(record.recipient_id != member for record in outbox)
        assert all(call["recipient_id"] != str(member) for call in notifier.calls)


def test_notifier_refuses_member_recipient(engine, clock, seed):
    notifier = StubInAppNotifier(clock=clock)
    with Session(engine) as session:
        member = session.get(Staff, seed["member"])
        alert = IntelAlert(
            org_id=ORG_ID,
            manager_id=member.id,
            entry_date=clock.now().date(),
            digest_date=clock.now().date(),
            scheduled_at=clock.now(),
            status="pending",
        )
        session.add(alert)
        session.flush()
        with pytest.raises(NonEmployeeRecipient):
            notifier.send(session, member, alert)
        session.rollback()


def test_member_account_cannot_open_manager_workbench(client, seed):
    response = client.get("/api/intel/alerts", headers={"X-Staff-Id": str(seed["member"])})
    assert response.status_code == 403


def test_manager_workbench_only_returns_own_alerts(client, seed, engine, clock, notifier, settings):
    manager_a = seed["manager_a"]
    manager_b = seed["manager_b"]
    item_a, _ = make_item(engine, [(manager_a, 95)], title="只发给经理甲")
    item_b, _ = make_item(engine, [(manager_b, 95)], title="只发给经理乙")

    with Session(engine) as session:
        actor = session.get(Staff, seed["editor"])
        for item_id in (item_a, item_b):
            item = session.get(IntelItem, item_id)
            alerting.approve_item(session, item, actor, clock, settings)
        session.commit()
        alerting.dispatch_due_alerts(session, clock, settings, notifier)
        session.commit()

    only_a = client.get("/api/intel/alerts", headers={"X-Staff-Id": str(manager_a)}).json()
    only_b = client.get("/api/intel/alerts", headers={"X-Staff-Id": str(manager_b)}).json()
    assert only_a["total"] == 1
    assert only_b["total"] == 1
    assert only_a["items"][0]["id"] != only_b["items"][0]["id"]
    assert "只发给经理甲" in only_a["items"][0]["body"]
    assert "只发给经理甲" not in only_b["items"][0]["body"]
