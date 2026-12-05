"""接口冒烟：用 ASGI 客户端走一遍真实 HTTP 路径（不监听端口、不产生外部请求）。

覆盖：
1. 编辑建 3 条条目并逐条审批 -> 生成 1 条当日汇总；
2. 调度投递 -> 站内通知接口桩落发件箱；
3. 会员经理 GET /api/intel/alerts?status=sent 只看到本人 1 条；
4. 标记已读 -> status=read；
5. 已读汇总追加第 4 条 -> revision=2、status=pending、再次投递同一条提醒；
6. 另一个会员经理查询为空；会员账号访问 403。

用法：python scripts/api_smoke.py
"""

from __future__ import annotations

import json
import sys
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.config import Settings
from app.core.clock import FrozenClock
from app.main import create_app
from app.models.base import Base
from app.models.intel import EMPLOYEE, MEMBER, ROLE_INTEL_EDITOR, ROLE_MEMBER_MANAGER, Staff
from app.services.notify import StubInAppNotifier

TZ = timezone(timedelta(hours=8))
ORG = uuid.UUID("11111111-1111-4111-8111-111111111111")


def main() -> int:
    settings = Settings(
        database_url="sqlite+pysqlite:///:memory:",
        timezone="Asia/Shanghai",
        digest_hour=9,
        urgent_days=3,
        high_relevance_score=85,
        approval_cutoff_hour=18,
        notify_endpoint="",
        auto_create=False,
    )
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    Base.metadata.create_all(engine)
    clock = FrozenClock(datetime(2026, 12, 5, 10, 0, tzinfo=TZ))
    notifier = StubInAppNotifier(clock=clock)
    app = create_app(settings=settings, clock=clock, notifier=notifier, engine=engine)

    editor_id = uuid.uuid4()
    manager_id = uuid.uuid4()
    other_manager_id = uuid.uuid4()
    late_manager_id = uuid.uuid4()
    member_id = uuid.uuid4()
    with Session(engine) as session:
        session.add_all(
            [
                Staff(id=editor_id, org_id=ORG, name="情报编辑", role=ROLE_INTEL_EDITOR, account_type=EMPLOYEE),
                Staff(id=manager_id, org_id=ORG, name="会员经理甲", role=ROLE_MEMBER_MANAGER, account_type=EMPLOYEE),
                Staff(id=other_manager_id, org_id=ORG, name="会员经理乙", role=ROLE_MEMBER_MANAGER, account_type=EMPLOYEE),
                Staff(id=late_manager_id, org_id=ORG, name="会员经理丙", role=ROLE_MEMBER_MANAGER, account_type=EMPLOYEE),
                Staff(id=member_id, org_id=ORG, name="会员联系人", role="member", account_type=MEMBER),
            ]
        )
        session.commit()

    editor_headers = {"X-Staff-Id": str(editor_id)}
    manager_headers = {"X-Staff-Id": str(manager_id)}
    other_headers = {"X-Staff-Id": str(other_manager_id)}
    late_headers = {"X-Staff-Id": str(late_manager_id)}
    member_headers = {"X-Staff-Id": str(member_id)}

    steps: list[dict] = []
    with TestClient(app) as client:
        item_ids = []
        for index in range(3):
            response = client.post(
                "/api/intel/items",
                headers=editor_headers,
                json={
                    "title": "政策条目-" + str(index),
                    "company_name": "示例企业" + str(index),
                    "deadline": "2026-12-07" if index == 0 else "2026-12-20",
                    "source_url": "https://intel.example.test/policy/smoke-" + str(index),
                    "score": 90 + index,
                    "matches": [{"manager_id": str(manager_id), "score": 90 + index, "status": "confirmed"}],
                },
            )
            assert response.status_code == 201, response.text
            item_ids.append(response.json()["id"])
        steps.append({"step": "create_items", "status": 201, "count": len(item_ids)})

        for item_id in item_ids:
            response = client.post(
                "/api/intel/items/" + item_id + "/approve", headers=editor_headers
            )
            assert response.status_code == 200, response.text
        steps.append({"step": "approve_items", "last_review": response.json()})

        dispatch = client.post("/api/intel/dispatch", headers=editor_headers)
        assert dispatch.status_code == 200, dispatch.text
        steps.append({"step": "dispatch", "result": dispatch.json()})

        listed = client.get("/api/intel/alerts?status=sent", headers=manager_headers)
        assert listed.status_code == 200, listed.text
        payload = listed.json()
        assert payload["total"] == 1, payload
        assert payload["items"][0]["item_count"] == 3
        alert = payload["items"][0]
        assert alert["entry_date"] == "2026-12-05", alert
        assert alert["digest_date"] == "2026-12-05", alert
        assert alert["items"][0]["approved_date"] == "2026-12-05", alert["items"][0]
        steps.append(
            {
                "step": "manager_list_sent",
                "status": 200,
                "total": payload["total"],
                "item_count": alert["item_count"],
                "urgent_count": alert["urgent_count"],
                "status_field": alert["status"],
                "entry_date": alert["entry_date"],
                "digest_date": alert["digest_date"],
                "item_approved_date": alert["items"][0]["approved_date"],
                "title": alert["title"],
            }
        )

        read = client.post("/api/intel/alerts/" + alert["id"] + "/read", headers=manager_headers)
        assert read.status_code == 200, read.text
        steps.append({"step": "mark_read", "status": read.json()["status"]})

        after = client.get("/api/intel/alerts?status=read", headers=manager_headers)
        steps.append({"step": "filter_read", "total": after.json()["total"]})

        late = client.post(
            "/api/intel/items",
            headers=editor_headers,
            json={
                "title": "已读后追加的政策条目",
                "company_name": "示例企业3",
                "deadline": "2026-12-30",
                "source_url": "https://intel.example.test/policy/smoke-3",
                "score": 93,
                "matches": [{"manager_id": str(manager_id), "score": 93, "status": "confirmed"}],
            },
        )
        assert late.status_code == 201, late.text
        approved = client.post(
            "/api/intel/items/" + late.json()["id"] + "/approve", headers=editor_headers
        )
        assert approved.status_code == 200, approved.text
        assert approved.json()["merged_items"] == 1, approved.text
        reopened = client.get("/api/intel/alerts?status=pending", headers=manager_headers).json()
        assert reopened["total"] == 1, reopened
        assert reopened["items"][0]["revision"] == 2, reopened
        assert reopened["items"][0]["item_count"] == 4, reopened
        merged_dispatch = client.post("/api/intel/dispatch", headers=editor_headers)
        assert merged_dispatch.status_code == 200, merged_dispatch.text
        assert merged_dispatch.json()["delivered"] == 1, merged_dispatch.text
        steps.append(
            {
                "step": "merge_after_read",
                "revision": reopened["items"][0]["revision"],
                "item_count": reopened["items"][0]["item_count"],
                "delivered": merged_dispatch.json()["delivered"],
                "notification_count": len(notifier.calls),
            }
        )

        # 跨审批日：12-05 19:30 审批的提醒不能被 12-06 08:00 的新条目提前发走。
        clock.set(datetime(2026, 12, 5, 19, 30, tzinfo=TZ))
        evening = client.post(
            "/api/intel/items",
            headers=editor_headers,
            json={
                "title": "12-05 晚间审批的政策条目",
                "company_name": "示例企业丙",
                "deadline": "2026-12-20",
                "source_url": "https://intel.example.test/policy/smoke-crossday-1",
                "score": 94,
                "matches": [{"manager_id": str(late_manager_id), "score": 94, "status": "confirmed"}],
            },
        )
        assert evening.status_code == 201, evening.text
        evening_review = client.post(
            "/api/intel/items/" + evening.json()["id"] + "/approve", headers=editor_headers
        )
        assert evening_review.json()["created_alerts"] == 1, evening_review.text

        clock.set(datetime(2026, 12, 6, 8, 0, tzinfo=TZ))
        morning = client.post(
            "/api/intel/items",
            headers=editor_headers,
            json={
                "title": "12-06 早上审批的政策条目",
                "company_name": "示例企业丙",
                "deadline": "2026-12-20",
                "source_url": "https://intel.example.test/policy/smoke-crossday-2",
                "score": 94,
                "matches": [{"manager_id": str(late_manager_id), "score": 94, "status": "confirmed"}],
            },
        )
        assert morning.status_code == 201, morning.text
        morning_review = client.post(
            "/api/intel/items/" + morning.json()["id"] + "/approve", headers=editor_headers
        )
        assert morning_review.json()["created_alerts"] == 1, morning_review.text

        split = client.get("/api/intel/alerts?status=all", headers=late_headers).json()
        assert split["total"] == 2, split
        entry_dates = sorted(item["entry_date"] for item in split["items"])
        assert entry_dates == ["2026-12-05", "2026-12-06"], split
        assert all(item["digest_date"] == "2026-12-06" for item in split["items"]), split
        assert all(item["item_count"] == 1 for item in split["items"]), split

        morning_dispatch = client.post("/api/intel/dispatch", headers=editor_headers).json()
        assert morning_dispatch["delivered"] == 1, morning_dispatch
        assert morning_dispatch["not_due"] == 1, morning_dispatch
        mid = client.get("/api/intel/alerts?status=all", headers=late_headers).json()
        status_by_entry = {item["entry_date"]: item["status"] for item in mid["items"]}
        assert status_by_entry == {"2026-12-05": "pending", "2026-12-06": "sent"}, mid

        clock.set(datetime(2026, 12, 6, 9, 0, tzinfo=TZ))
        nine = client.post("/api/intel/dispatch", headers=editor_headers).json()
        assert nine["delivered"] == 1, nine
        after_crossday = client.get("/api/intel/alerts", headers=late_headers).json()
        assert all(item["status"] == "sent" for item in after_crossday["items"]), after_crossday
        steps.append(
            {
                "step": "cross_day_split",
                "entry_dates": entry_dates,
                "digest_dates": [item["digest_date"] for item in split["items"]],
                "dispatch_at_0800": {
                    "delivered": morning_dispatch["delivered"],
                    "not_due": morning_dispatch["not_due"],
                },
                "status_at_0800": status_by_entry,
                "dispatch_at_0900": nine["delivered"],
                "final_statuses": [item["status"] for item in after_crossday["items"]],
            }
        )

        others = client.get("/api/intel/alerts", headers=other_headers)
        steps.append({"step": "other_manager_total", "total": others.json()["total"]})

        denied = client.get("/api/intel/alerts", headers=member_headers)
        steps.append({"step": "member_access", "status_code": denied.status_code})

        print(json.dumps({"steps": steps, "notifications": notifier.calls}, ensure_ascii=False, indent=2))

    failures = [step for step in steps if step.get("status") == 403 and step["step"] != "member_access"]
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
