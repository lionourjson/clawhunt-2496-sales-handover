"""交接单 6 个 REST API 路由。"""

from typing import Any
import uuid

from fastapi import APIRouter, BackgroundTasks, Depends, Query, Request

from app.handovers.auth import ActorContext, get_current_actor
from app.handovers.outbox import run_pending_outbox
from app.handovers.schemas import (
    AssignManagerRequest,
    HandoverOut,
    PackagePatchRequest,
    ReturnHandoverRequest,
)
from app.handovers.service import (
    assign_handover_manager,
    claim_handover,
    get_handover_detail,
    list_handovers,
    patch_handover_package,
    return_handover_for_info,
)

router = APIRouter(prefix="/api/sales/handovers", tags=["handovers"])


def _trigger_outbox_async(app) -> None:
    with app.state.session_factory() as db:
        run_pending_outbox(db, app.state.crm_client)


@router.get("", response_model=list[HandoverOut])
def api_list_handovers(
    request: Request,
    status: str | None = Query(default=None),
    actor: ActorContext = Depends(get_current_actor),
) -> list[dict[str, Any]]:
    with request.app.state.session_factory() as db:
        return list_handovers(db, actor=actor, status_filter=status)


@router.get("/{hid}", response_model=HandoverOut)
def api_get_handover(
    hid: uuid.UUID,
    request: Request,
    actor: ActorContext = Depends(get_current_actor),
) -> dict[str, Any]:
    with request.app.state.session_factory() as db:
        return get_handover_detail(db, hid=hid, actor=actor)


@router.patch("/{hid}/package", response_model=HandoverOut)
def api_patch_package(
    hid: uuid.UUID,
    body: PackagePatchRequest,
    request: Request,
    actor: ActorContext = Depends(get_current_actor),
) -> dict[str, Any]:
    with request.app.state.session_factory() as db:
        return patch_handover_package(
            db, hid=hid, actor=actor, updates=body.model_dump(exclude_none=True)
        )


@router.post("/{hid}/assign", response_model=HandoverOut)
def api_assign_handover(
    hid: uuid.UUID,
    body: AssignManagerRequest,
    request: Request,
    actor: ActorContext = Depends(get_current_actor),
) -> dict[str, Any]:
    with request.app.state.session_factory() as db:
        return assign_handover_manager(db, hid=hid, actor=actor, manager_id=body.manager_id)


@router.post("/{hid}/claim", response_model=HandoverOut)
def api_claim_handover(
    hid: uuid.UUID,
    background_tasks: BackgroundTasks,
    request: Request,
    actor: ActorContext = Depends(get_current_actor),
) -> dict[str, Any]:
    with request.app.state.session_factory() as db:
        result = claim_handover(db, hid=hid, actor=actor)
    if request.app.state.auto_sync_on_claim:
        background_tasks.add_task(_trigger_outbox_async, request.app)
    return result


@router.post("/{hid}/return", response_model=HandoverOut)
def api_return_handover(
    hid: uuid.UUID,
    body: ReturnHandoverRequest,
    request: Request,
    actor: ActorContext = Depends(get_current_actor),
) -> dict[str, Any]:
    with request.app.state.session_factory() as db:
        return return_handover_for_info(db, hid=hid, actor=actor, reason=body.reason)
