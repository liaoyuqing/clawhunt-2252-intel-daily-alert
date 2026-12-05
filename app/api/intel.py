"""情报简报提醒接口。

* 会员经理侧：GET /api/intel/alerts 只看本人记录；POST /api/intel/alerts/{id}/read 标记已读。
* 情报编辑侧：建条目、审批通过（触发提醒生成）、投递到期提醒。
"""

from __future__ import annotations

import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api import schemas
from app.api.deps import (
    current_employee,
    get_clock,
    get_db,
    get_notifier,
    get_settings,
    require_role,
)
from app.core.clock import Clock, as_utc
from app.core.errors import AlertNotSent
from app.models.intel import (
    ROLE_ADMIN,
    ROLE_INTEL_EDITOR,
    IntelAlert,
    IntelAlertItem,
    IntelItem,
    IntelMatch,
    Staff,
)
from app.services import alerting

router = APIRouter(prefix="/api/intel", tags=["intel"])

FILTERABLE_STATUSES = ("pending", "sent", "read")
ALLOWED_FILTERS = FILTERABLE_STATUSES + ("all",)


def _alert_out(session: Session, alert: IntelAlert) -> schemas.AlertOut:
    rows = session.execute(
        select(IntelAlertItem, IntelItem)
        .join(IntelItem, IntelItem.id == IntelAlertItem.intel_item_id)
        .where(IntelAlertItem.alert_id == alert.id)
    ).all()
    ordered = sorted(
        [(link, item) for link, item in rows],
        key=lambda pair: (
            0 if pair[0].is_urgent else 1,
            pair[1].deadline.isoformat() if pair[1].deadline else "9999-12-31",
            pair[1].title,
        ),
    )
    return schemas.AlertOut(
        id=alert.id,
        entry_date=alert.entry_date,
        digest_date=alert.digest_date,
        scheduled_at=as_utc(alert.scheduled_at),
        sent_at=as_utc(alert.sent_at) if alert.sent_at else None,
        read_at=as_utc(alert.read_at) if alert.read_at else None,
        status=alert.status,
        revision=alert.revision,
        item_count=alert.item_count,
        urgent_count=alert.urgent_count,
        title=alert.title,
        body=alert.body,
        items=[
            schemas.AlertItemOut(
                intel_item_id=item.id,
                approved_date=link.approved_date,
                title=item.title,
                company_name=item.company_name,
                deadline=item.deadline,
                source_url=item.source_url,
                is_urgent=link.is_urgent,
                matched_score=link.matched_score,
            )
            for link, item in ordered
        ],
    )


@router.get("/alerts", response_model=schemas.AlertListOut)
def list_my_alerts(
    status: str | None = Query(default=None, description="pending / sent / read / all"),
    db: Session = Depends(get_db),
    staff: Staff = Depends(current_employee),
    clock: Clock = Depends(get_clock),
) -> schemas.AlertListOut:
    """会员经理查看自己的提醒；查询条件强制带上本人 manager_id。"""

    if status is not None and status not in ALLOWED_FILTERS:
        raise HTTPException(
            status_code=422, detail="status 只能是 pending / sent / read / all"
        )
    stmt = select(IntelAlert).where(
        IntelAlert.org_id == staff.org_id,
        IntelAlert.manager_id == staff.id,
        IntelAlert.deleted_at.is_(None),
    )
    if status in FILTERABLE_STATUSES:
        stmt = stmt.where(IntelAlert.status == status)
    alerts = db.scalars(
        stmt.order_by(IntelAlert.digest_date.desc(), IntelAlert.scheduled_at.desc())
    ).all()
    items = [_alert_out(db, alert) for alert in alerts]
    return schemas.AlertListOut(
        total=len(items), server_time=as_utc(clock.now()), items=items
    )


@router.post("/alerts/{alert_id}/read", response_model=schemas.AlertOut)
def mark_alert_read(
    alert_id: uuid.UUID,
    db: Session = Depends(get_db),
    staff: Staff = Depends(current_employee),
    clock: Clock = Depends(get_clock),
) -> schemas.AlertOut:
    """工作台查看后置为已读；他人提醒一律 404（不泄露存在性）。"""

    alert = db.get(IntelAlert, alert_id)
    if (
        alert is None
        or alert.deleted_at is not None
        or alert.org_id != staff.org_id
        or alert.manager_id != staff.id
    ):
        raise HTTPException(status_code=404, detail="提醒不存在或不属于当前账号")
    try:
        alerting.mark_alert_read(db, alert, clock)
    except AlertNotSent as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    db.commit()
    return _alert_out(db, alert)


@router.post("/items", response_model=schemas.ItemOut, status_code=201)
def create_item(
    payload: schemas.ItemCreate,
    db: Session = Depends(get_db),
    staff: Staff = Depends(require_role(ROLE_INTEL_EDITOR, ROLE_ADMIN)),
) -> schemas.ItemOut:
    item = IntelItem(
        org_id=staff.org_id,
        created_by=staff.id,
        title=payload.title,
        company_name=payload.company_name,
        deadline=payload.deadline,
        source_url=payload.source_url,
        score=payload.score,
        status=payload.status,
    )
    db.add(item)
    db.flush()
    for match in payload.matches:
        manager = db.get(Staff, match.manager_id)
        if manager is None or manager.org_id != staff.org_id:
            raise HTTPException(
                status_code=422, detail="匹配的会员经理不存在：" + str(match.manager_id)
            )
        db.add(
            IntelMatch(
                org_id=staff.org_id,
                site_id=item.site_id,
                created_by=staff.id,
                intel_item_id=item.id,
                manager_id=match.manager_id,
                score=match.score,
                status=match.status,
            )
        )
    db.commit()
    return schemas.ItemOut(
        id=item.id,
        title=item.title,
        company_name=item.company_name,
        deadline=item.deadline,
        source_url=item.source_url,
        score=item.score,
        status=item.status,
        approved_at=item.approved_at,
    )


@router.post("/items/{item_id}/approve", response_model=schemas.GenerationOut)
def approve_item(
    item_id: uuid.UUID,
    db: Session = Depends(get_db),
    staff: Staff = Depends(require_role(ROLE_INTEL_EDITOR, ROLE_ADMIN)),
    clock: Clock = Depends(get_clock),
    settings=Depends(get_settings),
) -> schemas.GenerationOut:
    """审批通过并生成当日提醒；重复审批不会重复提醒（结果里体现去重计数）。"""

    item = db.get(IntelItem, item_id)
    if item is None or item.deleted_at is not None or item.org_id != staff.org_id:
        raise HTTPException(status_code=404, detail="条目不存在")
    result = alerting.approve_item(db, item, staff, clock, settings)
    db.commit()
    return schemas.GenerationOut(**result.as_dict())


@router.post("/dispatch", response_model=schemas.DispatchOut)
def dispatch_due(
    db: Session = Depends(get_db),
    staff: Staff = Depends(require_role(ROLE_INTEL_EDITOR, ROLE_ADMIN)),
    clock: Clock = Depends(get_clock),
    settings=Depends(get_settings),
    notifier=Depends(get_notifier),
) -> schemas.DispatchOut:
    """投递到期的待发提醒（生产由调度器每分钟或每 5 分钟触发一次）。"""

    result = alerting.dispatch_due_alerts(db, clock, settings, notifier)
    db.commit()
    return schemas.DispatchOut(**result.as_dict())
