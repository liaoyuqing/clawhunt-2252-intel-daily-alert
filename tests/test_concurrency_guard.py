"""并发保护：唯一键 + FOR UPDATE + SAVEPOINT 降级合并 + 投递 SKIP LOCKED。"""

from __future__ import annotations

import uuid
from datetime import date
from types import SimpleNamespace

from sqlalchemy import func, select
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session

from app.models.intel import IntelAlert, IntelItem, Staff
from app.services import alerting
from tests.conftest import ORG_ID, SITE_ID, make_item, shanghai

DAY = date(2026, 12, 5)


def test_unique_conflict_degrades_to_merge_instead_of_500(engine, seed, clock, settings):
    """并发插入撞唯一键：捕获 IntegrityError 后合并到既有汇总，不抛异常。"""

    with Session(engine) as other:
        manager = other.get(Staff, seed["manager_a"])
        winner = alerting._insert_alert(
            other, ORG_ID, SITE_ID, manager, clock.now(), DAY, DAY
        )
        assert winner is not None
        winner_id = winner.id
        other.commit()

    with Session(engine) as session:
        manager = session.get(Staff, seed["manager_a"])
        # 对手已提交同键记录，这里再插入必然撞唯一键；函数必须吞掉异常返回 None
        blocked = alerting._insert_alert(
            session, ORG_ID, SITE_ID, manager, clock.now(), DAY, DAY
        )
        assert blocked is None

        # 走完整路径：读不到 → 插入冲突 → 重新加锁读取 → 合并
        alert, created = alerting.get_or_create_alert(
            session, ORG_ID, SITE_ID, manager, clock.now(), DAY, DAY
        )
        session.commit()
        assert created is False
        assert alert.id == winner_id
        assert session.scalar(select(func.count()).select_from(IntelAlert)) == 1


def test_concurrent_same_day_approvals_share_one_alert(engine, seed, clock, settings):
    """同一经理同一天两批审批：只产生 1 条汇总，第二批走合并分支且不抛异常。"""

    manager = seed["manager_a"]
    clock.set(shanghai(2026, 12, 5, 10, 0))
    first_id, _ = make_item(engine, [(manager, 92)], title="并发条目一")
    second_id, _ = make_item(engine, [(manager, 90)], title="并发条目二")

    results = []
    for item_id in (first_id, second_id):
        with Session(engine) as session:
            item = session.get(IntelItem, item_id)
            actor = session.get(Staff, seed["editor"])
            results.append(alerting.approve_item(session, item, actor, clock, settings))
            session.commit()

    assert results[0].created_alerts == 1 and results[0].merged_items == 0
    assert results[1].created_alerts == 0 and results[1].merged_items == 1
    assert results[0].alert_ids == results[1].alert_ids

    with Session(engine) as session:
        alerts = session.scalars(select(IntelAlert)).all()
        assert len(alerts) == 1
        assert alerts[0].item_count == 2


def test_dispatch_is_idempotent_across_ticks(engine, seed, clock, settings, notifier):
    """两条到期待发提醒，两次 tick 合计只投递 2 次，不重复发送。"""

    clock.set(shanghai(2026, 12, 5, 10, 0))
    item_id, _ = make_item(
        engine, [(seed["manager_a"], 92), (seed["manager_b"], 90)], title="并发投递条目"
    )
    with Session(engine) as session:
        item = session.get(IntelItem, item_id)
        actor = session.get(Staff, seed["editor"])
        alerting.approve_item(session, item, actor, clock, settings)
        session.commit()

    with Session(engine) as session:
        first = alerting.dispatch_due_alerts(session, clock, settings, notifier)
        session.commit()
    with Session(engine) as session:
        second = alerting.dispatch_due_alerts(session, clock, settings, notifier)
        session.commit()

    assert first.delivered == 2 and first.failed == 0
    assert second.scanned == 0 and second.delivered == 0
    assert len(notifier.calls) == 2


def test_postgres_locking_sql_contains_for_update(engine, seed):
    """PostgreSQL 方言下审批查询带 FOR UPDATE、投递查询带 FOR UPDATE SKIP LOCKED。"""

    class _FakeBind:
        dialect = SimpleNamespace(name="postgresql")

    class _FakeSession:
        def get_bind(self):
            return _FakeBind()

    manager_id = uuid.uuid4()
    stmt = alerting.with_row_lock(
        alerting.build_alert_select(ORG_ID, manager_id, DAY), _FakeSession()
    )
    sql = str(stmt.compile(dialect=postgresql.dialect()))
    assert "FOR UPDATE" in sql
    assert "FOR UPDATE SKIP LOCKED" not in sql

    dispatch_stmt = alerting.with_row_lock(
        select(IntelAlert).where(IntelAlert.status == "pending"),
        _FakeSession(),
        skip_locked=True,
    )
    dispatch_sql = str(dispatch_stmt.compile(dialect=postgresql.dialect()))
    assert "FOR UPDATE SKIP LOCKED" in dispatch_sql

    # SQLite（单元测试与本地演示）不支持行锁，必须退化为普通查询
    with Session(engine) as session:
        plain = alerting.with_row_lock(
            alerting.build_alert_select(ORG_ID, manager_id, DAY), session
        )
    assert "FOR UPDATE" not in str(plain.compile(dialect=postgresql.dialect()))
