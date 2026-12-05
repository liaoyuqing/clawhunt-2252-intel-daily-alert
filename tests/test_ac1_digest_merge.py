"""AC1：同一经理当天 3 条高相关条目只生成 1 条汇总提醒。"""

from __future__ import annotations

from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.intel import IntelAlert, IntelAlertItem, IntelItem, Staff
from app.services import alerting
from tests.conftest import ORG_ID, make_item, shanghai


def _approve(session, item_id, actor_id, clock, settings):
    item = session.get(IntelItem, item_id)
    actor = session.get(Staff, actor_id)
    return alerting.approve_item(session, item, actor, clock, settings)


def test_three_items_same_day_become_single_digest(engine, clock, settings, seed, notifier):
    manager = seed["manager_a"]
    item_ids = []
    for index in range(3):
        item_id, _ = make_item(
            engine,
            [(manager, 90 + index)],
            title="政策条目-" + str(index),
            company="企业" + str(index) + "有限公司",
            deadline=date(2026, 12, 20),
        )
        item_ids.append(item_id)

    with Session(engine) as session:
        for item_id in item_ids:
            result = _approve(session, item_id, seed["editor"], clock, settings)
            assert result.created_alerts + result.merged_items == 1
        session.commit()

        alerts = session.scalars(select(IntelAlert)).all()
        assert len(alerts) == 1, "同一天同一经理只能有一条汇总提醒"
        alert = alerts[0]
        assert alert.item_count == 3
        assert alert.manager_id == manager
        assert alert.digest_date == date(2026, 12, 5)
        for index in range(3):
            assert "政策条目-" + str(index) in alert.body
            assert "企业" + str(index) + "有限公司" in alert.body
        assert "原文：https://intel.example.test/" in alert.body

        links = session.scalars(
            select(IntelAlertItem).where(IntelAlertItem.alert_id == alert.id)
        ).all()
        assert len(links) == 3

        dispatched = alerting.dispatch_due_alerts(session, clock, settings, notifier)
        session.commit()
        assert dispatched.delivered == 1
        assert len(notifier.calls) == 1, "3 条条目只应产生 1 次站内通知投递"


def test_staggered_approvals_still_merge_into_one_digest(engine, clock, settings, seed, notifier):
    """10:00 / 11:00 / 14:00 分批审批，中间还投递过一次，最终仍是同一条汇总。"""

    manager = seed["manager_a"]
    pending = []
    for index in range(3):
        item_id, _ = make_item(engine, [(manager, 95)], title="分批条目-" + str(index))
        pending.append(item_id)

    with Session(engine) as session:
        _approve(session, pending[0], seed["editor"], clock, settings)
        session.commit()
        alerting.dispatch_due_alerts(session, clock, settings, notifier)
        session.commit()

        clock.set(shanghai(2026, 12, 5, 11, 0))
        _approve(session, pending[1], seed["editor"], clock, settings)
        session.commit()

        clock.set(shanghai(2026, 12, 5, 14, 0))
        _approve(session, pending[2], seed["editor"], clock, settings)
        session.commit()

        alerts = session.scalars(select(IntelAlert)).all()
        assert len(alerts) == 1
        alert = alerts[0]
        assert alert.item_count == 3
        assert alert.revision == 2, "已投递后再追加条目会升版，避免已读内容被漏看"
        assert alert.item_count == 3
        assert alert.status == "pending"
        assert alert.sent_at is None

        alerting.dispatch_due_alerts(session, clock, settings, notifier)
        session.commit()
        assert alert.status == "sent"
        assert {call["alert_id"] for call in notifier.calls} == {str(alert.id)}
