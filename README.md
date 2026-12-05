# 会员空间平台 · 情报简报当日提醒（工单 2252）

会员经理的「高相关度政策当日提醒」后端实现：情报条目审批通过后，按负责会员经理（manager_id）生成站内提醒，
同一经理同一天的提醒合并为一条汇总，18:00 之后审批的提醒顺延到次日 09:00 发出。

日期语义是两条独立时间线，合并与去重的键是**审批日**而不是投递日：

- **审批日 `intel_alerts.entry_date`**（明细为 `intel_alert_items.approved_date`）：这批条目哪天审批的，
  **唯一键 `(org_id, manager_id, entry_date)` 用它**，因此 12-05 19:30 审批的提醒与 12-06 08:00 审批的提醒
  一定是两条汇总，不会合并，19:30 那条也就不会被次日早上的新条目提前发走。
- **投递日 `intel_alerts.digest_date`** 与 **投递时刻 `scheduled_at`**：只表示这条汇总什么时候发到工作台。
  18:00 之后审批时审批日与投递日相差一天（12-05 审批 → 12-06 09:00 投递），审批日完整保留。

同一审批日内多次审批仍合并成一条汇总；若其中有一条在 18:00 之后审批，这条汇总的 `digest_date`/`scheduled_at`
顺延到次日 09:00（取较晚的计划），已经发过的、属于同一审批日的汇总会在同一天内立即补发新条目（见 6、7 节）。

本仓库是独立可运行工程，不依赖其它工单的线上服务：账号、条目、匹配数据由本仓库的表承载，
站内通知走接口桩（见第 8 节对接点）。

## 1. 交付范围

| 交付物 | 位置 |
| --- | --- |
| 提醒生成与汇总代码 | `app/services/alerting.py` |
| 站内通知接口桩 | `app/services/notify.py`（`StubInAppNotifier`，另有 `HttpInAppNotifier` 生产适配器） |
| 查询接口（会员经理只看本人） | `app/api/intel.py` → `GET /api/intel/alerts?status=` |
| 单元测试（含时间模拟、并发、生产校验、发件箱重试） | `tests/`（43 个用例，12 个文件） |
| 数据迁移 | `alembic/versions/0001_init.py`、`0002_entry_date.py`、`0003_entry_key.py`、`0004_outbox_status.py` |
| 发件箱重试入口 | `scripts/retry_outbox.py`（补发 pending / failed 通知） |
| 运行说明与逐条验收复现 | 本 README |
| 真实运行证据 | `docs/checks/`（测试、验收自检、接口冒烟、迁移与回滚日志） |

## 2. 技术栈与依赖

- Python 3.11+，FastAPI 0.115，SQLAlchemy 2.0，Alembic 1.14，Pydantic 2.10；
- 生产数据库 PostgreSQL 16（`psycopg` 驱动），模型与迁移均按 PG 类型编写；
- 测试与本地演示用 SQLite 内存库，同一个 SQLAlchemy 模型，不需要额外服务；
- 不引入任何向境外发送数据的第三方 SDK；站内通知只调平台内部接口，只用标准库 `urllib`；
- 所有配置与密钥只从环境变量读取，仓库内不含任何密钥。

依赖清单：`requirements.txt`（运行时 + 测试）。

## 3. 目录结构

```text
app/
  config.py              环境变量配置（Settings，含网关签名与通知 HTTPS 开关）
  db.py                  引擎与会话工厂
  main.py                create_app 工厂 + uvicorn 入口
  api/
    deps.py              网关身份依赖（X-Staff-Id + HMAC 签名）、角色守卫、会话依赖
    schemas.py           请求/响应模型（AlertOut 同时返回 entry_date 与 digest_date）
    intel.py             提醒查询、标记已读、建条目、审批、投递
  core/
    clock.py             Clock 协议 + SystemClock + FrozenClock（时间模拟）
    errors.py            领域异常
  models/
    base.py              统一字段（id/org_id/site_id/created_at/created_by/updated_at/deleted_at）
    intel.py             staff / intel_items / intel_matches / intel_alerts / intel_alert_items / notification_outbox
  services/
    alerting.py          提醒生成（按审批日合并）、汇总渲染、紧急标记、投递、已读、已发后同日追加补发
    notify.py            站内通知接口桩与生产适配器（强制 HTTPS）
alembic/versions/0001_init.py          初始表结构迁移
alembic/versions/0002_entry_date.py    审批日字段迁移（entry_date / approved_date）
alembic/versions/0003_entry_key.py     唯一键从投递日切到审批日（org_id, manager_id, entry_date）
alembic/versions/0004_outbox_status.py 通知发件箱增加 status / attempts / last_error
scripts/
  acceptance_check.py    逐条执行 6 条验收判据并输出机器可读结果
  api_smoke.py           走一遍真实 HTTP 路径的接口冒烟（含已读后补发、跨审批日拆分）
  dispatch_tick.py       调度器入口（每分钟一次，幂等）
  retry_outbox.py        补发发件箱里 pending / failed 的记录（崩溃或断网后的兜底）
  seed_demo.py           生成虚构演示数据
tests/                   43 个用例（AC1/AC1b/AC2/AC3/AC3b/AC4 + 汇总规则 + 安全专测 + 并发 + 生产校验 + 发件箱持久化）
docs/checks/             真实运行日志
```

## 4. 安装与运行

```bash
python -m venv .venv
python -m pip install -r requirements.txt

# 建表（默认 SQLite 落在 var/intel.db；生产用 INTEL_DATABASE_URL 指向 PostgreSQL 16）
python -m alembic upgrade head

# 启动服务（只写端口，不写地址）
uvicorn app.main:app --port 8080
```

预期输出：Alembic 依次打印 `Running upgrade  -> 0001_init`、`Running upgrade 0001_init -> 0002_entry_date`、
`Running upgrade 0002_entry_date -> 0003_entry_key`；
uvicorn 打印 `Application startup complete.`；`GET /healthz` 返回 `{"status":"ok","timezone":"Asia/Shanghai"}`。

生成虚构演示数据（仅虚构企业与个人信息）：

```bash
python scripts/seed_demo.py
```

输出 5 个账号 UUID 与 3 条条目 UUID，可直接用于下面的接口调用。

### 环境变量

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `INTEL_DATABASE_URL` | `sqlite+pysqlite:///./var/intel.db` | 生产改为 PG 连接串，例如 `postgresql+psycopg://user:pass@db:5432/intel` |
| `INTEL_TZ` | `Asia/Shanghai` | 业务时区，决定「当天」「18:00」「次日 09:00」 |
| `INTEL_DIGEST_HOUR` | `9` | 次日投递整点 |
| `INTEL_APPROVAL_CUTOFF_HOUR` | `18` | 审批截止小时，达到即顺延 |
| `INTEL_URGENT_DAYS` | `3` | 紧急阈值（天） |
| `INTEL_HIGH_RELEVANCE_SCORE` | `85` | 高相关阈值 |
| `INTEL_NOTIFY_ENDPOINT` | 空 | 平台员工站内通知地址，必须是 `https://`；为空时用接口桩 |
| `INTEL_ALLOW_INSECURE_NOTIFY` | `0` | 置 1 才允许通知端点使用 http（仅本机演示） |
| `INTEL_GATEWAY_SECRET` | 空 | 平台网关共享密钥；配置后强制校验 `X-Staff-Signature` 与 `X-Gateway-Timestamp` |
| `INTEL_SIGNATURE_WINDOW_SECONDS` | `300` | 网关签名时间戳允许的偏差窗口（秒） |
| `INTEL_AUTO_CREATE` | `0` | 本地开发置 1 可跳过 Alembic 直接建表 |
| `INTEL_ENV`（或 `APP_ENV`） | `development` | 置 `production`/`prod` 时启动校验：未配置 `INTEL_NOTIFY_ENDPOINT` 直接抛 `RuntimeError` 拒绝启动 |

## 5. 接口

| 方法 | 路径 | 说明 | 身份要求 |
| --- | --- | --- | --- |
| GET | `/api/intel/alerts?status=` | 会员经理查看自己的提醒，`status` 取 `pending`/`sent`/`read`/`all` | 员工账号（会员账号 403） |
| POST | `/api/intel/alerts/{id}/read` | 工作台查看后标记已读；他人提醒返回 404，未发出返回 409 | 员工账号且为提醒归属人 |
| POST | `/api/intel/items` | 建情报条目并写入匹配关系 | `intel_editor` / `admin` |
| POST | `/api/intel/items/{id}/approve` | 审批通过并生成提醒（重复调用幂等） | `intel_editor` / `admin` |
| POST | `/api/intel/dispatch` | 投递到期待发提醒（调度器调用，幂等） | `intel_editor` / `admin` |
| GET | `/healthz` | 健康检查 | 无 |

身份通过三个请求头传入，由平台网关在校验登录态后注入：

- `X-Staff-Id`：当前登录员工 UUID；
- `X-Gateway-Timestamp`：签发时刻的 epoch 秒；
- `X-Staff-Signature`：`hex(HMAC-SHA256(secret, staff_id + "\n" + timestamp))`，`secret` 取自 `INTEL_GATEWAY_SECRET`。

配置了 `INTEL_GATEWAY_SECRET` 时，缺失签名、签名不符、时间戳超出 `INTEL_SIGNATURE_WINDOW_SECONDS`（默认 ±300 秒）
一律 401；未配置时只允许本地演示（生产必须配置，见第 8 节）。本服务不解析密码、不保存用户令牌。

建条目示例：

```json
{
  "title": "制造业数字化转型专项资金申报通知",
  "company_name": "示例智能装备有限公司",
  "deadline": "2026-12-07",
  "source_url": "https://intel.example.test/policy/2026-1201",
  "score": 92,
  "matches": [{"manager_id": "<会员经理 UUID>", "score": 92, "status": "confirmed"}]
}
```

审批返回（合并到已有汇总时 `created_alerts` 为 0、`merged_items` 为 1）：

```json
{"item_id":"<条目 UUID>","created_alerts":1,"merged_items":0,"duplicate_skipped":0,
 "low_relevance_skipped":0,"non_employee_skipped":0,"alert_ids":["<提醒 UUID>"],"manager_ids":["<经理 UUID>"]}
```

查询返回（节选，`entry_date` 与 `digest_date` 都返回，明细带 `approved_date`）：

```json
{"total":1,"items":[{"entry_date":"2026-12-05","digest_date":"2026-12-06","status":"pending","item_count":3,
 "urgent_count":1,"title":"情报简报 2026-12-06｜3 条政策提醒",
 "body":"【情报简报】2026-12-06 高相关度政策提醒（审批日 2026-12-05，共 3 条，其中紧急 1 条）...",
 "items":[{"approved_date":"2026-12-05","is_urgent":true,"title":"..."}]}]}
```

## 6. 业务规则与实现位置

| 规则 | 实现 |
| --- | --- |
| 审批通过时对 `score >= 85` 且匹配状态为 `suggested`/`confirmed` 的匹配生成提醒 | `app/services/alerting.py` 的 `generate_alerts_for_item`，阈值取 `INTEL_HIGH_RELEVANCE_SCORE` |
| 同一经理同一天多条提醒合并为一条汇总（含标题、企业、截止日期、原文链接） | `get_or_create_alert` 按 `(org_id, manager_id, entry_date)` 取或建（唯一键同名）；`render_digest` 渲染正文 |
| 审批日是合并与去重的键，投递日只决定何时发出 | 建汇总时 `entry_date = local_date_of(item.approved_at)`；同一审批日再审批只并入同一条；`digest_date`/`scheduled_at` 取**较晚**的计划（18:00 后那批不被更早的立即投递覆盖） |
| 不同审批日的提醒绝不合并 | 唯一键含 `entry_date`：12-05 19:30 的汇总（计划 12-06 09:00）与 12-06 08:00 的汇总互不影响，后者立即发出，前者仍在 09:00 发出 |
| 每条明细可追溯到自己的审批日 | `IntelAlertItem.approved_date = local_date_of(item.approved_at)`，非空 + 索引 |
| 截止日期在 3 天内标记【紧急】 | `is_urgent`：`(deadline - digest_date).days <= INTEL_URGENT_DAYS`，正文前置【紧急】并计入 `urgent_count` |
| 同一条目对同一经理只提醒一次 | `intel_alert_items` 唯一键 `(org_id, manager_id, intel_item_id)`，服务层先查再插 |
| 只发给员工，不发会员 | `Staff.account_type` 判定 + `Notifier._guard`，会员账号直接抛 `NonEmployeeRecipient` |
| 工作台查看后置为已读 | `mark_alert_read`，仅本人、仅已发送可置已读（未发送返回 409） |
| 18:00 之后审批次日 09:00 发出 | `plan_schedule`：本地小时 `>= 18` → 次日 `INTEL_DIGEST_HOUR` 整点；否则立即进入待发 |
| 当天汇总已发出后又来新条目（同一审批日） | `_reopen_if_delivered`：重渲染正文、重算 `item_count`/`urgent_count`、`revision + 1`、`status=pending`、`scheduled_at=now()`，下一轮 dispatch 立即补发同一条提醒；跨审批日不会走这条分支 |
| 并发审批同一经理同一审批日只建一条汇总 | 唯一键 `(org_id, manager_id, entry_date)` + PostgreSQL `SELECT ... FOR UPDATE` + 撞键时回滚 SAVEPOINT 重新读取并合并（不抛 500） |
| 并发投递同一条提醒不重复发送 | `dispatch_due_alerts` 用 `FOR UPDATE SKIP LOCKED` 取待发行，同一事务内改 `status=sent`；已发送的不在待发集合内 |
| 通知发送失败不丢提醒 | 发件箱先写 `status=pending`，成功置 `sent`，失败置 `failed` + `last_error` + `attempts+1`；提醒保持 `pending`，`scripts/retry_outbox.py` 补发 |

补充行为（已发出的汇总追加新条目）：同一 `alert_id` 被再次投递，`notification_outbox` 会多一条记录，
两条记录指向同一条提醒；会员经理工作台看到的始终是当天最新的合并结果，`revision` 记录投递轮次。

## 7. 验收逐条复现

先跑全量测试（预期 43 passed，退出码 0）：

```bash
python -m pytest -q
```

实测：`43 passed`，退出码 0，日志 `docs/checks/pytest.log`、用例清单 `docs/checks/pytest-verbose.log`。

再跑验收自检脚本（逐条判据，输出期望值与实测值）：

```bash
python scripts/acceptance_check.py
```

实测输出（原样，见 `docs/checks/ac-checks.log`）：

```text
AC1 | 同一经理当天 3 条高相关条目只生成 1 条汇总提醒 | 提醒条数=1; 汇总条目数=3; 站内通知次数=1 | 同上 | PASS
AC1b | 当天汇总已发出后追加条目仍需再次投递同一提醒 | 提醒条数=1; 追加后状态=pending; 版本=2; 汇总条目数=2; 二次投递=1; 投递记录数=2; 同一提醒=true | 同上 | PASS
AC2 | 同一条目对同一经理重复触发时不重复提醒 | 首次新建=1; 二次新建=0; 二次去重跳过=1; 提醒条数=1; 绑定明细数=1 | 同上 | PASS
AC3 | 18:00 后审批产生的提醒在次日 09:00 发出，审批日不丢（时间模拟） | 审批日=2026-12-05; 投递日=2026-12-06; 明细审批日=2026-12-05; 计划投递=2026-12-06 09:00; 当天20:00投递=0; 次日08:59投递=0; 次日09:00投递=1; 终态=sent | 同上 | PASS
AC3b | 跨审批日的提醒不合并：19:30 的提醒不会被次日早上审批的条目提前发走 | 提醒条数=2; 审批日=2026-12-05,2026-12-06; 新建提醒=1; 首条计划=2026-12-06 09:00; 次日08:00投递=1; 次日08:00首条状态=pending; 次日09:00投递=1; 首条终态=sent | 同上 | PASS
AC4 | 提醒接收人只有员工账号，不含会员账号 | 收件人数=1; 收件账号类型=employee; 含会员账号=false; 提醒归属人=经理true; 会员匹配跳过数=1 | 同上 | PASS
汇总：共 6 条判据，PASS 6 条，FAIL 0 条
```

（表中「同上」表示实测值与期望值逐字相同，完整原样输出见日志文件。）

### AC1 同一经理当天 3 条高相关条目只生成 1 条汇总提醒

- 输入：会员经理甲（员工）在 2026-12-05 10:00 前后依次审批 3 条 `score` 分别为 90/91/92 的条目；
- 操作：`python -m pytest tests/test_ac1_digest_merge.py -q`；
- 预期：`intel_alerts` 只有 1 行、`item_count=3`、正文含 3 个标题/企业/原文链接，投递 1 次；
- 证据：`tests/test_ac1_digest_merge.py`（2 个用例：同日同刻、分批审批）；
- 实测：2 passed。分批用例中 10:00 投递过一次，11:00 与 14:00 追加后仍是同一条记录，`revision=2`。

### AC1b 当天汇总已发出后追加条目：立即补发同一条提醒

- 输入：10:00 审批第 1 条 → dispatch（`sent`）→ 11:00 审批同经理第 2 条；
- 操作：`python -m pytest tests/test_ac1b_merge_after_sent.py -q`；
- 预期：`revision=2`、`status=pending`、`sent_at IS NULL`、正文含 2 条、`scheduled_at=now`；
  再次 dispatch `delivered=1`，`notification_outbox` 有 2 条记录且 `alert_id` 相同；
- 证据：`tests/test_ac1b_merge_after_sent.py`（2 个用例：sent 后追加、read 后追加）；
- 实测：2 passed。

### AC2 同一条目对同一经理重复触发时不重复提醒

- 输入：同一条目对同一经理连续审批两次（含接口层 `POST /approve` 两次）；
- 操作：`python -m pytest tests/test_ac2_dedup.py -q`；
- 预期：第二次 `created_alerts=0`、`duplicate_skipped=1`，提醒仍 1 条、绑定明细仍 1 条；
- 证据：`tests/test_ac2_dedup.py`；
- 实测：2 passed。

### AC3 18:00 后审批产生的提醒在次日 09:00 发出（含审批日事实链）

- 输入：冻结时钟 **2026-12-05 19:30（Asia/Shanghai）** 审批 1 条 `score=95` 的条目；
- 操作：`python -m pytest tests/test_ac3_schedule.py -q`，随后把时钟设为 20:00、次日 08:59、次日 09:00 各投递一次；
- 实测事实链：

| 观测点 | 实测值 |
| --- | --- |
| 审批时刻 | 2026-12-05 19:30 +08:00 |
| `intel_alerts.entry_date`（审批日） | 2026-12-05 |
| `intel_alerts.digest_date`（投递日） | 2026-12-06 |
| `intel_alerts.scheduled_at` | 2026-12-06 09:00 +08:00 |
| `intel_alert_items.approved_date` | 2026-12-05 |
| 正文首行 | 【情报简报】2026-12-06 高相关度政策提醒（审批日 2026-12-05，共 1 条，其中紧急 0 条） |
| 12-05 20:00 dispatch | `delivered=0, not_due=1` |
| 12-06 08:59 dispatch | `delivered=0, not_due=1` |
| 12-06 09:00 dispatch | `delivered=1`，`status=sent` |

- 说明：`entry_date` 是**审批日**，也是汇总的合并与去重键；`digest_date`/`scheduled_at` 只是投递日与投递时刻。
  18:00 之后审批时两者相差一天是设计语义，不是日期错位；也正因键是审批日，12-06 早上新审批的条目
  不会并进这条 12-05 的汇总（见 AC3b）。
- 证据：`tests/test_ac3_schedule.py`（4 个用例：次日计划、跨日投递、17:59/18:00 边界、未发送不可置已读）；
- 实测：4 passed。

### AC3b 跨审批日不合并：19:30 的提醒不会被次日早上的条目提前发走

这是唯一键用审批日后新增的回归用例（`tests/test_ac3b_cross_day_split.py`）：

- 输入：2026-12-05 19:30 审批 1 条（`score=95`）→ 12-06 08:00 再审批 1 条（`score=96`），同一位会员经理；
- 操作：`python -m pytest tests/test_ac3b_cross_day_split.py -q`，并按 08:00、09:00 两个时刻各 dispatch 一次；
- 实测事实链：

| 观测点 | 实测值 |
| --- | --- |
| 提醒条数 | 2（`entry_date` 分别为 2026-12-05、2026-12-06） |
| 08:00 审批返回 | `created_alerts=1`（新建，不并入 19:30 那条） |
| 19:30 那条 `digest_date` / `scheduled_at` | 2026-12-06 / 2026-12-06 09:00 +08:00（未被改动） |
| 08:00 那条 `scheduled_at` | 2026-12-06 08:00 +08:00（立即） |
| 12-06 08:00 dispatch | `delivered=1, not_due=1`（只发 08:00 那条） |
| 12-06 08:00 时 19:30 那条状态 | `pending` |
| 12-06 09:00 dispatch | `delivered=1`，19:30 那条 `status=sent` |

- 断言片段（仓库内真实代码）：

```python
    alerts = sorted(env.alerts(), key=lambda alert: alert.entry_date)
    assert [alert.entry_date for alert in alerts] == [date(2026, 12, 5), date(2026, 12, 6)]
    assert alerts[0].scheduled_at.replace(tzinfo=timezone.utc).astimezone(TZ) == at(9, 0, day=6)
    at_eight = env.dispatch()
    assert at_eight.delivered == 1 and at_eight.not_due == 1
    assert sorted(env.alerts(), key=lambda alert: alert.entry_date)[0].status == "pending"
```

- 证据：`tests/test_ac3b_cross_day_split.py`（2 个用例：跨日拆分、次日早上追加只并入 12-06 那条）；
- 实测：2 passed；`docs/checks/ac-checks.log` 中 AC3b 一行逐字同上。
### AC4 提醒接收人只有员工账号，不含会员账号

- 输入：同一条目同时匹配会员经理甲（`account_type=employee`）与一位会员账号（`account_type=member`，`score=99`）；
- 操作：`python -m pytest tests/test_ac4_recipients.py -q`；
- 预期：只生成 1 条提醒（归属会员经理甲），`non_employee_skipped=1`，`notification_outbox` 收件人全部为 employee，会员账号访问工作台 403；
- 证据：`tests/test_ac4_recipients.py`（4 个用例）；
- 实测：4 passed。

### 安全专测（网关签名、通知 HTTPS）

```bash
python -m pytest tests/test_security_gateway.py tests/test_security_notify.py -q
```

- 网关：无签名 401、错签名 401、用别人的身份签名 401、时间戳超窗（-601 秒）401、正确签名 200、未配置密钥时演示放行 200；
- 通知：`http://` 端点构造即抛 `ValueError`；`https://` 端点通过；`https` 302 跳 `http` 被拒；
  显式 `INTEL_ALLOW_INSECURE_NOTIFY=1` 时才放行 http 并正常落发件箱；
- 实测：10 passed（6 + 4）。

### 并发与一致性（唯一键 + 行锁 + SAVEPOINT 降级 + SKIP LOCKED）

```bash
python -m pytest tests/test_concurrency_guard.py -q
```

四层保护与对应断言（4 passed）：

| 层 | 实现 | 用例与断言 |
| --- | --- | --- |
| 1 数据库唯一键 | `intel_alerts` 唯一 `(org_id, manager_id, entry_date)` | 两个同键插入后表里只有 1 行 |
| 2 行锁 | `with_row_lock()` 只在 PostgreSQL 方言下加 `FOR UPDATE` | `"FOR UPDATE" in sql`，SQLite 下 `not in` |
| 3 撞键降级 | `_insert_alert` 在 `session.begin_nested()` 里插入，`except IntegrityError: return None`，调用方重新加锁读取并合并 | `_insert_alert` 返回 `None`、`get_or_create_alert` 返回 `created=False` 且 `alert.id` 与先建方相同 |
| 4 投递去重 | `dispatch_due_alerts` 用 `FOR UPDATE SKIP LOCKED` 取待发，同事务置 `sent` | 两次 tick：第一次 `delivered=2`，第二次 `scanned=0`，`notifier.calls` 共 2 次 |

关键实现（`app/services/alerting.py`）：

```python
    if _dialect_name(session) == "postgresql":
        return stmt.with_for_update(skip_locked=skip_locked)
    return stmt  # SQLite 不支持 FOR UPDATE，退化为普通查询，由唯一键兜底
```

```python
    created = _insert_alert(session, org_id, site_id, manager, scheduled_at, digest_date, entry_date)
    if created is not None:
        return created, True
    # 并发对手已提交同键汇总：重新加锁读取，退化为合并而不是 500
    stmt = with_row_lock(build_alert_select(org_id, manager.id, entry_date), session)
    alert = session.scalars(stmt).first()
```

### 生产环境启动校验（禁止回落到内存桩）

```bash
python -m pytest tests/test_production_guard.py -q
```

- `INTEL_ENV=production`（或 `APP_ENV=production`）且 `INTEL_NOTIFY_ENDPOINT` 为空时，`create_app()` 抛
  `RuntimeError: 生产环境必须配置 INTEL_NOTIFY_ENDPOINT，禁止使用内存桩`，服务直接拒绝启动；
- 生产 + `https://` 端点：`app.state.notifier` 是 `HttpInAppNotifier`；开发环境无端点：仍是 `StubInAppNotifier`；
- 实测：4 passed。

### 发件箱持久化与重试

```bash
python -m pytest tests/test_outbox_durability.py -q
python scripts/retry_outbox.py    # 补发 pending / failed 记录
```

- 两条投递路径都先写 `notification_outbox`（`status=pending`、`attempts=1`）再发送；成功后 `status=sent`、
  写 `delivered_at` 与 `message_ref`，失败则 `status=failed`、`last_error` 记错误摘要、`attempts+1`；
- 投递异常时提醒保持 `pending`，`dispatch` 返回 `failed=1`，下一轮 tick 或重试脚本会补发，不会静默丢提醒；
- 实测：3 passed（桩写 sent 行、HTTP 失败置 failed 后重试成功、dispatch 失败保留 pending 并在下一轮成功）。

### 接口层复现（不监听端口，直接走 ASGI）

```bash
python scripts/api_smoke.py
```

实测要点（`docs/checks/api-smoke.log`）：建 3 条条目 → 逐条审批（第 2、3 次返回 `merged_items=1`）→
`dispatch.delivered=1` → 会员经理 `GET /api/intel/alerts?status=sent` 返回 `total=1,item_count=3,urgent_count=1`、
`entry_date=2026-12-05`、`digest_date=2026-12-05`、明细 `approved_date=2026-12-05` → 标记已读 `status=read` →
再审批第 4 条：`merged_items=1`，`status=pending`、`revision=2`、`item_count=4`，再次 dispatch `delivered=1`，
通知记录 2 条且指向同一提醒 → 会员经理丙：12-05 19:30 审批（`created_alerts=1`）、12-06 08:00 再审批
（`created_alerts=1`，新建而不是并入）→ `status=all` 返回 `total=2`、`entry_date=[2026-12-05, 2026-12-06]`、
两条 `digest_date` 均为 2026-12-06 → 08:00 dispatch `delivered=1, not_due=1`，12-05 那条仍 `pending` → 
09:00 dispatch `delivered=1`，两条都 `sent`；通知记录中 12-05 那条只有 1 条、12-06 那条 1 条 → 另一个经理
`total=0` → 会员账号访问 403。

### 迁移复现（升级 + 回滚）

```bash
INTEL_DATABASE_URL=sqlite+pysqlite:///./var/migration-check.db python -m alembic upgrade head
python -m alembic current
INTEL_DATABASE_URL=sqlite+pysqlite:///./var/migration-check.db python -m alembic downgrade -1
python -m alembic current
```

实测：`Running upgrade  -> 0001_init`、`0001_init -> 0002_entry_date`、`0002_entry_date -> 0003_entry_key`、
`0003_entry_key -> 0004_outbox_status`，`current` 为 `0004_outbox_status (head)`；
一次回滚打印 `Running downgrade 0004_outbox_status -> 0003_entry_key`，`current` 变回 `0003_entry_key`，
两条命令退出码均为 0。日志：`docs/checks/alembic-upgrade.log`、`docs/checks/alembic-downgrade.log`。

0002 把 `entry_date` 回填为 `digest_date`、把 `approved_date` 回填为所属汇总的 `entry_date`，再收紧为非空并建索引；
0003 把唯一键从 `(org_id, manager_id, digest_date)` 换成 `(org_id, manager_id, entry_date)`（SQLite 用
`batch_alter_table(recreate="always")` 重建表，PG 上是普通的 drop/add constraint）。历史数据升级后同样可追溯
（升级前的存量行缺少真实审批时刻时只能按投递日近似，见第 11 节）。0004 给 `notification_outbox` 加
`status`/`attempts`/`last_error` 三列（历史行按 `sent`/`1`/空回填）并建 `status` 索引，回滚即删列删索引。

## 8. 对接点（依赖桩说明）

本单依赖为「无」，以下外部能力用接口桩或最小投影先行，正式联调按下表替换：

| 对接点 | 现状 | 正式接入方式 |
| --- | --- | --- |
| 登录身份 | 读 `X-Staff-Id` + `X-Staff-Signature` + `X-Gateway-Timestamp` | **生产必须配置 `INTEL_GATEWAY_SECRET`**，由平台统一登录网关按 `HMAC-SHA256(secret, staff_id + 换行 + timestamp)` 签发；未配置密钥时本服务只做本地演示放行，不能上生产 |
| 员工站内通知 | `StubInAppNotifier`：只写 `notification_outbox`，**仅用于测试与本地演示**（计数在进程内存，重启即丢，也不能补发） | 生产必须配置 `INTEL_NOTIFY_ENDPOINT`（必须 `https://`）切成 `HttpInAppNotifier`，否则 `INTEL_ENV=production` 时启动即报错；POST `{"recipient_id","type":"intel_alert","title","body","deep_link","alert_id"}`，返回 `{"message_id"}`；适配器只允许 HTTPS 且拒绝跳转到明文 |
| 账号与会员主数据 | `staff` 表是最小投影（`role`、`account_type`） | 由平台账号中心同步，`account_type` 区分 employee/member |
| 情报条目与匹配分 | 本服务消费 `intel_items` / `intel_matches` | 上游采集与打分工单写入同库同表；本服务只读匹配分与状态 |
| 定时投递 | `POST /api/intel/dispatch` 或 `scripts/dispatch_tick.py` | 平台调度器每分钟触发；也可换成 crontab 每分钟执行脚本 |
| Redis | 未使用 | 需要多实例并发投递时，用 Redis 做 `dispatch` 的分布式锁（当前靠唯一键与状态机保证幂等） |

## 9. 数据表与关键约束

| 表 | 作用 | 关键约束 |
| --- | --- | --- |
| `staff` | 员工与会员账号投影 | `account_type` 决定能否接收提醒 |
| `intel_items` | 情报条目 | 软删除 `deleted_at`；`approved_at` 是审批真实时刻 |
| `intel_matches` | 条目 × 经理匹配分与状态 | 唯一 `(org_id, intel_item_id, manager_id)` |
| `intel_alerts` | 汇总提醒 | 唯一 `(org_id, manager_id, entry_date)`（审批日是合并键）；`entry_date`（审批日）与 `digest_date`（投递日）均有索引 |
| `intel_alert_items` | 提醒明细（含紧急标记） | 唯一 `(org_id, manager_id, intel_item_id)` 去重落库；`approved_date` 非空 + 索引 |
| `notification_outbox` | 站内通知投递台账 | 记录收件人账号类型与 `alert_id`；`status`（pending/sent/failed）+ `attempts` + `last_error` 支撑重试，同一条提醒二次投递会新增一行 |

所有业务表含 `id(UUID)`、`org_id`、`site_id`、`created_at`、`created_by`、`updated_at`、`deleted_at`；
本单无金额字段，若后续扩展计费一律以整数分存储。

## 10. 测试与证据文件

| 文件 | 内容 |
| --- | --- |
| `docs/checks/pytest.log` | `python -m pytest -q` 的输出（43 个通过点，退出码 0） |
| `docs/checks/pytest-verbose.log` | 逐用例名称与末行 `43 passed`，便于对照 AC |
| `docs/checks/ac-checks.log` | 6 条验收判据的期望值与实测值 |
| `docs/checks/api-smoke.log` | 接口层端到端输出（含已读后补发、跨审批日拆分） |
| `docs/checks/alembic-upgrade.log` | 迁移升级输出（0001 → 0002 → 0003 → 0004） |
| `docs/checks/alembic-downgrade.log` | 迁移回滚输出（0004 → 0003） |

日志为命令的原始输出（首行命令、次行退出码），唯一改动是把本机绝对路径替换成 `<repo>`，其余未修饰。

## 11. 已知限制

- 业务时区为全局配置（默认 Asia/Shanghai）；若未来按经理所在时区分组，需要把时区放进 `staff` 并改写 `plan_schedule`。
- 汇总是「一条记录 + 版本号」模型；已读后再追加新条目会把该条重置为待发并立即重新投递，不会另起第二条，
  因此工作台看到的是当天最新合并结果，历史版本只保留 `revision` 计数（如需逐版快照，可加明细表归档）。
- 合并键是审批日：同一经理同一天内 18:00 前后各审批一条时仍是同一条汇总，投递时刻按较晚的顺延计划算，
  即整条汇总次日 09:00 发出（当天即时那条也一起延后），避免同一审批日被拆成两条；跨审批日则一定拆成两条。
  每条条目的准确审批日以 `intel_alert_items.approved_date` 为准。
- 历史数据升级（0002 迁移）时若缺少真实审批时刻，`entry_date` 退回 `digest_date`、`approved_date` 退回汇总的 `entry_date`，
  仅对升级前的存量行近似；升级后新写入的行都取真实 `approved_at`。
- 紧急判定按日历天数差（`deadline - digest_date`），不含具体时分；已过期条目仍标记紧急并展示。
- 并发保护在 PostgreSQL 上靠 `FOR UPDATE` / `FOR UPDATE SKIP LOCKED` 与唯一键；SQLite（单元测试与本地演示）
  不支持行锁，会退化为普通查询，只靠唯一键 + SAVEPOINT 降级合并兜底，因此本地并发测试验证的是降级路径而不是真实行锁。
  多实例部署建议再叠加 Redis 分布式锁（当前未引入 Redis，避免增加运行依赖）。
- 接口未实现分页（当前会员经理单日提醒量级小）；数据量增长后给 `GET /api/intel/alerts` 加 `limit/offset`。
- `INTEL_ALLOW_INSECURE_NOTIFY=1` 只用于本机演示；生产环境不要开启，且必须把 `INTEL_NOTIFY_ENDPOINT` 配成 `https://`。
- 重试器按 `attempts < INTEL 默认 3` 重试（`--max-attempts` 可调）；超过上限的记录保留 `failed` 状态与
  `last_error`，需要人工核查，不会无限重试。
- 内存桩的 `self.calls` 只用于测试断言，不代表持久化投递记录；生产判断是否送达一律看 `notification_outbox`。

## 12. 数据与保密

仓库内全部为虚构数据（示例企业、`example.test` 域名、`example.test` 邮箱），不含任何真实个人信息与企业信息；
不含客户名称；配置与密钥只从环境变量读取，仓库与日志中均无令牌。
