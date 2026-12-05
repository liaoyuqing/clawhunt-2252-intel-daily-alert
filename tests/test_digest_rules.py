"""汇总提醒的其它规则：紧急标记、高相关阈值、已读流转与接口鉴权。"""

from __future__ import annotations

from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.intel import IntelAlert, IntelItem, Staff
from app.services import alerting
from tests.conftest import make_item, shanghai


def _approve(session, item_id, seed, clock, settings):
    item = session.get(IntelItem, item_id)
    actor = session.get(Staff, seed["editor"])
    return alerting.approve_item(session, item, actor, clock, settings)


def test_deadline_within_three_days_is_urgent(engine, clock, settings, seed):
    manager = seed["manager_a"]
    urgent_item, _ = make_item(
        engine, [(manager, 91)], title="紧急条目", deadline=date(2026, 12, 7)
    )
    normal_item, _ = make_item(
        engine, [(manager, 91)], title="普通条目", deadline=date(2026, 12, 9)
    )
    no_deadline_item, _ = make_item(
        engine, [(manager, 91)], title="无截止条目", deadline=None
    )

    with Session(engine) as session:
        for item_id in (urgent_item, normal_item, no_deadline_item):
            _approve(session, item_id, seed, clock, settings)
        session.commit()

        alert = session.scalars(select(IntelAlert)).one()
        assert alert.urgent_count == 1
        assert alert.item_count == 3
        assert "【紧急】" in alert.body
        assert alert.body.index("紧急条目") < alert.body.index("普通条目")

        from app.models.intel import IntelAlertItem

        links = {
            str(link.intel_item_id): link.is_urgent
            for link in session.scalars(select(IntelAlertItem)).all()
        }
        assert links[str(urgent_item)] is True
        assert links[str(normal_item)] is False
        assert links[str(no_deadline_item)] is False


def test_low_score_and_dismissed_matches_are_skipped(engine, clock, settings, seed):
    manager = seed["manager_a"]
    low, _ = make_item(engine, [(manager, 84)], title="低相关条目")
    dismissed, _ = make_item(
        engine, [(manager, 99)], title="已忽略条目", match_status="dismissed"
    )

    with Session(engine) as session:
        result_low = _approve(session, low, seed, clock, settings)
        result_dismissed = _approve(session, dismissed, seed, clock, settings)
        session.commit()
        assert result_low.low_relevance_skipped == 1
        assert result_low.created_alerts == 0
        assert result_dismissed.low_relevance_skipped == 1
        assert session.scalars(select(IntelAlert)).all() == []


def test_read_flow_and_status_filter(client, seed, engine, clock, notifier, settings):
    manager = seed["manager_a"]
    item_id, _ = make_item(engine, [(manager, 93)], title="已读流转条目")

    editor_headers = {"X-Staff-Id": str(seed["editor"])}
    manager_headers = {"X-Staff-Id": str(manager)}

    with Session(engine) as session:
        _approve(session, item_id, seed, clock, settings)
        session.commit()

    dispatch = client.post("/api/intel/dispatch", headers=editor_headers)
    assert dispatch.status_code == 200
    assert dispatch.json()["delivered"] == 1

    sent_list = client.get("/api/intel/alerts", headers=manager_headers).json()
    assert sent_list["total"] == 1
    assert sent_list["items"][0]["status"] == "sent"
    alert_id = sent_list["items"][0]["id"]

    read = client.post("/api/intel/alerts/" + alert_id + "/read", headers=manager_headers)
    assert read.status_code == 200
    assert read.json()["status"] == "read"
    assert read.json()["read_at"] is not None

    assert client.get("/api/intel/alerts?status=read", headers=manager_headers).json()["total"] == 1
    assert (
        client.get("/api/intel/alerts?status=pending", headers=manager_headers).json()["total"] == 0
    )
    assert client.get("/api/intel/alerts?status=bogus", headers=manager_headers).status_code == 422


def test_cannot_read_other_managers_alert(client, seed, engine, clock, notifier, settings):
    manager_a = seed["manager_a"]
    manager_b = seed["manager_b"]
    item_id, _ = make_item(engine, [(manager_a, 93)], title="甲的提醒")

    with Session(engine) as session:
        _approve(session, item_id, seed, clock, settings)
        session.commit()
        alert_id = str(session.scalars(select(IntelAlert)).one().id)

    client.post("/api/intel/dispatch", headers={"X-Staff-Id": str(seed["editor"])})
    response = client.post(
        "/api/intel/alerts/" + alert_id + "/read",
        headers={"X-Staff-Id": str(manager_b)},
    )
    assert response.status_code == 404


def test_missing_or_invalid_identity_rejected(client):
    assert client.get("/api/intel/alerts").status_code == 401
    assert (
        client.get("/api/intel/alerts", headers={"X-Staff-Id": "not-a-uuid"}).status_code == 401
    )
    assert (
        client.get(
            "/api/intel/alerts",
            headers={"X-Staff-Id": "33333333-3333-4333-8333-333333333333"},
        ).status_code
        == 401
    )


def test_manager_cannot_approve_items(client, seed):
    response = client.post(
        "/api/intel/items/44444444-4444-4444-8444-444444444444/approve",
        headers={"X-Staff-Id": str(seed["manager_a"])},
    )
    assert response.status_code == 403
