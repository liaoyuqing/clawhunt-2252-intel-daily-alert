"""运行期配置：只从环境变量读取，不在代码或仓库中保存任何密钥。"""

from __future__ import annotations

import os
from dataclasses import dataclass
from zoneinfo import ZoneInfo

DEFAULTS = {
    "INTEL_DATABASE_URL": "sqlite+pysqlite:///./var/intel.db",
    "INTEL_TZ": "Asia/Shanghai",
    "INTEL_DIGEST_HOUR": "9",
    "INTEL_URGENT_DAYS": "3",
    "INTEL_HIGH_RELEVANCE_SCORE": "85",
    "INTEL_APPROVAL_CUTOFF_HOUR": "18",
    "INTEL_NOTIFY_ENDPOINT": "",
    "INTEL_AUTO_CREATE": "0",
    "INTEL_GATEWAY_SECRET": "",
    "INTEL_SIGNATURE_WINDOW_SECONDS": "300",
    "INTEL_ALLOW_INSECURE_NOTIFY": "0",
    "INTEL_ENV": "development",
}


def env(name: str) -> str:
    value = os.environ.get(name)
    if value is None or value.strip() == "":
        return DEFAULTS[name]
    return value.strip()


def env_alias(*names: str, default: str = "") -> str:
    """按顺序读多个环境变量名，取第一个非空值。"""

    for name in names:
        value = os.environ.get(name)
        if value is not None and value.strip() != "":
            return value.strip()
    return default


@dataclass(frozen=True)
class Settings:
    """全部可调参数；生产环境通过环境变量注入，不写死。"""

    database_url: str
    timezone: str
    digest_hour: int
    urgent_days: int
    high_relevance_score: int
    approval_cutoff_hour: int
    notify_endpoint: str
    auto_create: bool
    # 网关身份签名：为空表示仅本地演示（生产必须配置，见 README「对接点」）。
    gateway_secret: str = ""
    # 网关签名时间戳允许的偏差窗口（秒），默认 ±300。
    signature_window_seconds: int = 300
    # 是否允许通知端点使用 http（仅本机演示；生产必须为 https）。
    allow_insecure_notify: bool = False
    # 运行环境：production/prod 视为生产，其余视为开发或演示。
    environment: str = "development"

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    @property
    def is_production(self) -> bool:
        return self.environment.strip().lower() in {"production", "prod"}


def load_settings() -> Settings:
    return Settings(
        database_url=env("INTEL_DATABASE_URL"),
        timezone=env("INTEL_TZ"),
        digest_hour=int(env("INTEL_DIGEST_HOUR")),
        urgent_days=int(env("INTEL_URGENT_DAYS")),
        high_relevance_score=int(env("INTEL_HIGH_RELEVANCE_SCORE")),
        approval_cutoff_hour=int(env("INTEL_APPROVAL_CUTOFF_HOUR")),
        notify_endpoint=env("INTEL_NOTIFY_ENDPOINT"),
        auto_create=env("INTEL_AUTO_CREATE") == "1",
        gateway_secret=env("INTEL_GATEWAY_SECRET"),
        signature_window_seconds=int(env("INTEL_SIGNATURE_WINDOW_SECONDS")),
        allow_insecure_notify=env("INTEL_ALLOW_INSECURE_NOTIFY") == "1",
        environment=env_alias("INTEL_ENV", "APP_ENV", default="development"),
    )


def validate_production_settings(settings: Settings) -> None:
    """生产环境启动校验：必须配置真实的站内通知端点，禁止回落到内存桩。

    内存桩只写发件箱表、不触达任何外部系统，进程重启后也无法补发，
    因此生产环境必须通过 INTEL_NOTIFY_ENDPOINT 指向平台员工通知接口。
    """

    if settings.is_production and not settings.notify_endpoint.strip():
        raise RuntimeError(
            "生产环境必须配置 INTEL_NOTIFY_ENDPOINT，禁止使用内存桩",
        )
