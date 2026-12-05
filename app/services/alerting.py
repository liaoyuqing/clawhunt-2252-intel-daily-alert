"""提醒生成、汇总与投递的核心逻辑。

规则（对应订单 2252 本单范围）：
1. 条目审批通过时，对 score >= 85 且匹配状态为 suggested/confirmed 的匹配生成提醒；
2. 同一经理同一审批日（entry_date）的多条提醒合并为一条汇总（列出条目标题、相关企业、截止日期、原文链接）；
   entry_date 是合并与去重的唯一键，digest_date 只是投递日；
3. 截止日期在 3 天内的条目标记【紧急】；
4. 同一条目对同一经理只提醒一次（intel_alert_items 上 (org_id, manager_id, intel_item_id) 唯一）；
5. 18:00 及以后审批通过产生提醒的投递时间顺延到次日 09:00；审批日不丢：
   IntelAlert.entry_date 与 IntelAlertItem.approved_date 记录条目归属审批日，
   digest_date 只表示投递日；
6. 投递只走员工站内通知，收件人必须是员工账号。
"""

from __future__ import annotations

import urllib.error
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import Settings
from app.core.clock import Clock, as_utc
from app.core.errors import AlertNotSent, NonEmployeeRecipient
from app.models.intel import (
    ALERT_STATUS_PENDING,
    ALERT_STATUS_READ,
    ALERT_STATUS_SENT,
    EMPLOYEE,
    ITEM_STATUS_APPROVED,
    MATCH_QUALIFIED_STATUSES,
    IntelAlert,
    IntelAlertItem,
    IntelItem,
    IntelMatch,
    Staff,
)
from app.services.notify import InAppNotifier


@dataclass
class GenerationResult:
    """一次审批触发的生成结果，API 直接返回给调用方。"""

    item_id: str = ""
    created_alerts: int = 0
    merged_items: int = 0
    duplicate_skipped: int = 0
    low_relevance_skipped: int = 0
    non_employee_skipped: int = 0
    alert_ids: list[str] = field(default_factory=list)
    manager_ids: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "item_id": self.item_id,
            "created_alerts": self.created_alerts,
            "merged_items": self.merged_items,
            "duplicate_skipped": self.duplicate_skipped,
            "low_relevance_skipped": self.low_relevance_skipped,
            "non_employee_skipped": self.non_employee_skipped,
            "alert_ids": self.alert_ids,
            "manager_ids": self.manager_ids,
        }


@dataclass
class DispatchResult:
    scanned: int = 0
    delivered: int = 0
    refused: int = 0
    not_due: int = 0
    failed: int = 0
    alert_ids: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "scanned": self.scanned,
            "delivered": self.delivered,
            "refused": self.refused,
            "not_due": self.not_due,
            "failed": self.failed,
            "alert_ids": self.alert_ids,
        }


def plan_schedule(approved_at: datetime, settings: Settings) -> datetime:
    """计算投递时间（UTC）。

    本地时间 18:00 之前通过：立即进入待发队列（当日提醒）；
    18:00 及之后通过：顺延到次日 INTEL_DIGEST_HOUR（默认 09:00）整点。
    """

    local = as_utc(approved_at).astimezone(settings.tz)
    if local.hour >= settings.approval_cutoff_hour:
        target_day = local.date() + timedelta(days=1)
        slot = datetime.combine(target_day, time(hour=settings.digest_hour), tzinfo=settings.tz)
        return slot.astimezone(timezone.utc)
    return as_utc(approved_at)


def digest_date_of(scheduled_at: datetime, settings: Settings) -> date:
    return as_utc(scheduled_at).astimezone(settings.tz).date()


def local_date_of(moment: datetime, settings: Settings) -> date:
    """取某个时刻在业务时区（默认 Asia/Shanghai）下的本地日期。"""

    return as_utc(moment).astimezone(settings.tz).date()


def is_urgent(item: IntelItem, digest_date: date, settings: Settings) -> bool:
    """截止日期在 3 天内（含今天与已过期）标记紧急。"""

    if item.deadline is None:
        return False
    return (item.deadline - digest_date).days <= settings.urgent_days


def render_digest(alert: IntelAlert, rows: list[tuple[IntelAlertItem, IntelItem]]) -> tuple[str, str]:
    """把合并后的条目渲染成一条汇总提醒（标题 + 正文）。"""

    urgent_count = sum(1 for link, _ in rows if link.is_urgent)
    title = "情报简报 " + alert.digest_date.isoformat() + "｜" + str(len(rows)) + " 条政策提醒"
    entry_date = alert.entry_date.isoformat() if alert.entry_date else alert.digest_date.isoformat()
    lines = [
        "【情报简报】"
        + alert.digest_date.isoformat()
        + " 高相关度政策提醒（审批日 "
        + entry_date
        + "，共 "
        + str(len(rows))
        + " 条，其中紧急 "
        + str(urgent_count)
        + " 条）"
    ]
    for index, (link, item) in enumerate(rows, start=1):
        mark = "【紧急】" if link.is_urgent else ""
        deadline = item.deadline.isoformat() if item.deadline else "未标注"
        lines.append(
            str(index)
            + ". "
            + mark
            + "《"
            + item.title
            + "》｜相关企业："
            + item.company_name
            + "｜截止日期："
            + deadline
            + "｜原文："
            + item.source_url
        )
    lines.append("说明：本提醒仅投递到负责会员经理的员工账号站内通知，不直接发送给会员。")
    return title, "\n".join(lines)


def _alert_rows(session: Session, alert: IntelAlert) -> list[tuple[IntelAlertItem, IntelItem]]:
    rows = session.execute(
        select(IntelAlertItem, IntelItem)
        .join(IntelItem, IntelItem.id == IntelAlertItem.intel_item_id)
        .where(IntelAlertItem.alert_id == alert.id)
    ).all()
    ordered = [(link, item) for link, item in rows]
    ordered.sort(
        key=lambda pair: (
            0 if pair[0].is_urgent else 1,
            pair[1].deadline or date.max,
            pair[1].title,
        )
    )
    return ordered


def refresh_digest(session: Session, alert: IntelAlert) -> IntelAlert:
    """按当前绑定条目重算汇总内容（条目数、紧急数、标题、正文）。"""

    rows = _alert_rows(session, alert)
    alert.item_count = len(rows)
    alert.urgent_count = sum(1 for link, _ in rows if link.is_urgent)
    if rows:
        alert.title, alert.body = render_digest(alert, rows)
    else:
        alert.title = ""
        alert.body = ""
    return alert


def _dialect_name(session: Session) -> str:
    """取当前会话的数据库方言名；取不到时按「不支持行锁」处理。"""

    try:
        bind = session.get_bind()
    except Exception:  # noqa: BLE001 - 测试里可能传入轻量假会话
        return ""
    return getattr(getattr(bind, "dialect", None), "name", "") or ""


def build_alert_select(
    org_id: uuid.UUID, manager_id: uuid.UUID, entry_date: date
):
    """按 (org, 经理, 审批日) 查汇总提醒的 SELECT，供加锁与单元测试复用。"""

    return select(IntelAlert).where(
        IntelAlert.org_id == org_id,
        IntelAlert.manager_id == manager_id,
        IntelAlert.entry_date == entry_date,
        IntelAlert.deleted_at.is_(None),
    )


def with_row_lock(stmt, session: Session, skip_locked: bool = False):
    """仅 PostgreSQL 加行锁；SQLite 不支持 FOR UPDATE，退化为普通查询。

    并发保护第 2 层：审批路径对 (org, 经理, 审批日) 这一行加 FOR UPDATE，
    投递路径加 FOR UPDATE SKIP LOCKED，避免两个事务同时改同一条汇总。
    SQLite 下由唯一约束 + 应用层去重兜底（单元测试与本地演示使用）。
    """

    if _dialect_name(session) == "postgresql":
        return stmt.with_for_update(skip_locked=skip_locked)
    return stmt


def _insert_alert(
    session: Session,
    org_id: uuid.UUID,
    site_id: uuid.UUID | None,
    manager: Staff,
    scheduled_at: datetime,
    digest_date: date,
    entry_date: date,
) -> IntelAlert | None:
    """尝试插入新汇总；撞唯一键（并发下对手先建并提交）返回 None 由调用方合并。

    插入放在 SAVEPOINT 里：冲突只回滚这一次插入，不影响同一事务里已经处理好的
    其它经理的提醒（整体 session.rollback() 会丢掉前面的工作）。
    """

    alert = IntelAlert(
        org_id=org_id,
        site_id=site_id,
        manager_id=manager.id,
        entry_date=entry_date,
        digest_date=digest_date,
        scheduled_at=as_utc(scheduled_at),
        status=ALERT_STATUS_PENDING,
        revision=1,
    )
    try:
        with session.begin_nested():
            session.add(alert)
            session.flush()
    except IntegrityError:
        return None
    return alert


def _merge_into(
    alert: IntelAlert, scheduled_at: datetime, digest_date: date
) -> tuple[IntelAlert, bool]:
    if as_utc(scheduled_at) > as_utc(alert.scheduled_at):
        alert.scheduled_at = as_utc(scheduled_at)
        alert.digest_date = digest_date
    return alert, False


def get_or_create_alert(
    session: Session,
    org_id: uuid.UUID,
    site_id: uuid.UUID | None,
    manager: Staff,
    scheduled_at: datetime,
    digest_date: date,
    entry_date: date,
) -> tuple[IntelAlert, bool]:
    """按 (org, 经理, 审批日 entry_date) 取汇总提醒；不存在则创建。

    entry_date 是合并与去重的唯一键：同一经理同一天审批的条目落到同一条汇总；
    18:00 之后审批、投递日顺延到次日的条目仍归属审批日，不会和次日早上新审批的条目
    合并（否则会把前一天的提醒提前到早上发出）。digest_date 只表示投递日。
    同一审批日内若两批的计划投递时刻不同，取较晚的一个，避免后一批按 18:00 规则
    顺延时被先前的「立即投递」覆盖。

    并发保护共四层：
    1. 数据库唯一键 (org_id, manager_id, entry_date)；
    2. PostgreSQL 下 SELECT ... FOR UPDATE 锁住该行；
    3. 并发插入撞唯一键时捕获 IntegrityError，回滚 SAVEPOINT 后重新加锁读取并合并；
    4. 投递侧 FOR UPDATE SKIP LOCKED + 状态机，避免两个 worker 重复发送同一条。
    """

    stmt = with_row_lock(build_alert_select(org_id, manager.id, entry_date), session)
    alert = session.scalars(stmt).first()
    if alert is not None:
        return _merge_into(alert, scheduled_at, digest_date)

    created = _insert_alert(
        session, org_id, site_id, manager, scheduled_at, digest_date, entry_date
    )
    if created is not None:
        return created, True

    # 并发对手已提交同一 (org, 经理, 审批日)：重新加锁读取，退化为合并而不是 500。
    stmt = with_row_lock(build_alert_select(org_id, manager.id, entry_date), session)
    alert = session.scalars(stmt).first()
    if alert is None:
        raise RuntimeError("汇总提醒并发创建失败：唯一键冲突后未读取到既有记录")
    return _merge_into(alert, scheduled_at, digest_date)


def _reopen_if_delivered(alert: IntelAlert, clock: Clock) -> bool:
    """已发出的汇总又追加了新条目时，重置为待发并立即补发（同一 alert_id 二次投递）。

    * 正文与计数由调用方随后的 refresh_digest 重渲染；
    * revision + 1 记录「同一审批日内再次投递」；
    * scheduled_at 置为当前时刻，调度器下一轮立即补发，不会被原来的投递时间挡住。
    """

    if alert.sent_at is not None or alert.status in (ALERT_STATUS_SENT, ALERT_STATUS_READ):
        alert.status = ALERT_STATUS_PENDING
        alert.sent_at = None
        alert.read_at = None
        alert.revision = alert.revision + 1
        alert.scheduled_at = as_utc(clock.now())
        return True
    return False


def approve_item(
    session: Session,
    item: IntelItem,
    actor: Staff,
    clock: Clock,
    settings: Settings,
) -> GenerationResult:
    """审批通过条目并生成提醒；重复调用是幂等的（第二次只会计入去重跳过）。"""

    if item.status != ITEM_STATUS_APPROVED:
        item.status = ITEM_STATUS_APPROVED
        item.approved_at = as_utc(clock.now())
        item.approved_by = actor.id
    return generate_alerts_for_item(session, item, settings, clock)


def generate_alerts_for_item(
    session: Session, item: IntelItem, settings: Settings, clock: Clock
) -> GenerationResult:
    result = GenerationResult(item_id=str(item.id))
    if item.approved_at is None:
        return result

    scheduled_at = plan_schedule(item.approved_at, settings)
    digest_date = digest_date_of(scheduled_at, settings)
    approved_date = local_date_of(item.approved_at, settings)

    matches = session.scalars(
        select(IntelMatch).where(
            IntelMatch.org_id == item.org_id,
            IntelMatch.intel_item_id == item.id,
            IntelMatch.deleted_at.is_(None),
        )
    ).all()

    for match in matches:
        if (
            match.status not in MATCH_QUALIFIED_STATUSES
            or match.score < settings.high_relevance_score
        ):
            result.low_relevance_skipped += 1
            continue

        manager = session.get(Staff, match.manager_id)
        if (
            manager is None
            or manager.deleted_at is not None
            or manager.org_id != item.org_id
            or manager.account_type != EMPLOYEE
        ):
            result.non_employee_skipped += 1
            continue

        duplicate = session.scalars(
            select(IntelAlertItem).where(
                IntelAlertItem.org_id == item.org_id,
                IntelAlertItem.manager_id == manager.id,
                IntelAlertItem.intel_item_id == item.id,
            )
        ).first()
        if duplicate is not None:
            result.duplicate_skipped += 1
            continue

        alert, created = get_or_create_alert(
            session,
            item.org_id,
            item.site_id,
            manager,
            scheduled_at,
            digest_date,
            approved_date,
        )
        link = IntelAlertItem(
            org_id=item.org_id,
            site_id=item.site_id,
            alert_id=alert.id,
            intel_item_id=item.id,
            manager_id=manager.id,
            approved_date=approved_date,
            is_urgent=is_urgent(item, digest_date, settings),
            matched_score=match.score,
        )
        try:
            # 同样用 SAVEPOINT：并发下同一条目被两次审批时，唯一键冲突只跳过本条，
            # 不会把整个事务（其它经理的提醒）一起回滚掉。
            with session.begin_nested():
                session.add(link)
                session.flush()
        except IntegrityError:
            result.duplicate_skipped += 1
            continue

        if created:
            result.created_alerts += 1
        else:
            result.merged_items += 1
            _reopen_if_delivered(alert, clock)

        refresh_digest(session, alert)
        if str(alert.id) not in result.alert_ids:
            result.alert_ids.append(str(alert.id))
        if str(manager.id) not in result.manager_ids:
            result.manager_ids.append(str(manager.id))

    session.flush()
    return result


def dispatch_due_alerts(
    session: Session, clock: Clock, settings: Settings, notifier: InAppNotifier
) -> DispatchResult:
    """投递到期的待发提醒。幂等：已发出（sent/read）的不再重复投递。"""

    now = as_utc(clock.now())
    result = DispatchResult()
    stmt = select(IntelAlert).where(
        IntelAlert.status == ALERT_STATUS_PENDING,
        IntelAlert.deleted_at.is_(None),
    )
    # 并发保护：两个 worker 同时 tick 时，PostgreSQL 用 FOR UPDATE SKIP LOCKED
    # 各取各的行，同一条提醒不会被两个进程重复投递；SQLite 退化为普通查询。
    stmt = with_row_lock(stmt, session, skip_locked=True)
    pending = session.scalars(stmt).all()

    for alert in pending:
        result.scanned += 1
        if as_utc(alert.scheduled_at) > now:
            result.not_due += 1
            continue
        manager = session.get(Staff, alert.manager_id)
        try:
            notifier.send(session, manager, alert)
        except NonEmployeeRecipient:
            result.refused += 1
            continue
        except (urllib.error.URLError, OSError, ValueError):
            # 发件箱已置 failed 并写入 last_error；提醒保持 pending，下一轮 tick 或
            # scripts/retry_outbox.py 会重试，不会静默丢提醒。
            result.failed += 1
            continue
        alert.sent_at = now
        alert.status = ALERT_STATUS_SENT
        result.delivered += 1
        result.alert_ids.append(str(alert.id))

    session.flush()
    return result


def mark_alert_read(session: Session, alert: IntelAlert, clock: Clock) -> IntelAlert:
    if alert.status == ALERT_STATUS_PENDING and alert.sent_at is None:
        raise AlertNotSent("提醒尚未发出，不能标记已读")
    alert.status = ALERT_STATUS_READ
    alert.read_at = as_utc(clock.now())
    session.flush()
    return alert
