"""FastAPI 应用入口：挂载交接单路由与可替换 CRM 桩客户端。"""

from fastapi import FastAPI

from app.api.handovers import router as handovers_router
from app.config import Settings
from app.database import create_db_engine, create_session_factory
from app.handovers.outbox import MemberCrmClient, StubMemberCrmClient


def create_app(
    settings: Settings | None = None,
    *,
    crm_client: MemberCrmClient | None = None,
    auto_sync_on_claim: bool = True,
) -> FastAPI:
    cfg = settings or Settings.from_env()
    engine = create_db_engine(cfg.database_url)
    session_factory = create_session_factory(engine)

    app = FastAPI(title="会员空间平台 · 签约交接与 CRM 同步服务")
    app.state.engine = engine
    app.state.session_factory = session_factory
    app.state.crm_client = crm_client or StubMemberCrmClient()
    app.state.auto_sync_on_claim = auto_sync_on_claim
    app.include_router(handovers_router)
    return app
