"""生成演示数据（仅虚构信息），便于本地手工联调。

用法：
    INTEL_AUTO_CREATE=1 python scripts/seed_demo.py
输出：各账号 UUID 与 3 条待审批条目 UUID，可按 README 调接口复现。
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import json
import uuid
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import load_settings
from app.db import build_engine, build_session_factory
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

ORG_ID = uuid.UUID("11111111-1111-4111-8111-111111111111")
SITE_ID = uuid.UUID("22222222-2222-4222-8222-222222222222")


def main() -> None:
    settings = load_settings()
    engine = build_engine(settings)
    Base.metadata.create_all(engine)
    factory = build_session_factory(engine)

    with factory() as session:
        existing = session.scalars(select(Staff).where(Staff.org_id == ORG_ID)).all()
        if existing:
            print("演示数据已存在，跳过。")
            return

        editor = Staff(
            org_id=ORG_ID,
            site_id=SITE_ID,
            name="情报编辑",
            role=ROLE_INTEL_EDITOR,
            account_type=EMPLOYEE,
            email="editor@example.test",
        )
        admin = Staff(
            org_id=ORG_ID,
            site_id=SITE_ID,
            name="平台管理员",
            role=ROLE_ADMIN,
            account_type=EMPLOYEE,
            email="admin@example.test",
        )
        manager_a = Staff(
            org_id=ORG_ID,
            site_id=SITE_ID,
            name="会员经理甲",
            role=ROLE_MEMBER_MANAGER,
            account_type=EMPLOYEE,
            email="manager-a@example.test",
        )
        manager_b = Staff(
            org_id=ORG_ID,
            site_id=SITE_ID,
            name="会员经理乙",
            role=ROLE_MEMBER_MANAGER,
            account_type=EMPLOYEE,
            email="manager-b@example.test",
        )
        member = Staff(
            org_id=ORG_ID,
            site_id=SITE_ID,
            name="会员企业联系人",
            role="member",
            account_type=MEMBER,
            email="member@example.test",
        )
        session.add_all([editor, admin, manager_a, manager_b, member])
        session.flush()

        items = []
        for index in range(3):
            item = IntelItem(
                org_id=ORG_ID,
                site_id=SITE_ID,
                created_by=editor.id,
                title="演示政策条目-" + str(index),
                company_name="演示企业" + str(index) + "有限公司",
                deadline=date(2026, 12, 7 + index * 5),
                source_url="https://intel.example.test/policy/demo-" + str(index),
                score=90 + index,
                status="confirmed",
            )
            session.add(item)
            session.flush()
            session.add_all(
                [
                    IntelMatch(
                        org_id=ORG_ID,
                        site_id=SITE_ID,
                        created_by=editor.id,
                        intel_item_id=item.id,
                        manager_id=manager_a.id,
                        score=90 + index,
                        status="confirmed",
                    ),
                    IntelMatch(
                        org_id=ORG_ID,
                        site_id=SITE_ID,
                        created_by=editor.id,
                        intel_item_id=item.id,
                        manager_id=member.id,
                        score=88,
                        status="suggested",
                    ),
                ]
            )
            items.append(item)
        session.commit()

        print(
            json.dumps(
                {
                    "org_id": str(ORG_ID),
                    "editor_id": str(editor.id),
                    "manager_a_id": str(manager_a.id),
                    "manager_b_id": str(manager_b.id),
                    "member_id": str(member.id),
                    "item_ids": [str(item.id) for item in items],
                },
                ensure_ascii=False,
                indent=2,
            )
        )


if __name__ == "__main__":
    main()