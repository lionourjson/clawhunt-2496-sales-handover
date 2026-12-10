"""S2-IAM 身份、角色与会所数据范围鉴权桩。"""

from dataclasses import dataclass
import uuid

from fastapi import Header, HTTPException


@dataclass(frozen=True)
class ActorContext:
    org_id: uuid.UUID
    site_id: uuid.UUID
    actor_id: uuid.UUID
    roles: tuple[str, ...]

    @property
    def is_site_director(self) -> bool:
        return bool(set(self.roles) & {"site_director", "club_manager", "admin"})

    @property
    def is_member_manager(self) -> bool:
        return "member_manager" in self.roles

    @property
    def is_advisor(self) -> bool:
        return "advisor" in self.roles or "sales" in self.roles


def get_current_actor(
    x_org_id: str | None = Header(default=None),
    x_site_id: str | None = Header(default=None),
    x_actor_id: str | None = Header(default=None),
    x_actor_roles: str | None = Header(default="advisor"),
) -> ActorContext:
    if not x_org_id or not x_site_id or not x_actor_id:
        raise HTTPException(status_code=401, detail="缺少必要的租户或操作者请求头")
    try:
        org_id = uuid.UUID(x_org_id)
        site_id = uuid.UUID(x_site_id)
        actor_id = uuid.UUID(x_actor_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="请求头 UUID 格式非法") from exc

    roles = tuple(r.strip() for r in (x_actor_roles or "advisor").split(",") if r.strip())
    return ActorContext(org_id=org_id, site_id=site_id, actor_id=actor_id, roles=roles)
