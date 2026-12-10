"""#2496 交接单领取、退回补充与 CRM Outbox 同步测试。"""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import uuid

from fastapi.testclient import TestClient
from sqlalchemy import select, text

from app.config import Settings
from app.database import create_db_engine
from app.handovers.models import HandoverOutboxEvent, NotificationRecord, SalesHandover, utc_now
from app.handovers.outbox import StubMemberCrmClient, run_pending_outbox
from app.handovers.service import compute_missing_fields
from app.main import create_app


def _clean_db(settings: Settings) -> None:
    engine = create_db_engine(settings.database_url)
    with engine.begin() as conn:
        conn.execute(
            text("TRUNCATE TABLE handover_notifications, handover_outbox_events, sales_handovers CASCADE")
        )
    engine.dispose()


def _headers(org_id: uuid.UUID, site_id: uuid.UUID, actor_id: uuid.UUID, roles: str) -> dict[str, str]:
    return {
        "X-Org-Id": str(org_id),
        "X-Site-Id": str(site_id),
        "X-Actor-Id": str(actor_id),
        "X-Actor-Roles": roles,
    }


def _seed_handover(
    db,
    *,
    org_id: uuid.UUID,
    site_id: uuid.UUID,
    advisor_id: uuid.UUID,
    contract_no: str,
    package_data: dict,
    assigned_manager_id: uuid.UUID | None = None,
) -> SalesHandover:
    now = utc_now()
    h = SalesHandover(
        id=uuid.uuid4(),
        org_id=org_id,
        site_id=site_id,
        created_by=advisor_id,
        created_at=now,
        updated_at=now,
        contract_id=uuid.uuid4(),
        contract_no=contract_no,
        contract_owner_id=advisor_id,
        assigned_manager_id=assigned_manager_id,
        status="pending_claim",
        crm_sync_status="pending",
        package_data=package_data,
        missing_fields=compute_missing_fields(package_data),
    )
    db.add(h)
    db.commit()
    return h


def test_missing_fields_422_return_and_package_patch():
    """验证验收 1：missing_fields 非空时领取返回 422 并列出缺失项；退回与补充流转。"""
    settings = Settings.from_env()
    _clean_db(settings)
    app = create_app(settings)
    session_factory = app.state.session_factory

    org_id, site_id = uuid.uuid4(), uuid.uuid4()
    advisor, mgr = uuid.uuid4(), uuid.uuid4()
    with session_factory() as db:
        h = _seed_handover(
            db,
            org_id=org_id,
            site_id=site_id,
            advisor_id=advisor,
            contract_no="HT-2026-001",
            package_data={"company_name": "示例科技有限公司（虚构）"},
        )
        hid = h.id

    hdr_mgr = _headers(org_id, site_id, mgr, "member_manager")
    hdr_adv = _headers(org_id, site_id, advisor, "advisor")

    with TestClient(app) as client:
        # 1) 缺字段领取返回 422 并列出缺失项
        r_claim = client.post(f"/api/sales/handovers/{hid}/claim", headers=hdr_mgr)
        assert r_claim.status_code == 422
        detail = r_claim.json()["detail"]
        assert detail["code"] == "HANDOVER_INCOMPLETE"
        assert set(detail["missing_fields"]) == {"contact_name", "contact_phone", "planned_move_in_date"}

        # 2) 退回原因不足 10 字返回 422
        assert client.post(f"/api/sales/handovers/{hid}/return", headers=hdr_mgr, json={"reason": "资料太少"}).status_code == 422

        # 3) 正常退回补充 -> returned_for_info
        r_ret = client.post(
            f"/api/sales/handovers/{hid}/return",
            headers=hdr_mgr,
            json={"reason": "缺少联系人姓名、联系电话与计划入驻日期，请补充后再交接"},
        )
        assert r_ret.status_code == 200
        assert r_ret.json()["status"] == "returned_for_info"

        # 4) 签约顾问补齐资料后自动回到 pending_claim
        r_patch = client.patch(
            f"/api/sales/handovers/{hid}/package",
            headers=hdr_adv,
            json={
                "contact_name": "王五（虚构）",
                "contact_phone": "13900010009",
                "planned_move_in_date": "2026-12-20",
            },
        )
        assert r_patch.status_code == 200
        assert r_patch.json()["status"] == "pending_claim"
        assert r_patch.json()["missing_fields"] == []

        # 5) 补齐后会员经理领取成功并同步 CRM
        r_ok = client.post(f"/api/sales/handovers/{hid}/claim", headers=hdr_mgr)
        assert r_ok.status_code == 200
        assert r_ok.json()["status"] == "claimed"
        assert r_ok.json()["claimed_by"] == str(mgr)

    with session_factory() as db:
        row = db.get(SalesHandover, hid)
        assert row is not None and row.crm_sync_status == "synced"
    app.state.engine.dispose()


def test_concurrent_claim_exactly_one_succeeds():
    """验证验收 2：两名会员经理并发领取同一交接单，恰好 1 人成功。"""
    settings = Settings.from_env()
    _clean_db(settings)
    app = create_app(settings, auto_sync_on_claim=False)
    session_factory = app.state.session_factory

    org_id, site_id = uuid.uuid4(), uuid.uuid4()
    advisor, mgr_a, mgr_b = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    with session_factory() as db:
        h = _seed_handover(
            db,
            org_id=org_id,
            site_id=site_id,
            advisor_id=advisor,
            contract_no="HT-2026-002",
            package_data={
                "company_name": "星云数科（虚构）",
                "contact_name": "林一（虚构）",
                "contact_phone": "13900010001",
                "planned_move_in_date": "2026-12-25",
            },
        )
        hid = h.id

    def _claim_as(uid: uuid.UUID) -> int:
        with TestClient(app) as client:
            r = client.post(
                f"/api/sales/handovers/{hid}/claim",
                headers=_headers(org_id, site_id, uid, "member_manager"),
            )
            return r.status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        codes = list(pool.map(_claim_as, [mgr_a, mgr_b]))

    assert sorted(codes) == [200, 409]
    app.state.engine.dispose()


def test_assigned_manager_b_claim_returns_403():
    """验证验收 3：被指定给会员经理甲的交接单，会员经理乙领取返回 403。"""
    settings = Settings.from_env()
    _clean_db(settings)
    app = create_app(settings)
    session_factory = app.state.session_factory

    org_id, site_id = uuid.uuid4(), uuid.uuid4()
    director, advisor, mgr_a, mgr_b = uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    with session_factory() as db:
        h = _seed_handover(
            db,
            org_id=org_id,
            site_id=site_id,
            advisor_id=advisor,
            contract_no="HT-2026-003",
            package_data={
                "company_name": "远航智造（虚构）",
                "contact_name": "陈二（虚构）",
                "contact_phone": "13900010002",
                "planned_move_in_date": "2026-12-28",
            },
        )
        hid = h.id

    with TestClient(app) as client:
        r_assign = client.post(
            f"/api/sales/handovers/{hid}/assign",
            headers=_headers(org_id, site_id, director, "site_director"),
            json={"manager_id": str(mgr_a)},
        )
        assert r_assign.status_code == 200
        assert r_assign.json()["assigned_manager_id"] == str(mgr_a)

        # 乙尝试领取返回 403
        r_b = client.post(
            f"/api/sales/handovers/{hid}/claim",
            headers=_headers(org_id, site_id, mgr_b, "member_manager"),
        )
        assert r_b.status_code == 403

        # 甲领取成功
        r_a = client.post(
            f"/api/sales/handovers/{hid}/claim",
            headers=_headers(org_id, site_id, mgr_a, "member_manager"),
        )
        assert r_a.status_code == 200
        assert r_a.json()["status"] == "claimed"

        # 列表接口覆盖（GET /api/sales/handovers & GET /{hid}）
        assert len(client.get("/api/sales/handovers", headers=_headers(org_id, site_id, mgr_a, "member_manager")).json()) == 1
        assert client.get(f"/api/sales/handovers/{hid}", headers=_headers(org_id, site_id, mgr_b, "member_manager")).status_code == 403

    app.state.engine.dispose()


def test_crm_stub_fails_5_times_sets_failed_and_notifies():
    """验证验收 4：CRM 桩连续失败 5 次后 crm_sync_status=failed。"""
    settings = Settings.from_env()
    _clean_db(settings)
    failing_crm = StubMemberCrmClient(fail_times=10)
    app = create_app(settings, crm_client=failing_crm, auto_sync_on_claim=False)
    session_factory = app.state.session_factory

    org_id, site_id = uuid.uuid4(), uuid.uuid4()
    advisor, mgr = uuid.uuid4(), uuid.uuid4()
    with session_factory() as db:
        h = _seed_handover(
            db,
            org_id=org_id,
            site_id=site_id,
            advisor_id=advisor,
            contract_no="HT-2026-004",
            package_data={
                "company_name": "青松医疗（虚构）",
                "contact_name": "张三（虚构）",
                "contact_phone": "13900010003",
                "planned_move_in_date": "2026-12-30",
            },
        )
        hid = h.id

    with TestClient(app) as client:
        r = client.post(
            f"/api/sales/handovers/{hid}/claim",
            headers=_headers(org_id, site_id, mgr, "member_manager"),
        )
        assert r.status_code == 200

    # 模拟按 1, 5, 30 分钟退避连续执行 5 次 outbox 同步
    base_now = utc_now()
    deltas = [0, 1, 6, 36, 66]
    with session_factory() as db:
        for d_min in deltas:
            run_pending_outbox(db, failing_crm, now=base_now + timedelta(minutes=d_min))

        row = db.get(SalesHandover, hid)
        assert row is not None
        assert row.crm_sync_status == "failed"

        evt = db.execute(
            select(HandoverOutboxEvent).where(HandoverOutboxEvent.handover_id == hid)
        ).scalar_one()
        assert evt.retry_count == 5
        assert evt.status == "failed"
        assert evt.tech_lead_notified is True

        notif = db.execute(
            select(NotificationRecord).where(
                NotificationRecord.handover_id == hid,
                NotificationRecord.event_type == "CRM_SYNC_FAILED",
            )
        ).scalar_one()
        assert notif.recipient_role == "tech_lead"

    app.state.engine.dispose()
