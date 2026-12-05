"""AC3b：跨审批日拆分。

12-05 19:30 审批的条目投递日顺延到 12-06 09:00；12-06 08:00 又审批一条。
两条的 entry_date 不同（12-05 / 12-06），必须是两条提醒，互不合并，
否则 12-05 的提醒会被 12-06 早上的条目提前发走。
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.intel import IntelAlert, IntelItem, Staff
from app.services import alerting
from tests.conftest import make_item, shanghai

SHANGHAI = timezone(timedelta(hours=8))


def _approve(session, item_id, actor_id, clock, settings):
    item = session.get(IntelItem, item_id)
    actor = session.get(Staff, actor_id)
    return alerting.approve_item(session, item, actor, clock, settings)


def _local(moment):
    return moment.replace(tzinfo=timezone.utc).astimezone(SHANGHAI)


def test_cross_day_items_split_by_entry_date(engine, clock, settings, seed, notifier):
    manager = seed["manager_a"]

    late_night, _ = make_item(engine, [(manager, 95)], title="12-05 19:30 审批条目")
    clock.set(shanghai(2026, 12, 5, 19, 30))
    with Session(engine) as session:
        _approve(session, late_night, seed["editor"], clock, settings)
        session.commit()

    morning, _ = make_item(engine, [(manager, 96)], title="12-06 08:00 审批条目")
    clock.set(shanghai(2026, 12, 6, 8, 0))
    with Session(engine) as session:
        result = _approve(session, morning, seed["editor"], clock, settings)
        session.commit()
        assert result.created_alerts == 1, "跨审批日必须新建提醒，不能并进 12-05 的汇总"

        alerts = session.scalars(select(IntelAlert).order_by(IntelAlert.entry_date)).all()
        assert len(alerts) == 2
        first, second = alerts
        assert first.id != second.id
        assert first.entry_date == date(2026, 12, 5)
        assert first.digest_date == date(2026, 12, 6)
        assert _local(first.scheduled_at) == datetime(2026, 12, 6, 9, 0, tzinfo=SHANGHAI)
        assert first.item_count == 1
        assert second.entry_date == date(2026, 12, 6)
        assert second.digest_date == date(2026, 12, 6)
        assert _local(second.scheduled_at) == datetime(2026, 12, 6, 8, 0, tzinfo=SHANGHAI)
        assert second.item_count == 1

        dispatched = alerting.dispatch_due_alerts(session, clock, settings, notifier)
        session.commit()
        assert dispatched.delivered == 1
        assert dispatched.not_due == 1
        assert [call["alert_id"] for call in notifier.calls] == [str(second.id)]
        session.refresh(first)
        session.refresh(second)
        assert first.status == "pending", "19:30 的提醒不能被 08:00 的调度提前发走"
        assert second.status == "sent"

        clock.set(shanghai(2026, 12, 6, 9, 0))
        on_time = alerting.dispatch_due_alerts(session, clock, settings, notifier)
        session.commit()
        assert on_time.delivered == 1
        session.refresh(first)
        assert first.status == "sent"
        assert len(notifier.calls) == 2


def test_next_morning_addition_merges_into_same_entry_date_only(engine, clock, settings, seed):
    """12-06 早上再加一条，只并进 12-06 的汇总，12-05 的汇总保持 1 条。"""

    manager = seed["manager_a"]
    late_night, _ = make_item(engine, [(manager, 95)], title="12-05 晚间条目")
    clock.set(shanghai(2026, 12, 5, 19, 30))
    with Session(engine) as session:
        _approve(session, late_night, seed["editor"], clock, settings)
        session.commit()

    morning_one, _ = make_item(engine, [(manager, 95)], title="12-06 早上第一条")
    clock.set(shanghai(2026, 12, 6, 8, 0))
    with Session(engine) as session:
        _approve(session, morning_one, seed["editor"], clock, settings)
        session.commit()

    morning_two, _ = make_item(engine, [(manager, 95)], title="12-06 早上第二条")
    clock.set(shanghai(2026, 12, 6, 8, 30))
    with Session(engine) as session:
        result = _approve(session, morning_two, seed["editor"], clock, settings)
        session.commit()
        assert result.created_alerts == 0
        assert result.merged_items == 1
        alerts = session.scalars(select(IntelAlert).order_by(IntelAlert.entry_date)).all()
        assert len(alerts) == 2
        first, second = alerts
        assert first.entry_date == date(2026, 12, 5)
        assert first.item_count == 1
        assert second.entry_date == date(2026, 12, 6)
        assert second.item_count == 2
