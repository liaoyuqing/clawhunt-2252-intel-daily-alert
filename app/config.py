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
}


def env(name: str) -> str:
    value = os.environ.get(name)
    if value is None or value.strip() == "":
        return DEFAULTS[name]
    return value.strip()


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

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)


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
    )
