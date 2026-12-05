"""逐条执行订单 2252 的验收判据，输出机器可读结果。

用法：
    python scripts/acceptance_check.py                 # 只打印
    python scripts/acceptance_check.py --log docs/checks/ac-checks.log

每条判据一行，字段为：AC、判据、期望值、实测值、结果、对应自动化测试。
全部 PASS 时退出码 0，否则 1。
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import argparse
import sys
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.config import Settings
from app.core.clock import FrozenClock
from app.models.base import Base
from app.models.intel import (
    ALERT_STATUS_SENT,
    EMPLOYEE,
    MEMBER,
    ROLE_INTEL_EDITOR,
    ROLE_MEMBER_MANAGER,
    IntelAlert,
    IntelAlertItem,
    IntelItem,
    IntelMatch,
    NotificationOutbox,
    Staff,
)
from app.services import alerting
from app.services.notify import StubInAppNotifier

TZ = timezone(timedelta(hours=8))
ORG = uuid.UUID("11111111-1111-4111-8111-111111111111")


def at(hour: int, minute: int = 0, day: int = 5) -> datetime:
    return datetime(2026, 12, day, hour, minute, tzinfo=TZ)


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


class Env:
    """一次判据执行所需的隔离环境（内存库 + 冻结时钟 + 接口桩）。"""

    def __init__(self, moment: datetime) -> None:
        self.engine = create_engine(
            "sqlite+pysqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
            future=True,
        )
        Base.metadata.create_all(self.engine)
        self.clock = FrozenClock(moment)
        self.notifier = StubInAppNotifier(clock=self.clock)
        self.settings = settings()
        self.editor = uuid.uuid4()
        self.manager = uuid.uuid4()
        self.member = uuid.uuid4()
        with Session(self.engine) as session:
            session.add_all(
                [
                    Staff(
                        id=self.editor,
                        org_id=ORG,
                        name="情报编辑",
                        role=ROLE_INTEL_EDITOR,
                        account_type=EMPLOYEE,
                        email="editor@example.test",
                    ),
                    Staff(
                        id=self.manager,
                        org_id=ORG,
                        name="会员经理",
                        role=ROLE_MEMBER_MANAGER,
                        account_type=EMPLOYEE,
                        email="manager@example.test",
                    ),
                    Staff(
                        id=self.member,
                        org_id=ORG,
                        name="会员联系人",
                        role="member",
                        account_type=MEMBER,
                        email="member@example.test",
                    ),
                ]
            )
            session.commit()

    def add_item(self, title: str, targets, deadline=None, match_status="confirmed") -> uuid.UUID:
        with Session(self.engine) as session:
            item = IntelItem(
                org_id=ORG,
                title=title,
                company_name="示例企业",
                deadline=deadline,
                source_url="https://intel.example.test/policy/" + uuid.uuid4().hex[:8],
                score=92,
                status="suggested",
            )
            session.add(item)
            session.flush()
            for manager_id, score in targets:
                session.add(
                    IntelMatch(
                        org_id=ORG,
                        intel_item_id=item.id,
                        manager_id=manager_id,
                        score=score,
                        status=match_status,
                    )
                )
            session.commit()
            return item.id

    def approve(self, item_id: uuid.UUID):
        with Session(self.engine) as session:
            item = session.get(IntelItem, item_id)
            actor = session.get(Staff, self.editor)
            result = alerting.approve_item(session, item, actor, self.clock, self.settings)
            session.commit()
            return result

    def dispatch(self):
        with Session(self.engine) as session:
            result = alerting.dispatch_due_alerts(
                session, self.clock, self.settings, self.notifier
            )
            session.commit()
            return result

    def alerts(self) -> list[IntelAlert]:
        with Session(self.engine) as session:
            return list(session.scalars(select(IntelAlert)).all())


def check_ac1() -> tuple[str, str, str, str]:
    env = Env(at(10, 0))
    for index in range(3):
        item_id = env.add_item(
            "政策条目-" + str(index), [(env.manager, 90 + index)], deadline=date(2026, 12, 20)
        )
        env.approve(item_id)
    alerts = env.alerts()
    env.dispatch()
    actual = (
        "提醒条数=" + str(len(alerts))
        + "; 汇总条目数=" + str(alerts[0].item_count if alerts else 0)
        + "; 站内通知次数=" + str(len(env.notifier.calls))
    )
    expected = "提醒条数=1; 汇总条目数=3; 站内通知次数=1"
    return ("AC1", "同一经理当天 3 条高相关条目只生成 1 条汇总提醒", expected, actual)


def check_ac1b() -> tuple[str, str, str, str]:
    """同一天汇总已发出后追加新条目：重渲染、升版、立即补发同一条提醒。"""

    env = Env(at(10, 0))
    first_id = env.add_item("上午条目", [(env.manager, 92)], deadline=date(2026, 12, 20))
    env.approve(first_id)
    env.dispatch()

    env.clock.set(at(11, 0))
    second_id = env.add_item("追加条目", [(env.manager, 88)], deadline=date(2026, 12, 20))
    env.approve(second_id)
    merged = env.alerts()[0]
    merged_status = merged.status
    merged_revision = merged.revision
    merged_count = merged.item_count

    second_dispatch = env.dispatch()
    with Session(env.engine) as session:
        outbox = list(session.scalars(select(NotificationOutbox)).all())
    same_alert = len({str(record.alert_id) for record in outbox}) == 1
    actual = (
        "提醒条数=" + str(len(env.alerts()))
        + "; 追加后状态=" + merged_status
        + "; 版本=" + str(merged_revision)
        + "; 汇总条目数=" + str(merged_count)
        + "; 二次投递=" + str(second_dispatch.delivered)
        + "; 投递记录数=" + str(len(outbox))
        + "; 同一提醒=" + str(same_alert).lower()
    )
    expected = (
        "提醒条数=1; 追加后状态=pending; 版本=2; 汇总条目数=2; "
        "二次投递=1; 投递记录数=2; 同一提醒=true"
    )
    return ("AC1b", "当天汇总已发出后追加条目仍需再次投递同一提醒", expected, actual)


def check_ac2() -> tuple[str, str, str, str]:
    env = Env(at(10, 0))
    item_id = env.add_item("重复触发条目", [(env.manager, 93)], deadline=date(2026, 12, 20))
    first = env.approve(item_id)
    second = env.approve(item_id)
    alerts = env.alerts()
    with Session(env.engine) as session:
        links = list(session.scalars(select(IntelAlertItem)).all())
    actual = (
        "首次新建=" + str(first.created_alerts)
        + "; 二次新建=" + str(second.created_alerts)
        + "; 二次去重跳过=" + str(second.duplicate_skipped)
        + "; 提醒条数=" + str(len(alerts))
        + "; 绑定明细数=" + str(len(links))
    )
    expected = "首次新建=1; 二次新建=0; 二次去重跳过=1; 提醒条数=1; 绑定明细数=1"
    return ("AC2", "同一条目对同一经理重复触发时不重复提醒", expected, actual)


def check_ac3() -> tuple[str, str, str, str]:
    env = Env(at(19, 30))
    item_id = env.add_item("19:30 审批条目", [(env.manager, 95)], deadline=date(2026, 12, 20))
    env.approve(item_id)
    alerts = env.alerts()
    scheduled_local = alerts[0].scheduled_at.replace(tzinfo=timezone.utc).astimezone(TZ)

    env.clock.set(at(20, 0))
    same_night = env.dispatch().delivered
    env.clock.set(at(8, 59, day=6))
    before_nine = env.dispatch().delivered
    env.clock.set(at(9, 0, day=6))
    at_nine = env.dispatch().delivered
    final = env.alerts()[0]
    with Session(env.engine) as session:
        link = session.scalars(select(IntelAlertItem)).first()

    actual = (
        "审批日=" + final.entry_date.isoformat()
        + "; 投递日=" + final.digest_date.isoformat()
        + "; 明细审批日=" + link.approved_date.isoformat()
        + "; 计划投递=" + scheduled_local.strftime("%Y-%m-%d %H:%M")
        + "; 当天20:00投递=" + str(same_night)
        + "; 次日08:59投递=" + str(before_nine)
        + "; 次日09:00投递=" + str(at_nine)
        + "; 终态=" + final.status
    )
    expected = (
        "审批日=2026-12-05; 投递日=2026-12-06; 明细审批日=2026-12-05; "
        "计划投递=2026-12-06 09:00; 当天20:00投递=0; 次日08:59投递=0; "
        "次日09:00投递=1; 终态=sent"
    )
    return (
        "AC3",
        "18:00 后审批产生的提醒在次日 09:00 发出，审批日不丢（时间模拟）",
        expected,
        actual,
    )


def check_ac3b() -> tuple[str, str, str, str]:
    """跨审批日拆分：12-05 19:30 的提醒不能被 12-06 08:00 的新条目提前发走。"""

    env = Env(at(19, 30))
    late_id = env.add_item("12-05 19:30 审批条目", [(env.manager, 95)], deadline=date(2026, 12, 20))
    env.approve(late_id)

    env.clock.set(at(8, 0, day=6))
    morning_id = env.add_item("12-06 08:00 审批条目", [(env.manager, 96)], deadline=date(2026, 12, 20))
    review = env.approve(morning_id)

    alerts = sorted(env.alerts(), key=lambda alert: alert.entry_date)
    first_plan = alerts[0].scheduled_at.replace(tzinfo=timezone.utc).astimezone(TZ).strftime("%Y-%m-%d %H:%M")

    at_eight = env.dispatch()
    first_status_at_eight = sorted(env.alerts(), key=lambda alert: alert.entry_date)[0].status

    env.clock.set(at(9, 0, day=6))
    on_time = env.dispatch()
    final_first = sorted(env.alerts(), key=lambda alert: alert.entry_date)[0]

    actual = (
        "提醒条数=" + str(len(alerts))
        + "; 审批日=" + ",".join(alert.entry_date.isoformat() for alert in alerts)
        + "; 新建提醒=" + str(review.created_alerts)
        + "; 首条计划=" + first_plan
        + "; 次日08:00投递=" + str(at_eight.delivered)
        + "; 次日08:00首条状态=" + first_status_at_eight
        + "; 次日09:00投递=" + str(on_time.delivered)
        + "; 首条终态=" + final_first.status
    )
    expected = (
        "提醒条数=2; 审批日=2026-12-05,2026-12-06; 新建提醒=1; 首条计划=2026-12-06 09:00; "
        "次日08:00投递=1; 次日08:00首条状态=pending; 次日09:00投递=1; 首条终态=sent"
    )
    return (
        "AC3b",
        "跨审批日的提醒不合并：19:30 的提醒不会被次日早上审批的条目提前发走",
        expected,
        actual,
    )


def check_ac4() -> tuple[str, str, str, str]:
    env = Env(at(10, 0))
    item_id = env.add_item(
        "同时匹配员工与会员的条目", [(env.manager, 96), (env.member, 99)], deadline=date(2026, 12, 20)
    )
    result = env.approve(item_id)
    env.dispatch()
    with Session(env.engine) as session:
        outbox = list(session.scalars(select(NotificationOutbox)).all())
        alerts = list(session.scalars(select(IntelAlert)).all())
    recipients = {str(record.recipient_id) for record in outbox}
    types = sorted({record.recipient_account_type for record in outbox})
    actual = (
        "收件人数=" + str(len(recipients))
        + "; 收件账号类型=" + ",".join(types)
        + "; 含会员账号=" + str(str(env.member) in recipients).lower()
        + "; 提醒归属人=经理"
        + str(all(alert.manager_id == env.manager for alert in alerts)).lower()
        + "; 会员匹配跳过数=" + str(result.non_employee_skipped)
    )
    expected = (
        "收件人数=1; 收件账号类型=employee; 含会员账号=false; "
        "提醒归属人=经理true; 会员匹配跳过数=1"
    )
    return ("AC4", "提醒接收人只有员工账号，不含会员账号", expected, actual)


CHECKS = (check_ac1, check_ac1b, check_ac2, check_ac3, check_ac3b, check_ac4)
EVIDENCE = {
    "AC1": "tests/test_ac1_digest_merge.py",
    "AC1b": "tests/test_ac1b_merge_after_sent.py",
    "AC2": "tests/test_ac2_dedup.py",
    "AC3": "tests/test_ac3_schedule.py",
    "AC3b": "tests/test_ac3b_cross_day_split.py",
    "AC4": "tests/test_ac4_recipients.py",
}


def main() -> int:
    parser = argparse.ArgumentParser(description="订单 2252 验收判据自检")
    parser.add_argument("--log", default="", help="把输出同时写入指定文件")
    args = parser.parse_args()

    lines: list[str] = []
    lines.append("订单 2252 验收判据自检（脚本 scripts/acceptance_check.py）")
    lines.append("运行时间：" + datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S %z"))
    lines.append(
        "字段：AC / 判据 / 期望值 / 实测值 / 结果 / 对应自动化测试"
    )
    lines.append("")

    failures = 0
    for check in CHECKS:
        ac, title, expected, actual = check()
        status = "PASS" if expected == actual else "FAIL"
        if status == "FAIL":
            failures += 1
        lines.append(
            " | ".join([ac, title, expected, actual, status, EVIDENCE[ac]])
        )

    lines.append("")
    lines.append(
        "汇总：共 " + str(len(CHECKS)) + " 条判据，PASS "
        + str(len(CHECKS) - failures) + " 条，FAIL " + str(failures) + " 条"
    )
    text = "\n".join(lines)
    print(text)
    if args.log:
        target = Path(args.log)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text + "\n", encoding="utf-8")
        print("已写入 " + str(target))
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
