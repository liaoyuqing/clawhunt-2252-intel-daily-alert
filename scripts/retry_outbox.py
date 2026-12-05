"""补发通知发件箱里 pending / failed 的记录（进程崩溃或网络故障后的兜底入口）。

用法：
    python scripts/retry_outbox.py            # 补发一次
    python scripts/retry_outbox.py --loops 5  # 连续补发 5 轮
"""

from __future__ import annotations

import argparse
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from sqlalchemy.orm import Session

from app.config import load_settings
from app.core.clock import SystemClock
from app.db import build_engine
from app.services.notify import build_notifier, retry_pending_outbox


def main() -> int:
    parser = argparse.ArgumentParser(description="补发站内通知发件箱")
    parser.add_argument("--loops", type=int, default=1)
    parser.add_argument("--max-attempts", type=int, default=3)
    args = parser.parse_args()

    settings = load_settings()
    engine = build_engine(settings)
    clock = SystemClock()
    notifier = build_notifier(settings, clock)
    total = {"scanned": 0, "sent": 0, "failed": 0, "skipped": 0}
    for _ in range(max(1, args.loops)):
        with Session(engine) as session:
            result = retry_pending_outbox(
                session, settings, notifier, max_attempts=args.max_attempts
            )
            session.commit()
        for key in ("scanned", "sent", "failed", "skipped"):
            total[key] += getattr(result, key)
    print(json.dumps(total, ensure_ascii=False))
    return 0 if total["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
