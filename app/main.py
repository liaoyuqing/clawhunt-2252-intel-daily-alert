"""应用入口：uvicorn app.main:app"""

from __future__ import annotations

from fastapi import FastAPI

from app.api.intel import router as intel_router
from app.config import Settings, load_settings, validate_production_settings
from app.core.clock import Clock, SystemClock
from app.db import build_engine, build_session_factory
from app.models.base import Base
from app.services.notify import build_notifier


def create_app(
    settings: Settings | None = None,
    clock: Clock | None = None,
    notifier=None,
    engine=None,
) -> FastAPI:
    resolved_settings = settings or load_settings()
    # 生产环境启动校验：未配置通知端点直接拒绝启动，避免回落到内存桩。
    validate_production_settings(resolved_settings)
    resolved_clock = clock or SystemClock()
    resolved_engine = engine or build_engine(resolved_settings)

    app = FastAPI(
        title="会员空间平台 · 情报简报当日提醒",
        version="1.0.0",
        description="条目审批通过后按负责会员经理生成当日汇总提醒（工单 2252）。",
    )
    app.state.settings = resolved_settings
    app.state.clock = resolved_clock
    app.state.engine = resolved_engine
    app.state.session_factory = build_session_factory(resolved_engine)
    app.state.notifier = notifier or build_notifier(resolved_settings, resolved_clock)

    if resolved_settings.auto_create:
        Base.metadata.create_all(resolved_engine)

    app.include_router(intel_router)

    @app.get("/healthz")
    def healthz() -> dict:
        return {"status": "ok", "timezone": resolved_settings.timezone}

    return app


app = create_app()
