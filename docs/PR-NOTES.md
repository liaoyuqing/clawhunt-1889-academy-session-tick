# PR 说明（订单 1889）

本 PR 不修改任何运行时代码，只在 `main` 的交付提交之上补两份审核索引：

| 文件 | 作用 |
| --- | --- |
| `docs/CHECKS-RUN.md` | 依赖与运行环境、三条验收标准的逐条复现命令、实测数字 |
| `docs/PR-NOTES.md` | 本文件：评审入口与文件地图 |

## 评审入口

1. 任务主体：`app/tasks/academy_session_tick.py`（`run_tick` 是唯一入口）
2. 状态机（纯函数）：`app/services/session_state_machine.py`
3. 幂等三层守卫：`app/services/locking.py`（Redis 锁）+ 行级 compare-and-set + `academy_session_transition` 的唯一约束
4. 缺席判定：`app/services/absence.py`
5. 小程序对接桩：`app/integrations/s3_mini.py`
6. 测试：`tests/test_ac1_state_progression.py`（AC1）、`tests/test_ac2_concurrent_tick.py`（AC2）、`tests/test_ac3_absence.py`（AC3）、`tests/test_batching_and_logging.py`（500 分批与日志）、`tests/test_state_machine_rules.py`（非法迁移）、`tests/test_reverse_control.py`（反向对照）

## 复跑

```bash
pip install -r requirements-test.txt
pytest tests -v
python scripts/evidence.py
```

全部为虚构数据，仓库内无客户名称、无密钥、无境外第三方 SDK。
