"""AC2：同一条目对同一经理重复触发时不重复提醒。"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.intel import IntelAlert, IntelAlertItem, IntelItem, Staff
from app.services import alerting
from tests.conftest import make_item


def test_reapprove_same_item_skips_duplicate(engine, clock, settings, seed):
    manager = seed["manager_a"]
    item_id, _ = make_item(engine, [(manager, 93)], title="重复触发条目")

    with Session(engine) as session:
        item = session.get(IntelItem, item_id)
        actor = session.get(Staff, seed["editor"])
        first = alerting.approve_item(session, item, actor, clock, settings)
        session.commit()
        assert first.created_alerts == 1
        assert first.duplicate_skipped == 0

    with Session(engine) as session:
        item = session.get(IntelItem, item_id)
        actor = session.get(Staff, seed["editor"])
        second = alerting.approve_item(session, item, actor, clock, settings)
        session.commit()
        assert second.created_alerts == 0
        assert second.merged_items == 0
        assert second.duplicate_skipped == 1

        alerts = session.scalars(select(IntelAlert)).all()
        assert len(alerts) == 1
        assert alerts[0].item_count == 1
        links = session.scalars(select(IntelAlertItem)).all()
        assert len(links) == 1


def test_api_repeat_approve_does_not_duplicate(client, seed, engine):
    manager = seed["manager_a"]
    payload = {
        "title": "接口重复审批条目",
        "company_name": "示例企业",
        "deadline": "2026-12-20",
        "source_url": "https://intel.example.test/policy/api-dedup",
        "score": 88,
        "matches": [{"manager_id": str(manager), "score": 91, "status": "suggested"}],
    }
    created = client.post(
        "/api/intel/items", json=payload, headers={"X-Staff-Id": str(seed["editor"])}
    )
    assert created.status_code == 201, created.text
    item_id = created.json()["id"]

    headers = {"X-Staff-Id": str(seed["editor"])}
    first = client.post("/api/intel/items/" + item_id + "/approve", headers=headers)
    assert first.status_code == 200
    assert first.json()["created_alerts"] == 1

    second = client.post("/api/intel/items/" + item_id + "/approve", headers=headers)
    assert second.status_code == 200
    assert second.json()["created_alerts"] == 0
    assert second.json()["duplicate_skipped"] == 1

    listed = client.get(
        "/api/intel/alerts", headers={"X-Staff-Id": str(manager)}
    ).json()
    assert listed["total"] == 1
    assert listed["items"][0]["item_count"] == 1
