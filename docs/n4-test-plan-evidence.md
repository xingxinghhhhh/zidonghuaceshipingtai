# N4 API 测试计划与版本固定批量执行证据

```text
N4_PLAN_MODEL = PASS
N4_PLAN_VERSION_IMMUTABLE = PASS
N4_PLAN_ITEM_VERSION_BINDING = PASS
N4_PLAN_SERIAL_EXECUTION = PASS
N4_PLAN_CHILD_RUN_INTEGRITY = PASS
N4_PLAN_GATE_AGGREGATION = PASS
N4_PLAN_CANCEL = PASS
N4_PLAN_IDEMPOTENCY = PASS
N4_PLAN_RESTART_RECOVERY = PASS
N4_PLAN_PROJECT_ISOLATION = PASS
N4_PLAN_RBAC = PASS
N4_PLAN_CI_TRIGGER = PASS
N4_PLAN_ARTIFACT_INTEGRITY = PASS
N4_PLAN_AUDIT = PASS
N4_N1_N2_N3_REGRESSION = PASS
N4_FULL_ACCEPTANCE = PASS
```

## 范围

N4 新增项目级 `TestPlan`、不可变 `TestPlanVersion`、有序 `PlanItem`、`PlanRun` 和 `PlanRunItem`。发布后的计划版本固定引用具体 `TestCaseVersion`；执行时固定 Environment，按 ordinal 串行创建子 `TestRun`，复用既有 Celery、Docker Task Container、四类 Artifact 和单 Run Quality Gate。

没有修改 `api-case-v1`、Worker Protocol、Docker Task 隔离参数、Artifact 对象键或 N3 单 Run Quality Gate 映射。

## API 与权限证据

- 项目管理员可创建计划、创建草稿版本、添加/删除条目和发布版本；空计划不能发布。
- 已发布版本添加条目返回 `409`，版本内容哈希记录在发布事件中。
- platform_admin/project_admin/tester 可执行已发布计划；viewer 可查询但不能修改或执行。
- CI Token 使用既有 `run:submit`/`run:read` scope，只能提交和读取所属项目的已发布计划。
- 跨项目计划、Environment 或 TestCaseVersion 返回 `403`；计划执行和子 Run 关系写入 AuditEvent。
- PlanRun 在项目范围使用幂等键；相同请求复用同一 PlanRun，不会重复创建子 Run。

## 真实 Compose Smoke

脚本：`e2e/n4_plan_compose_smoke.py`

在 PostgreSQL、Redis、MinIO、Celery、Docker Worker、Fixture 和 Web Compose 环境中执行，输出：

```text
{'plan_model': 'pass', 'immutable': 'pass', 'serial_children': 2,
 'user_gate': 'passed', 'ci_gate': 'passed',
 'assertion_failed': 'failed', 'timeout': 'failed',
 'environment': 'failed', 'evidence': 'failed',
 'cancel': 'cancelled', 'restart_recovery': 'passed',
 'artifacts_per_child': 4, 'no_residual_task_containers': 'pass'}
```

验证内容：

- 两个子 Run 通过真实 Redis/Celery/Docker Task Container 串行执行，创建顺序稳定、各自有四类 Artifact，父级 Gate 为 `passed/passed`。
- 断言失败、请求超时、Environment 不可达和 MinIO 故障分别使父级 fail-closed，Gate 原因分别为 `assertion_failed`、`timeout`、`infra_error`、`evidence_incomplete`。
- 取消有活动子 Run 的计划后，父级为 `cancelled`，待执行的第二条 PlanItem 仍为 `cancelled` 且没有创建子 Run。
- API 重启后计划继续执行并最终 `passed`；Worker、MinIO 恢复后 Compose 服务正常。
- Smoke 结束时没有 `com.enterprise.testops.task` 残留容器。

## 回归和构建门禁

- `pytest -q`：55 passed。
- `ruff check backend e2e`：PASS。
- `mypy backend/app`：15 source files，PASS。
- `python -m compileall -q backend e2e`：PASS。
- `npm --prefix frontend run build`：PASS，`/runs` 已支持 PlanRun 摘要、子 Run 入口和计划取消。
- OpenAPI YAML 解析：PASS，已补充 N4 Plan/PlanRun/CI PlanRun 路由。
- SQLite 空库重复 `alembic upgrade head`、`alembic check`：PASS。
- PostgreSQL Compose 重复 upgrade、`alembic check`：PASS。
- `docker compose config --quiet`、`/readyz`：PASS。
- N2 `auth_rbac_compose_smoke.py`：PASS。
- N3 `ci_compose_smoke.py`：PASS，原有 CI Token、真实失败矩阵和无残留容器保持通过。

## 交付边界

N4 不包含并行执行、自动重试、参数化、变量/凭证中心、定时调度、Webhook、GitLab/Jenkins/GitHub Actions 适配、Web/移动/性能测试或企业身份集成。
