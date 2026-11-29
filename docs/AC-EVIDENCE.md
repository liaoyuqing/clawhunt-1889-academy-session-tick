# 三条验收标准的证据索引（订单 1889）

本文件把每条验收标准映射到「测什么 / 用什么命令复跑 / 实测值来自哪个文件」，正文与 README 引用同一批文件，不做二次转述。所有测试用的表结构由真实 Alembic 迁移建出（`scripts/testdb.py`），不是 `create_all`。

| AC | 用例（测试文件::名称） | 断言要点 | 证据文件 | 实测值 |
| --- | --- | --- | --- | --- |
| 1 | `test_ac1_state_progression.py::test_freezegun_four_instants_walk_the_four_states` | 冻结 08:59/09:00/10:00/11:00/12:00，状态依次 scheduled → signup_open → signup_closed → in_progress → finished，台账恰好四行且顺序一致 | `docs/checks/ac1-states.log` | 5 行时序，advanced 逐行 0/1/1/1/1 |
| 1 附 | `test_scheduled_session_does_not_open_while_course_is_draft` | 课程 draft 时不开报名 | 同上 | signup_open=0，状态仍 scheduled |
| 1 附 | `test_signup_closes_when_seats_and_waitlist_are_both_full` | 名额与候补都满即关报名 | 同上 | 原因码 `capacity_and_waitlist_full` |
| 1 附 | `test_only_one_edge_per_tick_even_when_much_time_has_passed` | 一次 tick 只推进一个状态 | 同上 | 11:30 时仍是 signup_open |
| 2 | `test_ac2_concurrent_tick.py::test_redis_lock_lets_exactly_one_instance_in` | A 持锁在跑时 B 的 tick 不推进（真实 Redis / fakeredis 真跑 SET NX） | `docs/checks/ac2-concurrency.log` | B lock=False advanced=0 |
| 2 | `test_two_true_concurrent_threads_advance_only_once` | 两个真实线程同时进入，锁都拿到，仍只推进一次 | 同上 | 推进数之和=1，row_version=1，台账 1 行 |
| 2 | `test_stale_reader_cannot_apply_a_second_advance` | 旧快照重放不生效 | 同上 | 第二次 advanced=0 |
| 2 附 | `test_cancelled_session_is_never_advanced_even_concurrently` | 终态并发也不动 | 同上 | 状态 cancelled，台账 0 行 |
| 2 反向 | `test_reverse_control.py::test_control_unguarded_update_can_be_applied_twice` | 去掉版本条件后两个写入者都成功（1,1），证明 AC2 断言非常真 | 同上 | (1,1) |
| 3 | `test_ac3_absence.py::test_one_hour_after_end_everyone_stays_enrolled` | end_at+1h 全部仍 enrolled | `docs/checks/ac3-absence.log` | 1h 标记 0 条 |
| 3 | `test_two_hours_after_end_the_no_show_becomes_absent` | end_at+2h 未签到的变 absent，有签到的不变 | 同上 | 2h 标记 1 条，member-quiet=absent、member-present=enrolled |
| 3 附 | `test_boundary_is_measured_from_end_at_not_from_now` | 同一 tick 里结束更晚的课期不动 | 同上 | 早课期已处理，晚课期仍 enrolled |
| 3 附 | `test_checkin_on_deactivated_module_does_not_count` | 停用模块的签到不算数 | 同上 | 该报名变 absent |
| 3 附 | `test_absence_is_idempotent` | 同一时刻连跑两次只标一次 | 同上 | 第二次 0 条 |
| 3 附 | `test_waitlisted_and_cancelled_enrollments_are_left_alone` | 候补与已取消的报名不改 | 同上 | 状态保持 |
| 3 终态 | `test_ac3_terminal_and_grace.py::test_cancelled_session_is_never_swept` | 已取消的终态课期永不改报名 | `docs/checks/ac3-grace-window.log` | 全程 enrolled |
| 3 软删 | `test_soft_deleted_session_is_skipped` / `test_soft_deleted_enrollment_is_skipped` | 软删的课期与报名都不参与 | 同上 | 仅未删的那条变 absent |
| 3 宽限 | `test_runs_inside_the_grace_window_do_not_block_the_later_sweep` | 60–119 分钟连跑 12 轮不改任何东西，120 分钟那一轮标 1 条 | 同上 | 0…0,1 |
| 3 隔离 | `test_absence_does_not_touch_session_status` | 缺席扫描不产生课期迁移、不写台账 | 同上 | 台账 0 行 |
| 3 原子 | `test_ac3_absence_atomic.py`（4 个用例） | 翻转以 `status = enrolled` 为条件；已改走的行不覆盖、不计数；旧快照重放全部 0 行；有签到的报名不被触碰 | `docs/checks/ac3-atomic.log` | first 2 → replay 0 → final 全 absent |
| 分批 | `test_batching_and_logging.py::test_one_run_never_processes_more_than_500_sessions` | 单次最多 500，剩余下次继续 | `docs/checks/batch-cap.log` | 620 → 500 + 120 |
| 分批 附 | `test_batch_size_cannot_exceed_500` | 501 抛 ValueError | 同上 | 通过 |
| 日志 | `test_each_run_logs_per_status_counts` / `test_busy_lock_logs_and_does_nothing` | 每次输出各状态计数与原因分布；拿不到锁也留痕 | `docs/checks/pytest.log` | 断言通过 |
| 迁移 | `test_migrations.py`（3 个用例） | `upgrade head` 建 7 张业务表 + alembic_version；台账唯一约束被数据库强制；`downgrade -1` 后业务表全清 | `docs/checks/pg16-migrations.log` | PG16.16 上 up/约束/down 全部成立 |
| 非法迁移 | `test_state_machine_rules.py` 全文件（16 个用例） | 6 条非法边被拒、4 条合法边通过、终态对全部目标状态不可迁移 | `docs/checks/pytest.log` | 16 passed |

## 复跑

在真实 PostgreSQL 16 + 真实 Redis 上跑整套用例（本次交付的实测环境）：

```bash
pip install -r requirements-test.txt
export ACADEMY_TEST_DATABASE_URL='postgresql+psycopg://<user>:<password>@<host>:5432/<db>'
export ACADEMY_TEST_REDIS_URL='redis://:<password>@<host>:6379/5'
pytest tests -v                       # 52 passed（见 docs/checks/pytest-postgres.log）
python scripts/evidence.py            # 重新生成 docs/checks 下各 AC 日志（schema 标注 PostgreSQL 16）
python scripts/evidence_pg.py         # 生成 docs/checks/pg16-migrations.log
```

无服务的离线回归（SQLite + fakeredis，同样用真实迁移建表）：

```bash
unset ACADEMY_TEST_DATABASE_URL ACADEMY_TEST_REDIS_URL
pytest tests -v                       # 52 passed（见 docs/checks/pytest.log）
```

## 实测数字

| 项 | 值 |
| --- | --- |
| 测试文件 | 9 |
| 用例 | 52 |
| 离线结果 | `52 passed in 39.97s`（退出码 0，`docs/checks/pytest.log`） |
| PostgreSQL 16 + 真实 Redis | `52 passed in 391.81s`（退出码 0，`docs/checks/pytest-postgres.log`） |
| 迁移 | `docs/checks/pg16-migrations.log` |

全部为虚构数据；仓库内无客户名称、无密钥、无境外第三方 SDK。
