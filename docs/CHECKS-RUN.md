# 验证记录（订单 1889 · 学院课期状态自动推进）

本文件汇总可复跑的命令与实测输出位置；代码与测试本体全部在 `main`。所有测试用的表结构由真实 Alembic 迁移建出（`scripts/testdb.py`），不再使用 `create_all`。

## 一、依赖与运行环境

需要：Python 3.11+、SQLAlchemy 2、Alembic、pytest 8、freezegun、fakeredis，以及（真实环境）PostgreSQL 16 + Redis。

两种跑法：

```bash
pip install -r requirements-test.txt

# A. 真实 PostgreSQL 16 + 真实 Redis
export ACADEMY_TEST_DATABASE_URL='postgresql+psycopg://<user>:<password>@<host>:5432/<db>'
export ACADEMY_TEST_REDIS_URL='redis://:<password>@<host>:6379/5'
pytest tests -v           # 52 passed（docs/checks/pytest-postgres.log）

# B. 无服务离线（SQLite + fakeredis）
unset ACADEMY_TEST_DATABASE_URL ACADEMY_TEST_REDIS_URL
pytest tests -v           # 52 passed in 39.97s（docs/checks/pytest.log）
```

生产连接串只从环境变量读取：`ACADEMY_DATABASE_URL`、`ACADEMY_REDIS_URL`；本地单进程可用 `--lock memory` 绕过 Redis。

## 二、逐条复现步骤

### AC1 冻结四个时间点，课期依次进入四个状态

1. 命令：`pytest tests/test_ac1_state_progression.py -v`
2. 再看机器可读证据：`python scripts/evidence.py` 重新生成 `docs/checks/ac1-states.log`
3. 应看到（实测，schema 标注 PostgreSQL 16）：

```
2026-06-01T08:59:00+00:00,scheduled,0
2026-06-01T09:00:00+00:00,signup_open,1
2026-06-01T10:00:00+00:00,signup_closed,1
2026-06-01T11:00:00+00:00,in_progress,1
2026-06-01T12:00:00+00:00,finished,1
```

4. 证据文件：`docs/checks/ac1-states.log`。

### AC2 两个实例并发，同一课期只推进一次

1. 命令：`pytest tests/test_ac2_concurrent_tick.py -v`
2. 证据：`docs/checks/ac2-concurrency.log`（B 被锁挡住 → A 推进 1 次 → A 重试 0 次 → 台账 1 行）
3. 反向对照：`tests/test_reverse_control.py::test_control_unguarded_update_can_be_applied_twice` 证明去掉版本条件后两个写入者都会成功。

### AC3 结束 2 小时未签到变 absent，1 小时保持 enrolled

1. 命令：`pytest tests/test_ac3_absence.py -v`
2. 证据：`docs/checks/ac3-absence.log`
3. 应看到（实测）：1 小时两条报名都 enrolled、标记 0 条；2 小时 member-quiet 变 absent、member-present 仍 enrolled、标记 1 条。

### 500 分批

`pytest tests/test_batching_and_logging.py -v`；证据 `docs/checks/batch-cap.log`（620 条 → 第一轮 500、第二轮 120）。

### 迁移与约束（真实 Alembic 迁移建表）

1. 命令：`pytest tests/test_migrations.py -v`
2. 在真实 PG16 上生成迁移原始输出：`ACADEMY_TEST_DATABASE_URL=... python scripts/evidence_pg.py`
3. 证据：`docs/checks/pg16-migrations.log`（`PostgreSQL 16.16`；`alembic upgrade head` 建 7 张业务表 + `alembic_version`；台账 `UNIQUE(session_id, from_status, to_status)` 拒绝重复插入；`alembic downgrade -1` 后业务表全部消失）。

## 三、实测数字

| 项 | 实测值 |
| --- | --- |
| 测试文件 | 9 个 |
| 用例 | 52 个 |
| 离线结果 | 52 passed in 39.97s（`docs/checks/pytest.log`） |
| PostgreSQL 16 + 真实 Redis | 52 passed in 391.81s（`docs/checks/pytest-postgres.log`） |
| AC1 迁移行数 | 4 行，顺序 scheduled → signup_open → signup_closed → in_progress → finished |
| AC2 并发推进 | 1 次；被锁实例 0 次 |
| AC3 缺席 | 1h 0 条；2h 1 条 |
| Alembic | 7 张业务表 + alembic_version；downgrade -1 全清 |
