"""生产环境校验：未配置真实通知端点时禁止回落到内存桩。"""

from __future__ import annotations

from dataclasses import replace

import pytest

from app.config import Settings, validate_production_settings
from app.main import create_app
from app.services.notify import HttpInAppNotifier, StubInAppNotifier

HTTPS_ENDPOINT = "https://intel.example.test/api/in-app/notify"


def test_production_without_endpoint_refuses_to_start(settings, clock, engine):
    prod = replace(settings, environment="production")
    with pytest.raises(RuntimeError) as excinfo:
        create_app(settings=prod, clock=clock, engine=engine)
    message = str(excinfo.value)
    assert "INTEL_NOTIFY_ENDPOINT" in message
    assert "内存桩" in message

    # 直接调用校验函数同样报错（不依赖 create_app）
    with pytest.raises(RuntimeError):
        validate_production_settings(prod)


def test_production_with_https_endpoint_starts_with_http_notifier(
    settings, clock, engine
):
    prod = replace(settings, environment="production", notify_endpoint=HTTPS_ENDPOINT)
    app = create_app(settings=prod, clock=clock, engine=engine)
    assert isinstance(app.state.notifier, HttpInAppNotifier)
    assert app.state.notifier.endpoint == HTTPS_ENDPOINT


def test_development_without_endpoint_keeps_stub(settings, clock, engine):
    dev = replace(settings, environment="development", notify_endpoint="")
    app = create_app(settings=dev, clock=clock, engine=engine)
    assert isinstance(app.state.notifier, StubInAppNotifier)


def test_env_flag_marks_production() -> None:
    assert Settings(
        database_url="sqlite+pysqlite:///:memory:",
        timezone="Asia/Shanghai",
        digest_hour=9,
        urgent_days=3,
        high_relevance_score=85,
        approval_cutoff_hour=18,
        notify_endpoint="",
        auto_create=False,
        environment="PROD",
    ).is_production is True
