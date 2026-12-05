"""调度器入口：每次调用投递到期的待发提醒。

生产部署由系统 crontab 或平台调度器每分钟触发一次，例如：
    * * * * * cd /srv/intel-alert && .venv/bin/python scripts/dispatch_tick.py

脚本本身无状态，重复执行幂等（已发出的提醒不会再发）。
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import json

from app.config import load_settings
from app.core.clock import SystemClock
from app.db import build_engine, build_session_factory
from app.services import alerting
from app.services.notify import build_notifier


def main() -> int:
    settings = load_settings()
    clock = SystemClock()
    engine = build_engine(settings)
    factory = build_session_factory(engine)
    notifier = build_notifier(settings, clock)

    with factory() as session:
        result = alerting.dispatch_due_alerts(session, clock, settings, notifier)
        session.commit()
        print(json.dumps(result.as_dict(), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())