"""会员 CRM Outbox 异步同步处理器与可替换桩实现。"""

from datetime import datetime, timedelta
from typing import Any, Protocol
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.handovers.models import (
    HandoverOutboxEvent,
    NotificationRecord,
    SalesHandover,
    utc_now,
)

BACKOFF_MINUTES = (1, 5, 30, 30, 30)
MAX_RETRIES = 5


class MemberCrmClient(Protocol):
    """S2-CRM 会员同步接口契约。"""

    def upsert_member_from_handover(self, payload: dict[str, Any]) -> dict[str, Any]: ...


class StubMemberCrmClient:
    """本地幂等桩：按 contract_id 创建或更新会员企业、联系人与归属信息。"""

    def __init__(self, fail_times: int = 0) -> None:
        self.fail_times = fail_times
        self.calls: int = 0
        self.records_by_contract: dict[str, dict[str, Any]] = {}

    def upsert_member_from_handover(self, payload: dict[str, Any]) -> dict[str, Any]:
        self.calls += 1
        if self.calls <= self.fail_times:
            raise RuntimeError(f"CRM 桩模拟失败（第 {self.calls} 次）")
        cid = str(payload["contract_id"])
        self.records_by_contract[cid] = dict(payload)
        return {"contract_id": cid, "synced": True}


def process_outbox_event(
    db: Session,
    event_id: uuid.UUID,
    crm_client: MemberCrmClient,
    *,
    now: datetime | None = None,
) -> HandoverOutboxEvent:
    """处理单条 Outbox 事件：成功置 synced；失败按 1/5/30 分钟退避，5 次失败置 failed 并通知技术负责人。"""
    ts = now or utc_now()
    evt = db.get(HandoverOutboxEvent, event_id)
    assert evt is not None
    handover = db.get(SalesHandover, evt.handover_id)
    assert handover is not None

    try:
        crm_client.upsert_member_from_handover(evt.payload)
        evt.status = "synced"
        evt.last_error = None
        evt.next_retry_at = None
        evt.updated_at = ts
        handover.crm_sync_status = "synced"
        handover.updated_at = ts
        db.commit()
        return evt
    except Exception as exc:
        evt.retry_count += 1
        evt.last_error = str(exc)
        evt.updated_at = ts
        if evt.retry_count >= MAX_RETRIES:
            evt.status = "failed"
            evt.next_retry_at = None
            evt.tech_lead_notified = True
            handover.crm_sync_status = "failed"
            handover.updated_at = ts
            db.add(
                NotificationRecord(
                    id=uuid.uuid4(),
                    org_id=handover.org_id,
                    site_id=handover.site_id,
                    created_by=handover.created_by,
                    created_at=ts,
                    updated_at=ts,
                    handover_id=handover.id,
                    recipient_role="tech_lead",
                    recipient_id=None,
                    event_type="CRM_SYNC_FAILED",
                    message=f"交接单 {handover.contract_no} 同步会员 CRM 连续失败 {MAX_RETRIES} 次：{exc}",
                )
            )
        else:
            backoff_min = BACKOFF_MINUTES[evt.retry_count - 1]
            evt.status = "retrying"
            evt.next_retry_at = ts + timedelta(minutes=backoff_min)
        db.commit()
        return evt


def run_pending_outbox(
    db: Session,
    crm_client: MemberCrmClient,
    *,
    now: datetime | None = None,
) -> list[HandoverOutboxEvent]:
    """扫描待处理/可重试的 Outbox 事件并执行一次投递。"""
    ts = now or utc_now()
    events = db.execute(
        select(HandoverOutboxEvent)
        .where(
            HandoverOutboxEvent.deleted_at.is_(None),
            HandoverOutboxEvent.status.in_(("pending", "retrying")),
        )
        .order_by(HandoverOutboxEvent.created_at.asc())
    ).scalars().all()

    processed = []
    for evt in events:
        if evt.next_retry_at is not None and evt.next_retry_at > ts:
            continue
        processed.append(process_outbox_event(db, evt.id, crm_client, now=ts))
    return processed
