"""交接单核心业务逻辑：列表权限、详情、补充资料、指定、并发领取、退回补充。"""

from typing import Any
import uuid

from fastapi import HTTPException
from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

from app.handovers.auth import ActorContext
from app.handovers.models import (
    HandoverOutboxEvent,
    NotificationRecord,
    SalesHandover,
    utc_now,
)

REQUIRED_PACKAGE_FIELDS = (
    "company_name",
    "contact_name",
    "contact_phone",
    "planned_move_in_date",
)


def compute_missing_fields(package_data: dict[str, Any]) -> list[str]:
    missing = []
    for field in REQUIRED_PACKAGE_FIELDS:
        val = package_data.get(field)
        if val is None or (isinstance(val, str) and not val.strip()):
            missing.append(field)
    return missing


def serialize_handover(h: SalesHandover) -> dict[str, Any]:
    return {
        "id": h.id,
        "org_id": h.org_id,
        "site_id": h.site_id,
        "contract_id": h.contract_id,
        "contract_no": h.contract_no,
        "contract_owner_id": h.contract_owner_id,
        "assigned_manager_id": h.assigned_manager_id,
        "claimed_by": h.claimed_by,
        "claimed_at": h.claimed_at,
        "status": h.status,
        "crm_sync_status": h.crm_sync_status,
        "return_reason": h.return_reason,
        "package_data": h.package_data or {},
        "missing_fields": h.missing_fields or [],
    }


def _get_handover_for_org(db: Session, hid: uuid.UUID, actor: ActorContext) -> SalesHandover:
    h = db.execute(
        select(SalesHandover).where(
            SalesHandover.id == hid,
            SalesHandover.deleted_at.is_(None),
        )
    ).scalar_one_or_none()
    if h is None:
        raise HTTPException(status_code=404, detail="交接单不存在")
    if h.org_id != actor.org_id or h.site_id != actor.site_id:
        raise HTTPException(status_code=403, detail="无权访问其他组织或会所的交接单")
    return h


def list_handovers(
    db: Session,
    *,
    actor: ActorContext,
    status_filter: str | None = None,
) -> list[dict[str, Any]]:
    stmt = select(SalesHandover).where(
        SalesHandover.org_id == actor.org_id,
        SalesHandover.site_id == actor.site_id,
        SalesHandover.deleted_at.is_(None),
    )
    if actor.is_site_director:
        pass
    elif actor.is_member_manager:
        stmt = stmt.where(
            or_(
                SalesHandover.status == "pending_claim",
                SalesHandover.claimed_by == actor.actor_id,
            )
        )
    else:
        stmt = stmt.where(SalesHandover.contract_owner_id == actor.actor_id)

    if status_filter:
        stmt = stmt.where(SalesHandover.status == status_filter)
    rows = db.execute(stmt.order_by(SalesHandover.created_at.desc())).scalars().all()
    return [serialize_handover(r) for r in rows]


def get_handover_detail(db: Session, *, hid: uuid.UUID, actor: ActorContext) -> dict[str, Any]:
    h = _get_handover_for_org(db, hid, actor)
    if not actor.is_site_director:
        if actor.is_member_manager:
            if h.status != "pending_claim" and h.claimed_by != actor.actor_id:
                raise HTTPException(status_code=403, detail="无权查看他人已领取的交接单")
        elif h.contract_owner_id != actor.actor_id:
            raise HTTPException(status_code=403, detail="顾问仅可查看本人签约的交接单")
    return serialize_handover(h)


def patch_handover_package(
    db: Session,
    *,
    hid: uuid.UUID,
    actor: ActorContext,
    updates: dict[str, Any],
) -> dict[str, Any]:
    h = _get_handover_for_org(db, hid, actor)
    if h.contract_owner_id != actor.actor_id and not actor.is_site_director:
        raise HTTPException(status_code=403, detail="仅签约顾问本人可补充交接资料")
    if h.status not in ("pending_claim", "returned_for_info"):
        raise HTTPException(status_code=409, detail="当前状态不允许修改交接资料")

    pkg = dict(h.package_data or {})
    for k, v in updates.items():
        if v is not None:
            pkg[k] = v
    missing = compute_missing_fields(pkg)
    h.package_data = pkg
    h.missing_fields = missing
    if h.status == "returned_for_info" and not missing:
        h.status = "pending_claim"
    h.updated_at = utc_now()
    db.commit()
    db.refresh(h)
    return serialize_handover(h)


def assign_handover_manager(
    db: Session,
    *,
    hid: uuid.UUID,
    actor: ActorContext,
    manager_id: uuid.UUID,
) -> dict[str, Any]:
    if not actor.is_site_director:
        raise HTTPException(status_code=403, detail="仅会所负责人可指定目标会员经理")
    h = _get_handover_for_org(db, hid, actor)
    if h.status == "claimed":
        raise HTTPException(status_code=409, detail="交接单已被领取")
    h.assigned_manager_id = manager_id
    h.updated_at = utc_now()
    db.commit()
    db.refresh(h)
    return serialize_handover(h)


def claim_handover(
    db: Session,
    *,
    hid: uuid.UUID,
    actor: ActorContext,
) -> dict[str, Any]:
    if not actor.is_member_manager and not actor.is_site_director:
        raise HTTPException(status_code=403, detail="仅会员经理可执行领取")

    h = _get_handover_for_org(db, hid, actor)
    if h.assigned_manager_id is not None and h.assigned_manager_id != actor.actor_id:
        raise HTTPException(status_code=403, detail="该交接单已指定给其他会员经理")

    missing = compute_missing_fields(h.package_data or {})
    if missing:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "HANDOVER_INCOMPLETE",
                "message": "交接资料不完整，无法领取",
                "missing_fields": missing,
            },
        )

    now = utc_now()
    # 数据库原子条件更新：保证并发领取恰好 1 人成功，其余返回 409
    res = db.execute(
        update(SalesHandover)
        .where(
            SalesHandover.id == hid,
            SalesHandover.org_id == actor.org_id,
            SalesHandover.site_id == actor.site_id,
            SalesHandover.status == "pending_claim",
            or_(
                SalesHandover.assigned_manager_id.is_(None),
                SalesHandover.assigned_manager_id == actor.actor_id,
            ),
        )
        .values(
            status="claimed",
            claimed_by=actor.actor_id,
            claimed_at=now,
            updated_at=now,
        )
    )
    if res.rowcount != 1:
        db.rollback()
        raise HTTPException(status_code=409, detail="交接单已被其他会员经理领取或状态不可领取")

    db.flush()
    updated = db.get(SalesHandover, hid)
    assert updated is not None
    pkg = updated.package_data or {}
    db.add(
        HandoverOutboxEvent(
            id=uuid.uuid4(),
            org_id=updated.org_id,
            site_id=updated.site_id,
            created_by=actor.actor_id,
            created_at=now,
            updated_at=now,
            handover_id=updated.id,
            contract_id=updated.contract_id,
            status="pending",
            retry_count=0,
            payload={
                "contract_id": str(updated.contract_id),
                "contract_no": updated.contract_no,
                "org_id": str(updated.org_id),
                "site_id": str(updated.site_id),
                "manager_id": str(actor.actor_id),
                "company_name": pkg.get("company_name"),
                "contact_name": pkg.get("contact_name"),
                "contact_phone": pkg.get("contact_phone"),
                "planned_move_in_date": pkg.get("planned_move_in_date"),
            },
        )
    )
    db.commit()
    db.refresh(updated)
    return serialize_handover(updated)


def return_handover_for_info(
    db: Session,
    *,
    hid: uuid.UUID,
    actor: ActorContext,
    reason: str,
) -> dict[str, Any]:
    if not actor.is_member_manager and not actor.is_site_director:
        raise HTTPException(status_code=403, detail="仅会员经理可退回交接单")
    clean_reason = (reason or "").strip()
    if len(clean_reason) < 10:
        raise HTTPException(status_code=422, detail="退回原因不少于 10 个字符")

    h = _get_handover_for_org(db, hid, actor)
    if h.status != "pending_claim":
        raise HTTPException(status_code=409, detail="仅待领取状态的交接单可退回")

    now = utc_now()
    h.status = "returned_for_info"
    h.return_reason = clean_reason
    h.updated_at = now
    db.add(
        NotificationRecord(
            id=uuid.uuid4(),
            org_id=h.org_id,
            site_id=h.site_id,
            created_by=actor.actor_id,
            created_at=now,
            updated_at=now,
            handover_id=h.id,
            recipient_role="advisor",
            recipient_id=h.contract_owner_id,
            event_type="HANDOVER_RETURNED_FOR_INFO",
            message=f"交接单 {h.contract_no} 已被退回补充资料：{clean_reason}",
        )
    )
    db.commit()
    db.refresh(h)
    return serialize_handover(h)
