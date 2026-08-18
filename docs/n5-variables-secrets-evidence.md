# N5 环境变量与安全凭证证据

```text
N5_VARIABLE_MODEL = PASS
N5_SECRET_ENCRYPTION = PASS
N5_SECRET_WRITE_ONLY = PASS
N5_API_CASE_V2_CONTRACT = PASS
N5_V1_BACKWARD_COMPATIBILITY = PASS
N5_VARIABLE_RESOLUTION = PASS
N5_SECRET_RUNTIME_INJECTION = PASS
N5_UNRESOLVED_REFERENCE_FAIL_CLOSED = PASS
N5_REDACTION_COMPLETE = PASS
N5_REDIS_NO_PLAINTEXT_SECRET = PASS
N5_RBAC = PASS
N5_CI_PLAN_RUN = PASS
N5_PLAN_RUN_COMPATIBILITY = PASS
N5_ARTIFACT_INTEGRITY = PASS
N5_PAGE_E2E = PASS
N5_SECRET_UI_NO_ECHO = PASS
N5_V2_BROWSER_RUN = PASS
N5_COMPOSE_SMOKE = PASS
N5_N1_N2_N3_N4_REGRESSION = PASS
N5_WORKER_LOCAL_SECRET_RESOLUTION = PASS
N5_TASK_REQUEST_V2_STDIN = PASS
N5_SECRET_NOT_IN_DOCKER_ENV = PASS
N5_SECRET_NOT_IN_DOCKER_INSPECT = PASS
N5_SECRET_NOT_IN_REDIS = PASS
N5_SECRET_NOT_IN_ARTIFACTS = PASS
N5_DYNAMIC_SECRET_REDACTION = PASS
N5_API_CASE_V1_REGRESSION = PASS
N5_FULL_ACCEPTANCE = PASS
```

## 范围

N5 新增结构化 EnvironmentVariable、AES-256-GCM 加密的 EnvironmentSecret、`api-case-v2` 和受限引用解析。普通变量可读，Secret 只返回元数据；密钥值只在 Worker 本地内存中解析，并通过 `task-request-v2` stdin 送入 Docker exec 进程。Secret 不进入任务环境变量、命令、标签、挂载、Celery/Redis 或 Artifact。

引用只允许完整值引用：`{{var.name}}` 或 `{{secret.name}}`，位置限定为 Header、Query 和 JSON body 标量值。缺失引用、解密失败、跨 Environment/Project 绑定均 fail-closed。

## 真实 Compose Smoke

脚本：`e2e/n5_variables_compose_smoke.py`

最终重建后的 PostgreSQL、Redis、MinIO、Celery、Docker Worker、Fixture 和 Web Compose 环境输出：

```text
{'variable_model': 'pass', 'secret_encryption': 'pass',
 'secret_write_only': 'pass', 'v2_run': 'passed',
 'stdin_inspect': 'pass', 'missing_reference': 'configuration_error',
 'user_plan': 'passed', 'ci_plan': 'passed', 'artifacts': 4,
 'restart_persistence': 'pass', 'no_residual_task_containers': 'pass'}
```

验证内容：

- Secret 写入响应、Secret 元数据、审计日志、PostgreSQL 密文、Redis 数据和四类 Artifact 均不包含明文 Secret。
- v2 POST `/echo` 通过 Header 和 JSON body 使用 Secret，Fixture 返回的单向摘要与原值匹配，响应中的可回显值已动态脱敏。
- Docker inspect 活动任务容器未发现明文 Secret；任务完成后没有残留任务容器。
- 缺失 Secret 引用最终为 `infra_error/configuration_error`，且 Fixture 没有收到请求。
- v1 健康检查、用户计划和 CI 计划均通过；API 重启后 Secret 元数据仍可读。

## 回归和构建门禁

- `pytest -q`：全量通过。
- `ruff check backend worker fixtures e2e`：PASS。
- `mypy backend/app worker/app`：21 source files，PASS。
- `python -m compileall -q backend worker fixtures e2e`：PASS。
- `npm --prefix frontend run build`：PASS。
- `npm --prefix frontend run e2e`：连续两次各 1 passed；覆盖登录、项目/环境、普通变量、Secret、api-case-v2、运行报告和 4 份证据。
- 空库重复 Alembic upgrade、`alembic check`：PASS；PostgreSQL Compose `alembic check`：PASS。
- `docker compose build api worker fixture web`：PASS。
- Compose 重建后 `/readyz`：`{"status":"ready","mode":"service"}`。
- 最终 N5 Compose Smoke：`v2_run=passed`、`missing_reference=configuration_error`、`user_plan=passed`、`ci_plan=passed`、`artifacts=4`、`restart_persistence=pass`、`no_residual_task_containers=pass`。
- N1/N2/N3/N4 回归由全量测试及最终 Compose Smoke 覆盖，未修改 v1、既有任务状态、计划执行和 CI 既有协议。

## 安全边界

Compose 中的 `SECRET_MASTER_KEY` 是本地 PoC 开发配置，生产部署必须改为外部 Secret 管理、轮换策略和独立密钥版本；N5 仍不包含生产凭证、真实客户系统或公有云多租户。
