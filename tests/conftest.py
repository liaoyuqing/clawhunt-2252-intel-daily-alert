"""测试夹具：内存 SQLite、冻结时钟、演示数据。"""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool

from app.config import Settings
from app.core.clock import FrozenClock
from app.main import create_app
from app.models.base import Base
from app.models.intel import (
    EMPLOYEE,
    MEMBER,
    ROLE_ADMIN,
    ROLE_INTEL_EDITOR,
    ROLE_MEMBER_MANAGER,
    IntelItem,
    IntelMatch,
    Staff,
)
from app.services.notify import StubInAppNotifier

ORG_ID = uuid.UUID("11111111-1111-4111-8111-111111111111")
SITE_ID = uuid.UUID("22222222-2222-4222-8222-222222222222")

SHANGHAI = timezone(timedelta(hours=8))


def shanghai(year: int, month: int, day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=SHANGHAI)


@pytest.fixture()
def settings() -> Settings:
    return Settings(
        database_url="sqlite+pysqlite:///:memory:",
        timezone="Asia/Shanghai",
        digest_hour=9,
        urgent_days=3,
        high_relevance_score=85,
        approval_cutoff_hour=18,
        notify_endpoint="",
        auto_create=False,
    )


@pytest.fixture()
def engine():
    eng = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    Base.metadata.create_all(eng)
    yield eng
    Base.metadata.drop_all(eng)
    eng.dispose()


@pytest.fixture()
def clock() -> FrozenClock:
    return FrozenClock(shanghai(2026, 12, 5, 10, 0))


@pytest.fixture()
def notifier(clock) -> StubInAppNotifier:
    return StubInAppNotifier(clock=clock)


@pytest.fixture()
def app(settings, engine, clock, notifier):
    return create_app(settings=settings, clock=clock, notifier=notifier, engine=engine)


@pytest.fixture()
def client(app) -> TestClient:
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture()
def seed(engine):
    """最小演示数据：1 名情报编辑、2 名会员经理（员工）、1 个会员账号。"""

    from sqlalchemy.orm import Session

    ids = {
        "editor": uuid.uuid4(),
        "manager_a": uuid.uuid4(),
        "manager_b": uuid.uuid4(),
        "member": uuid.uuid4(),
    }
    with Session(engine) as session:
        session.add_all(
            [
                Staff(
                    id=ids["editor"],
                    org_id=ORG_ID,
                    site_id=SITE_ID,
                    name="情报编辑",
                    role=ROLE_INTEL_EDITOR,
                    account_type=EMPLOYEE,
                    email="editor@example.test",
                ),
                Staff(
                    id=ids["manager_a"],
                    org_id=ORG_ID,
                    site_id=SITE_ID,
                    name="会员经理甲",
                    role=ROLE_MEMBER_MANAGER,
                    account_type=EMPLOYEE,
                    email="manager-a@example.test",
                ),
                Staff(
                    id=ids["manager_b"],
                    org_id=ORG_ID,
                    site_id=SITE_ID,
                    name="会员经理乙",
                    role=ROLE_MEMBER_MANAGER,
                    account_type=EMPLOYEE,
                    email="manager-b@example.test",
                ),
                Staff(
                    id=ids["member"],
                    org_id=ORG_ID,
                    site_id=SITE_ID,
                    name="会员企业联系人",
                    role="member",
                    account_type=MEMBER,
                    email="member@example.test",
                ),
            ]
        )
        session.commit()
    return ids


def make_item(
    engine,
    manager_ids,
    title="高相关度政策条目",
    company="示例科技有限公司",
    deadline=None,
    score=92,
    match_status="confirmed",
    approved_at=None,
    item_status="suggested",
):
    """直接写库造条目（不经 API，便于单测定位）。返回 (item_id, [match_ids])。"""

    from sqlalchemy.orm import Session

    with Session(engine) as session:
        item = IntelItem(
            org_id=ORG_ID,
            site_id=SITE_ID,
            title=title,
            company_name=company,
            deadline=deadline,
            source_url="https://intel.example.test/policy/" + uuid.uuid4().hex[:8],
            score=score,
            status=item_status,
            approved_at=approved_at,
        )
        session.add(item)
        session.flush()
        match_ids = []
        for manager_id, match_score in manager_ids:
            match = IntelMatch(
                org_id=ORG_ID,
                site_id=SITE_ID,
                intel_item_id=item.id,
                manager_id=manager_id,
                score=match_score,
                status=match_status,
            )
            session.add(match)
            session.flush()
            match_ids.append(match.id)
        session.commit()
        return item.id, match_ids
