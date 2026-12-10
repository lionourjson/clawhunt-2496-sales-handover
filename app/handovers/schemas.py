"""Pydantic 请求与响应模型。"""

from datetime import datetime
from typing import Any
import uuid

from pydantic import BaseModel, Field


class PackagePatchRequest(BaseModel):
    company_name: str | None = None
    contact_name: str | None = None
    contact_phone: str | None = None
    planned_move_in_date: str | None = None
    extra_notes: str | None = None


class AssignManagerRequest(BaseModel):
    manager_id: uuid.UUID


class ReturnHandoverRequest(BaseModel):
    reason: str = Field(..., min_length=1)


class HandoverOut(BaseModel):
    id: uuid.UUID
    org_id: uuid.UUID
    site_id: uuid.UUID
    contract_id: uuid.UUID
    contract_no: str
    contract_owner_id: uuid.UUID
    assigned_manager_id: uuid.UUID | None
    claimed_by: uuid.UUID | None
    claimed_at: datetime | None
    status: str
    crm_sync_status: str
    return_reason: str | None
    package_data: dict[str, Any]
    missing_fields: list[str]
