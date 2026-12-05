"""AC1b：当天汇总已经发出后，同一经理又来新条目时立即补发（同一 alert_id 二次投递）。"""

from __future__ import annotations

from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.clock import as_utc
from app.models.intel import IntelAlert, IntelItem, NotificationOutbox, Staff
from app.services import alerting
from tests.conftest import make_item, shanghai


def _approve(session, item_id, actor_id, clock, settings):
    item = session.get(IntelItem, item_id)
    actor = session.get(Staff, actor_id)
    return alerting.approve_item(session, item, actor, clock, settings)


def test_merge_after_sent_rerenders_and_resends_same_alert(engine, clock, settings, seed, notifier):
    manager = seed["manager_a"]
    clock.set(shanghai(2026, 12, 5, 10, 0))
    first_id, _ = make_item(engine, [(manager, 92)], title="上午审批的条目")

    with Session(engine) as session:
        _approve(session, first_id, seed["editor"], clock, settings)
        session.commit()
        first_dispatch = alerting.dispatch_due_alerts(session, clock, settings, notifier)
        session.commit()
        assert first_dispatch.delivered == 1
        alert = session.scalars(select(IntelAlert)).one()
        alert_id = alert.id
        assert alert.status == "sent"
        assert alert.revision == 1
        outbox = session.scalars(select(NotificationOutbox)).all()
        assert len(outbox) == 1 and outbox[0].alert_id == alert_id

    clock.set(shanghai(2026, 12, 5, 11, 0))
    second_id, _ = make_item(engine, [(manager, 88)], title="上午追加的条目")
    with Session(engine) as session:
        result = _approve(session, second_id, seed["editor"], clock, settings)
        session.commit()
        assert result.created_alerts == 0
        assert result.merged_items == 1

        alert = session.scalars(select(IntelAlert)).one()
        assert alert.id == alert_id, "同一天同一经理仍合并进同一条汇总"
        assert alert.revision == 2, "二次投递升版"
        assert alert.status == "pending", "已发出的汇总回到待发状态"
        assert alert.sent_at is None
        assert alert.item_count == 2
        assert alert.urgent_count == 0
        assert alert.entry_date == date(2026, 12, 5)
        assert alert.digest_date == date(2026, 12, 5)
        assert "上午审批的条目" in alert.body and "上午追加的条目" in alert.body
        assert as_utc(alert.scheduled_at) == as_utc(clock.now()), "立即补发，不等下一个整点"

    with Session(engine) as session:
        second_dispatch = alerting.dispatch_due_alerts(session, clock, settings, notifier)
        session.commit()
        assert second_dispatch.delivered == 1
        assert second_dispatch.alert_ids == [str(alert_id)]
        alert = session.scalars(select(IntelAlert)).one()
        assert alert.status == "sent"
        outbox = session.scalars(select(NotificationOutbox)).all()
        assert len(outbox) == 2, "同一条提醒二次投递产生两条投递记录"
        assert {row.alert_id for row in outbox} == {alert_id}
        assert len(notifier.calls) == 2


def test_merge_after_read_reopens(engine, clock, settings, seed, notifier):
    manager = seed["manager_a"]
    clock.set(shanghai(2026, 12, 5, 9, 0))
    first_id, _ = make_item(engine, [(manager, 90)], title="已读前的条目")

    with Session(engine) as session:
        _approve(session, first_id, seed["editor"], clock, settings)
        session.commit()
        alerting.dispatch_due_alerts(session, clock, settings, notifier)
        session.commit()
        alert = session.scalars(select(IntelAlert)).one()
        alerting.mark_alert_read(session, alert, clock)
        session.commit()
        assert alert.status == "read"

    clock.set(shanghai(2026, 12, 5, 12, 0))
    second_id, _ = make_item(engine, [(manager, 91)], title="已读后追加的条目")
    with Session(engine) as session:
        _approve(session, second_id, seed["editor"], clock, settings)
        session.commit()
        alert = session.scalars(select(IntelAlert)).one()
        assert alert.status == "pending"
        assert alert.read_at is None
        assert alert.revision == 2
        assert alert.item_count == 2
