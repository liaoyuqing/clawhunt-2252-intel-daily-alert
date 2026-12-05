"""AC3：18:00 之后审批通过产生的提醒在次日 09:00 发出（时间模拟）。"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.intel import IntelAlert, IntelAlertItem, IntelItem, Staff
from app.services import alerting
from tests.conftest import make_item, shanghai

SHANGHAI = timezone(timedelta(hours=8))


def _approve(session, item_id, actor_id, clock, settings):
    item = session.get(IntelItem, item_id)
    actor = session.get(Staff, actor_id)
    return alerting.approve_item(session, item, actor, clock, settings)


def test_after_18_scheduled_next_morning(engine, clock, settings, seed):
    manager = seed["manager_a"]
    item_id, _ = make_item(engine, [(manager, 94)], title="19:30 审批的条目")

    clock.set(shanghai(2026, 12, 5, 19, 30))
    with Session(engine) as session:
        result = _approve(session, item_id, seed["editor"], clock, settings)
        session.commit()
        assert result.created_alerts == 1

        alert = session.scalars(select(IntelAlert)).one()
        assert alert.digest_date == date(2026, 12, 6), "投递日顺延到次日"
        assert alert.entry_date == date(2026, 12, 5), "审批日不丢：entry_date 仍是 12-05"
        assert "审批日 2026-12-05" in alert.body
        assert alert.scheduled_at.replace(tzinfo=timezone.utc).astimezone(SHANGHAI) == datetime(
            2026, 12, 6, 9, 0, tzinfo=SHANGHAI
        )
        assert alert.status == "pending"
        link = session.scalars(select(IntelAlertItem)).one()
        assert link.approved_date == date(2026, 12, 5), "每条明细都记录自己的审批日"


def test_dispatch_waits_until_next_day_0900(engine, clock, settings, seed, notifier):
    manager = seed["manager_a"]
    item_id, _ = make_item(engine, [(manager, 94)], title="跨日投递条目")

    clock.set(shanghai(2026, 12, 5, 19, 30))
    with Session(engine) as session:
        _approve(session, item_id, seed["editor"], clock, settings)
        session.commit()

        clock.set(shanghai(2026, 12, 5, 20, 0))
        early = alerting.dispatch_due_alerts(session, clock, settings, notifier)
        session.commit()
        assert early.delivered == 0
        assert early.not_due == 1
        assert notifier.calls == []

        clock.set(shanghai(2026, 12, 6, 8, 59))
        still_early = alerting.dispatch_due_alerts(session, clock, settings, notifier)
        session.commit()
        assert still_early.delivered == 0

        clock.set(shanghai(2026, 12, 6, 9, 0))
        on_time = alerting.dispatch_due_alerts(session, clock, settings, notifier)
        session.commit()
        assert on_time.delivered == 1
        assert len(notifier.calls) == 1
        alert = session.scalars(select(IntelAlert)).one()
        assert alert.status == "sent"
        assert alert.sent_at is not None


def test_boundary_1759_and_1800_merge_within_same_entry_date(engine, clock, settings, seed):
    """同一天 17:59 与 18:00 各审批一条：同一审批日合并为一条，按较晚的计划次日 09:00 发出。"""

    manager = seed["manager_a"]

    early_item, _ = make_item(engine, [(manager, 90)], title="17:59 审批")
    clock.set(shanghai(2026, 12, 5, 17, 59))
    with Session(engine) as session:
        _approve(session, early_item, seed["editor"], clock, settings)
        session.commit()
        alert = session.scalars(select(IntelAlert)).one()
        assert alert.entry_date == date(2026, 12, 5)
        assert alert.digest_date == date(2026, 12, 5), "首条按立即投递计划"

    late_item, _ = make_item(engine, [(manager, 90)], title="18:00 审批")
    clock.set(shanghai(2026, 12, 5, 18, 0))
    with Session(engine) as session:
        result = _approve(session, late_item, seed["editor"], clock, settings)
        session.commit()
        assert result.created_alerts == 0
        assert result.merged_items == 1
        alerts = session.scalars(select(IntelAlert)).all()
        assert len(alerts) == 1, "同一审批日只有一条汇总，18:00 那条不会另起一条"
        alert = alerts[0]
        assert alert.entry_date == date(2026, 12, 5)
        assert alert.digest_date == date(2026, 12, 6), "合并后取较晚计划，投递日顺延到次日"
        assert alert.scheduled_at.replace(tzinfo=timezone.utc).astimezone(
            SHANGHAI
        ) == datetime(2026, 12, 6, 9, 0, tzinfo=SHANGHAI)
        assert alert.item_count == 2
        assert alert.status == "pending"


def test_pending_alert_not_readable_as_read_before_sent(client, seed, engine, clock, settings):
    manager = seed["manager_a"]
    item_id, _ = make_item(engine, [(manager, 90)], title="未发出提醒")
    clock.set(shanghai(2026, 12, 5, 19, 0))
    with Session(engine) as session:
        _approve(session, item_id, seed["editor"], clock, settings)
        session.commit()
        alert_id = str(session.scalars(select(IntelAlert)).one().id)

    response = client.post(
        "/api/intel/alerts/" + alert_id + "/read",
        headers={"X-Staff-Id": str(manager)},
    )
    assert response.status_code == 409
