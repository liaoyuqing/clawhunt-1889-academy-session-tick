# PR 说明（订单 1889）

本 PR 在 `main` 的交付提交之上补齐验证层与迁移级验证，**不改运行时代码**：

| 文件 | 作用 |
| --- | --- |
| `scripts/testdb.py` | 测试/证据用临时库：用真实 Alembic 迁移建表，PG16 或 SQLite 两种后端 |
| `tests/conftest.py` | 夹具改为「迁移建表」，并按环境变量自动切真实 PostgreSQL / Redis 或离线 SQLite / fakeredis |
| `tests/test_migrations.py` | 迁移级用例：upgrade head 建表、台账唯一约束被数据库强制、downgrade -1 全清 |
| `scripts/evidence_pg.py` | 在真实 PG16 上跑迁移并生成 `docs/checks/pg16-migrations.log` |
| `docs/CHECKS-RUN.md` / `docs/AC-EVIDENCE.md` | 逐条复现命令与实测数字（含 PG16 + 真实 Redis 的 `52 passed`） |

## 评审入口

1. 任务主体：`app/tasks/academy_session_tick.py`（`run_tick` 是唯一入口）
2. 状态机（纯函数）：`app/services/session_state_machine.py`
3. 幂等三层守卫：`app/services/locking.py`（Redis 锁）+ 行级 compare-and-set + `academy_session_transition` 的唯一约束
4. 缺席判定：`app/services/absence.py`
5. 小程序对接桩：`app/integrations/s3_mini.py`
6. 迁移：`alembic/versions/0001_academy_tables.py`（测试与生产共用同一迁移链）
7. 测试：`tests/test_ac1_state_progression.py`（AC1）、`tests/test_ac2_concurrent_tick.py`（AC2）、`tests/test_ac3_absence.py`（AC3）、`tests/test_batching_and_logging.py`（500 分批与日志）、`tests/test_migrations.py`（迁移）、`tests/test_state_machine_rules.py`（非法迁移）、`tests/test_reverse_control.py`（反向对照）

## 复跑

```bash
pip install -r requirements-test.txt

# 真实 PostgreSQL 16 + 真实 Redis
export ACADEMY_TEST_DATABASE_URL='postgresql+psycopg://<user>:<password>@<host>:5432/<db>'
export ACADEMY_TEST_REDIS_URL='redis://:<password>@<host>:6379/5'
pytest tests -v                 # 52 passed（docs/checks/pytest-postgres.log）
python scripts/evidence.py      # 各 AC 日志（schema 标注 PostgreSQL 16）
python scripts/evidence_pg.py   # docs/checks/pg16-migrations.log

# 无服务离线
unset ACADEMY_TEST_DATABASE_URL ACADEMY_TEST_REDIS_URL
pytest tests -v                 # 52 passed（docs/checks/pytest.log）
```

全部为虚构数据，仓库内无客户名称、无密钥、无境外第三方 SDK。
