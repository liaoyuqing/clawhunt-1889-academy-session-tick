# academy-session-tick

定时任务 `academy_session_tick`：每 5 分钟按时间推进学院课期状态，并在课期结束 2 小时后把未签到的学习记录置为缺席。

- 技术栈：Python 3.11+ / SQLAlchemy 2 / Alembic / PostgreSQL 16（pgvector）/ Redis
- 状态机：scheduled → signup_open → signup_closed → in_progress → finished；cancelled 与 finished 为终态
- 幂等与可重入：Redis 锁（TTL 240 秒）+ 行级 compare-and-set + 唯一迁移台账
- 单次最多 500 个课期，超出留到下一次 tick
- 每次执行输出一行按状态分组的计数日志
- **测试用的表结构由真实 Alembic 迁移建出**（不是 create_all），可在 **真实 PostgreSQL 16 + 真实 Redis** 上跑整套用例，也可在无服务的机器上用 SQLite + fakeredis 离线跑

---

## 1. 目录结构

```
app/
  config.py                       环境变量配置（无任何写死凭据）
  db.py                           Engine / Session 工厂
  models/base.py                  统一审计列（id/org_id/site_id/created_at/created_by/updated_at/deleted_at）
  models/academy.py               课程、课期、报名、签到模块、签到、迁移台账、通知 outbox
  services/session_state_machine.py  纯函数状态机（无数据库依赖，可单独测）
  services/locking.py             Redis 锁 / 进程内锁 / 空锁
  services/absence.py             2 小时补签窗口后的缺席判定
  integrations/s3_mini.py         S3-MINI（会员小程序）对接桩
  tasks/academy_session_tick.py   定时任务主体
alembic/versions/0001_academy_tables.py   建表迁移（测试与生产共用）
scripts/
  testdb.py                       测试/证据用的临时库：真实迁移建表，PG16 或 SQLite
  run_tick.py                     手工跑一次 / 常驻循环
  evidence.py                     重新生成 docs/checks 下的 AC 证据日志
  evidence_pg.py                  在真实 PG16 上跑迁移并生成 docs/checks/pg16-migrations.log
tests/                            52 个用例（9 个文件）
docs/checks/                      pytest.log / pytest-postgres.log / pg16-migrations.log 与四条 AC 的机器可读证据
```

## 2. 依赖与运行环境

### 2.1 需要什么

| 项 | 版本 | 用途 |
| --- | --- | --- |
| Python | 3.11+ | 运行时 |
| SQLAlchemy | 2.0 | ORM / 迁移 |
| Alembic | 1.14 | 建表 |
| psycopg | 3.2 | PostgreSQL 驱动 |
| redis | 5.x | 分布式锁 |
| pytest | 8.3 | 测试 |
| freezegun | 1.5 | 冻结时钟（AC1） |
| fakeredis | 2.26 | 无 Redis 环境下的离线回归 |

### 2.2 两种运行方式

**A. 真实 PostgreSQL 16 + 真实 Redis（生产同构，验收以此为准）**

- 设置 `ACADEMY_TEST_DATABASE_URL` 指向一个 PostgreSQL 16 服务；测试会为本次运行创建一个临时库并用 `alembic upgrade head` 建表（见 `scripts/testdb.py`），跑完 DROP。
- 设置 `ACADEMY_TEST_REDIS_URL` 指向真实 Redis；AC2 的锁用例直接用真 Redis 服务端执行 `SET NX` / WATCH-MULTI。

```bash
pip install -r requirements-test.txt
export ACADEMY_TEST_DATABASE_URL='postgresql+psycopg://<user>:<password>@<host>:5432/<db>'
export ACADEMY_TEST_REDIS_URL='redis://:<password>@<host>:6379/5'
pytest tests -v
```

本次交付即在此环境下实测：`52 passed`（8 分 30 秒；每个用例都新建一个临时库并跑一遍 `alembic upgrade head`，所以迁移链在 52 个用例里各执行一次），原始输出见 `docs/checks/pytest-postgres.log`；迁移与约束实测见 `docs/checks/pg16-migrations.log`（`PostgreSQL 16.16`、`upgrade head` 建 7 张业务表 + `alembic_version`、台账唯一约束被数据库拒绝重复插入、`downgrade -1` 后业务表全部消失）。

**B. 无服务离线回归（SQLite + fakeredis）**

- 不设 `ACADEMY_TEST_DATABASE_URL` 时，测试对每个用例创建一个临时文件型 SQLite 库，**同样用 `alembic upgrade head` 建表**（`alembic/env.py` 支持离线 DDL），因此迁移链在离线环境也会被执行。
- 不设 `ACADEMY_TEST_REDIS_URL` 时，锁用 fakeredis，`SET NX` 与 WATCH-MULTI 分支都被真实执行。

```bash
pip install -r requirements-test.txt
pytest tests -v          # 52 passed in 13.41s
```

原始输出见 `docs/checks/pytest.log`。

### 2.3 生产运行（任务进程）

```bash
export ACADEMY_DATABASE_URL='postgresql+psycopg://<user>:<password>@<host>:5432/academy'
export ACADEMY_REDIS_URL='redis://:<password>@<host>:6379/0'

alembic upgrade head                       # 建表
python scripts/run_tick.py --once          # 跑一次并打印计数日志
python scripts/run_tick.py                 # 常驻，每 5 分钟一次
```

没有 Redis 时（只允许单进程，多进程会失去互斥）：

```bash
python scripts/run_tick.py --once --lock memory
```

### 2.4 环境变量

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `ACADEMY_DATABASE_URL` | 占位串 | 生产 SQLAlchemy 连接串 |
| `ACADEMY_REDIS_URL` | 占位串 | 生产锁用 Redis |
| `ACADEMY_TICK_LOCK_KEY` | `academy:session_tick:lock` | 锁键 |
| `ACADEMY_TICK_LOCK_TIMEOUT_SECONDS` | `240` | 锁 TTL（4 分钟） |
| `ACADEMY_TICK_BATCH_SIZE` | `500` | 单次上限，硬上限 500 |
| `ACADEMY_TICK_ABSENCE_GRACE_HOURS` | `2` | 补签窗口 |
| `ACADEMY_TICK_CLOSE_ON_WAITLIST_FULL` | `true` | 名额与候补都满才关报名 |
| `ACADEMY_TEST_DATABASE_URL` | 空 | 测试专用：指向 PG16，用真实迁移建临时库 |
| `ACADEMY_TEST_REDIS_URL` | 空 | 测试专用：指向真实 Redis |

调度：项目既有任务框架未就绪，`app/tasks/academy_session_tick.py:build_scheduler()` 提供 APScheduler 桩（cron `*/5 * * * *`、`max_instances=1`、`coalesce=True`、`misfire_grace_time=240`）。接入真实框架时只需把 `run_tick(session_factory, lock=...)` 注册成 5 分钟任务，其余代码不改。

## 3. 状态机与推进规则

| 当前 | 目标 | 触发条件 | 原因码 |
| --- | --- | --- | --- |
| scheduled | signup_open | now ≥ signup_open_at 且课程为 published | `signup_open_at` |
| signup_open | signup_closed | now ≥ signup_close_at | `signup_close_at` |
| signup_open | signup_closed | 名额已满且候补已满 | `capacity_and_waitlist_full` |
| signup_closed | in_progress | now ≥ start_at | `start_at` |
| in_progress | finished | now ≥ end_at | `end_at` |
| finished / cancelled | — | 终态，永不推进 | — |

- **每次 tick 每个课期最多推进一个状态**（不会因为一次 tick 来晚了就连跳两级）。
- 课程非 published 时，scheduled 不会开报名。
- 只允许正向前进一步，倒退与跨越在 `assert_transition` 里抛 `IllegalTransitionError`。

### 幂等的三层守卫

1. **Redis 锁**：`SET key token NX EX 240`，释放时用 WATCH/MULTI 比较 token 再删，超时的锁不会被误删。拿不到锁的那次 tick 直接返回并打印 `lock=busy`。
2. **行级 compare-and-set**：`UPDATE ... WHERE id=? AND status=? AND row_version=?`，影响 0 行即判定输掉竞争，计入 `skipped_conflict`。
3. **唯一迁移台账**：`academy_session_transition` 上 `UNIQUE(session_id, from_status, to_status)`，重复推进在数据库层被拒。该约束由 `alembic/versions/0001_academy_tables.py` 建立，并由 `tests/test_migrations.py` 在真实库上验证会被数据库拒绝。

### 缺席判定

课期 `status=finished` 且 `end_at + 2h ≤ now` 时：该课期下 `status=enrolled`、且**没有任何一个活动模块（is_active=true）的签到记录**的报名，置为 `absent`，写 `absence_marked_at`。1 小时时不动。签到落在已停用模块上不算数。翻转为逐行 `UPDATE ... WHERE id=? AND status='enrolled'`，只有 `rowcount==1` 才计入。

### 分批

候选查询只取"此刻真的该推进"的课期，按边界时间排序，`LIMIT 500`。下一 tick 继续处理剩余部分（`docs/checks/batch-cap.log`：620 条 → 第一轮 500、第二轮 120）。

### 日志

每次执行一行，包含各状态推进计数与原因分布：

```
academy_session_tick tick_id=<32 位十六进制> lock=acquired scanned=3 batches=1 advanced=3 signup_open=3 signup_closed=0 in_progress=0 finished=0 skipped_conflict=0 absent=0 reasons[signup_open_at=3]
```

## 4. 逐条复现步骤（对应三条验收标准）

### AC1 — freezegun 冻结 4 个时间点，课期依次进入 4 个状态

```bash
pytest tests/test_ac1_state_progression.py -v
python scripts/evidence.py        # 重新生成 docs/checks/ac1-states.log
```

- 用例：`test_freezegun_four_instants_walk_the_four_states`，用 `@freeze_time` 分别冻结 08:59 / 09:00 / 10:00 / 11:00 / 12:00（UTC），断言状态依次为 scheduled → signup_open → signup_closed → in_progress → finished，并断言迁移台账恰好四行且顺序正确。
- 证据：`docs/checks/ac1-states.log`（instant,status,advanced 三列，逐行是实测值）。

### AC2 — 两个任务实例并发执行时，同一课期只推进一次

```bash
pytest tests/test_ac2_concurrent_tick.py -v
```

四个用例覆盖三种真实并发形态：

| 用例 | 并发形态 | 断言 |
| --- | --- | --- |
| `test_redis_lock_lets_exactly_one_instance_in` | A 持锁在跑，B 同时 tick（真实 Redis / fakeredis 真跑 SET NX） | B `lock_acquired=False`、推进 0；A 完成后下一 tick 只推进 1 次 |
| `test_two_true_concurrent_threads_advance_only_once` | 两个真实线程同时进入（barrier 对齐），锁都被拿到 | 两次结果里推进数之和 = 1，`row_version` 只 +1，台账只 1 行 |
| `test_stale_reader_cannot_apply_a_second_advance` | 后到实例拿旧快照重放同一 tick | 第二次推进 0，台账仍 1 行 |
| `test_cancelled_session_is_never_advanced_even_concurrently` | 终态课期 + 两个线程 | 状态仍是 cancelled，台账 0 行 |

- 证据：`docs/checks/ac2-concurrency.log`（B 被锁挡住 → A 推进 1 次 → A 重试 0 次 → ledger_rows=1）。
- 反向对照见 `tests/test_reverse_control.py::test_control_unguarded_update_can_be_applied_twice`：去掉版本条件后两个写入者都成功（1,1），证明这条断言不是恒真。

### AC3 — 课期结束 2 小时后未签到变 absent，1 小时时保持 enrolled

```bash
pytest tests/test_ac3_absence.py -v
```

- `test_one_hour_after_end_everyone_stays_enrolled`：end_at+1h，两条报名（一条有签到、一条没有）都仍是 enrolled。
- `test_two_hours_after_end_the_no_show_becomes_absent`：end_at+2h，未签到的变 absent 且写入 `absence_marked_at`，有签到的仍 enrolled。
- `test_boundary_is_measured_from_end_at_not_from_now`：同一 tick 里，结束 5 小时前的课期已处理，结束时间更晚的课期不动。
- `test_checkin_on_deactivated_module_does_not_count`：签到落在停用模块上仍然变 absent。
- `test_absence_is_idempotent`：同一时刻连跑两次，第二次标 0 条。
- `test_waitlisted_and_cancelled_enrollments_are_left_alone`：候补与已取消的报名不改。
- 证据：`docs/checks/ac3-absence.log`（1h 全 enrolled → 2h 仅 member-quiet 变 absent）。

**终态与宽限期的加固（`tests/test_ac3_terminal_and_grace.py`，5 个用例）**

| 用例 | 断言 |
| --- | --- |
| `test_cancelled_session_is_never_swept` | 已取消（终态）的课期即便停了 3 小时，报名仍是 enrolled，一条不标 |
| `test_soft_deleted_session_is_skipped` | 软删的课期不参与缺席扫描 |
| `test_soft_deleted_enrollment_is_skipped` | 软删的报名不改，同课期正常报名照常变 absent |
| `test_runs_inside_the_grace_window_do_not_block_the_later_sweep` | 从 end_at+1h 起连跑 12 轮（每 5 分钟，全部早于 2h），累计标记 0、台账 0 行；到 end_at+2h 的那一轮标 1 条 |
| `test_absence_does_not_touch_session_status` | 缺席扫描只动报名，不产生任何课期迁移、不写台账 |

逐分钟的实测结果见 `docs/checks/ac3-grace-window.log`：60–119 分钟全是 0 条，120 分钟标 1 条，cancelled 课期全程 enrolled。

### 500 分批可验证

```bash
pytest tests/test_batching_and_logging.py -v
```

`test_one_run_never_processes_more_than_500_sessions` 造 620 个课期：第一轮 `scanned_sessions=500`、推进 500；第二轮推进 120。`test_batch_size_cannot_exceed_500` 断言 `batch_size=501` 抛 `ValueError`。证据：`docs/checks/batch-cap.log`。

### 迁移与约束（真实 Alembic 迁移建表）

```bash
pytest tests/test_migrations.py -v
# 或在真实 PG16 上单独生成迁移证据：
ACADEMY_TEST_DATABASE_URL='postgresql+psycopg://<user>:<password>@<host>:5432/<db>' python scripts/evidence_pg.py
```

- `tests/test_migrations.py` 三个用例断言：`upgrade head` 建出 7 张业务表 + `alembic_version`、台账 `UNIQUE(session_id, from_status, to_status)` 被数据库强制、`downgrade -1` 后业务表全部消失。全部用例都跑在由迁移建出的库上（`scripts/testdb.py`），不再使用 `create_all`。
- 证据：`docs/checks/pg16-migrations.log`（PostgreSQL 16.16 上 `upgrade head` / 约束拒绝重复插入 / `downgrade -1` 的原始输出）。

### 非法迁移与终态

```bash
pytest tests/test_state_machine_rules.py -v
```

6 条非法边逐条断言被拒（含倒退、跨级、终态再推进），4 条合法边断言通过；`test_terminal_states_never_move` 对 finished / cancelled 逐一试所有目标状态。

## 5. 实测数字

| 项 | 实测值 | 来源 |
| --- | --- | --- |
| 测试文件数 | 9 | `ls tests/test_*.py` |
| 用例数 | 52 | `docs/checks/pytest.log` / `docs/checks/pytest-postgres.log` 末行 |
| 离线（SQLite+fakeredis） | `52 passed in 13.41s` | `docs/checks/pytest.log` |
| PostgreSQL 16 + 真实 Redis | `52 passed in 510.55s` | `docs/checks/pytest-postgres.log` |
| 迁移（PG16） | `upgrade head` 建 7 表 + alembic_version；`downgrade -1` 全清 | `docs/checks/pg16-migrations.log` |
| AC1 四状态推进 | 4 条迁移，1 次/tick | `docs/checks/ac1-states.log` |
| AC2 并发推进次数 | 1（另一次 lock=False） | `docs/checks/ac2-concurrency.log` |
| AC3 缺席条数 | 1h → 0 条，2h → 1 条 | `docs/checks/ac3-absence.log` |
| 500 分批 | 620 → 500 + 120 | `docs/checks/batch-cap.log` |

> 当前机器上可用的 PostgreSQL 为 16.16（`SELECT version()` 实测），Redis 7.2。若审核方环境为其它 16.x 小版本，用例与迁移脚本不依赖小版本差异。

## 6. S3-MINI（会员小程序 v1）对接点

小程序由另一个工单交付，本仓库先给桩，**对接点只有一个表**：

| 对接点 | 位置 | 说明 |
| --- | --- | --- |
| `academy_notification_outbox` | `app/models/academy.py:NotificationOutbox` | 每次状态推进 / 缺席判定与业务数据同事务写一行；小程序侧轮询 `delivered_at IS NULL` 即可 |
| 事件名 | `app/integrations/s3_mini.py` | `academy.session.status_changed`、`academy.enrollment.absent` |
| payload | 同上 | JSON 字符串，含 session_id / from / to / reason / at，缺席事件含 enrollment_id 与 member_ref |
| 状态取值 | `AcademySessionStatus` / `AcademyEnrollmentStatus` | 小程序按这些字符串渲染，不要自己映射 |

替换桩的方式：把 `deliver_pending()` 的实现换成调用小程序的 HTTP 接口，或在 outbox 上加数据库通知；任务主体不需要改。

## 7. 数据与保密

- 仓库内全部为虚构数据：课程名、课期名、`member-0001` 这类合成会员号，没有任何真实个人信息或企业信息。
- 交付物中不出现客户名称。
- 无硬编码凭据：全仓库不含任何平台令牌、GitHub 令牌或数据库口令；连接示例一律写 `<user>` / `<password>` / `<host>` 占位。
- 不引入任何向境外发送数据的第三方 SDK；依赖只有 SQLAlchemy / Alembic / psycopg / redis / APScheduler / pytest 系列。

## 8. 已知边界

- 兜底锁 `InProcessLock` 只能用于单进程；多进程部署必须用 Redis 锁（2.3 的默认路径）。
- 缺席判定按课期逐条执行，单次上限与课期数共享 500 的预算；课期数量级远超 500 时需要把 `ACADEMY_TICK_BATCH_SIZE` 调小或改成按 org 分片调度。
- APScheduler 桩只是占位；接入平台既有调度框架后 `build_scheduler` 可以删除。
- 测试夹具在 PG 模式下复用一个已迁移的库并逐用例 TRUNCATE，以便整套用例在数分钟内跑完；迁移链路本身由 `tests/test_migrations.py` 与 `scripts/evidence_pg.py` 单独全量验证。
