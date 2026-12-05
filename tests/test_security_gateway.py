"""网关身份签名：缺失/伪造/过期时间戳一律 401，正确签名放行；未配置密钥时仅本地演示放行。"""

from __future__ import annotations

import hashlib
import hmac
from dataclasses import replace

from fastapi.testclient import TestClient

from app.main import create_app

SECRET = "demo-gateway-secret-not-a-real-key"


def _sign(staff_id: str, timestamp: int, secret: str = SECRET) -> str:
    message = staff_id + "\n" + str(timestamp)
    return hmac.new(secret.encode("utf-8"), message.encode("utf-8"), hashlib.sha256).hexdigest()


def _headers(staff_id, timestamp, secret: str = SECRET, signature: str | None = None):
    return {
        "X-Staff-Id": str(staff_id),
        "X-Staff-Signature": signature or _sign(str(staff_id), timestamp, secret),
        "X-Gateway-Timestamp": str(timestamp),
    }


def _secure_client(settings, engine, clock, notifier):
    secured = replace(settings, gateway_secret=SECRET, signature_window_seconds=300)
    app = create_app(settings=secured, clock=clock, notifier=notifier, engine=engine)
    return TestClient(app)


def test_missing_signature_rejected(settings, engine, clock, notifier, seed):
    with _secure_client(settings, engine, clock, notifier) as client:
        response = client.get(
            "/api/intel/alerts", headers={"X-Staff-Id": str(seed["manager_a"])}
        )
    assert response.status_code == 401
    assert "签名" in response.json()["detail"]


def test_wrong_signature_rejected(settings, engine, clock, notifier, seed):
    timestamp = int(clock.now().timestamp())
    headers = _headers(seed["manager_a"], timestamp, signature="0" * 64)
    with _secure_client(settings, engine, clock, notifier) as client:
        response = client.get("/api/intel/alerts", headers=headers)
    assert response.status_code == 401
    assert "签名校验失败" in response.json()["detail"]


def test_signature_for_another_staff_rejected(settings, engine, clock, notifier, seed):
    timestamp = int(clock.now().timestamp())
    forged = _headers(seed["manager_b"], timestamp, signature=_sign(str(seed["manager_a"]), timestamp))
    with _secure_client(settings, engine, clock, notifier) as client:
        response = client.get("/api/intel/alerts", headers=forged)
    assert response.status_code == 401


def test_expired_timestamp_rejected(settings, engine, clock, notifier, seed):
    stale = int(clock.now().timestamp()) - 601
    with _secure_client(settings, engine, clock, notifier) as client:
        response = client.get("/api/intel/alerts", headers=_headers(seed["manager_a"], stale))
    assert response.status_code == 401
    assert "时间戳" in response.json()["detail"]


def test_valid_signature_accepted(settings, engine, clock, notifier, seed):
    timestamp = int(clock.now().timestamp())
    with _secure_client(settings, engine, clock, notifier) as client:
        response = client.get(
            "/api/intel/alerts", headers=_headers(seed["manager_a"], timestamp)
        )
    assert response.status_code == 200
    assert response.json()["total"] == 0


def test_demo_mode_without_secret_allows_plain_header(client, seed):
    """未配置 INTEL_GATEWAY_SECRET 时只允许本地演示：README「对接点」已标注生产必须配置。"""

    response = client.get("/api/intel/alerts", headers={"X-Staff-Id": str(seed["manager_a"])})
    assert response.status_code == 200
