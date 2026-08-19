# N6 运行可观测性与故障诊断基线证据

```text
N6_METRICS_CONTRACT = PASS
N6_CORRELATION_ID = PASS
N6_LOG_REDACTION = PASS
N6_FAILURE_DIAGNOSTICS = PASS
N6_COMPOSE_OBSERVABILITY_SMOKE = PASS
N6_N1_N5_REGRESSION = PASS
N6_FULL_ACCEPTANCE = PENDING_FINAL_CHATGPT_REVIEW
```

## 范围

N6 为 API、Celery/Worker、计划执行和 Artifact 写入补充稳定的结构化事件、低基数 Prometheus 指标和项目管理员诊断接口。日志包含 `request_id`、资源关联 ID、Worker、任务 ID、状态和错误码等安全关联字段；不记录密码、Session、Authorization、Cookie、Secret 明文、请求体或响应体。

固定指标标签不包含 project/run/user/token/URL/Secret：

- API 请求：method、route、status、duration。
- Run/PlanRun 终态、执行耗时、错误码、Artifact 操作结果。
- Celery 队列深度、Worker online/offline/stale、陈旧回收。
- 登录结果和 CI 质量门禁结果。

项目管理员可访问：

- `GET /api/v1/projects/{project_id}/diagnostics/summary`
- `GET /api/v1/projects/{project_id}/diagnostics/failures`
- `GET /api/v1/runs/{run_id}/diagnostics`

这些接口复用既有项目隔离和审计读取权限；只读用户、测试人员和其他项目成员不能越权读取项目诊断。

## Compose Smoke

最终 `docker compose build` 通过，Compose 启动 PostgreSQL、Redis、MinIO、Fixture、API、Celery Worker、Web 和 Prometheus 共 8 个服务。验证结果：

```text
/healthz = 200
/metrics = 200
Prometheus /-/ready = 200
Prometheus query up{job="testops-api"} = 1
Fixture API run status = passed
Artifact count = 4
diagnostics queue_depth = 0
```

Worker 日志出现结构化 `run_finished` 事件，执行成功 Run 未依赖真实客户系统或生产凭证。

## ChatGPT 补充验收证据

根据内部 ChatGPT 复核要求，补充 Smoke `e2e/n6_observability_compose_smoke.py` 使用一次性合成 Secret 验证：

```text
secret_leak_scan = pass
diagnostics_admin = pass
diagnostics_tester_viewer = pass
diagnostics_cross_project = pass
run_existence_hidden = pass
prometheus_rules_loaded = pass
prometheus_query = success
artifacts_scanned = 4
protocol_files_unchanged = pass
```

扫描面包含 API/Worker Compose 日志、`/metrics`、Prometheus rules/query 响应、summary/failures/Run diagnostics 响应和四类 Artifact；均未发现合成 Secret 明文。诊断接口覆盖 platform admin、project admin、tester、viewer、自有项目、跨项目 summary/failures/Run diagnostics 及不存在 Run；跨项目 Run diagnostics 统一隐藏为 404。

规则校验：

```text
docker run --rm --entrypoint promtool -v infra/alerts.yml:/tmp/alerts.yml:ro prom/prometheus:v2.54.1 check rules /tmp/alerts.yml
SUCCESS: 4 rules found
Prometheus /api/v1/rules: testops-local-baseline loaded
```

N6 变更未修改 `worker/app/container_runtime.py`、`worker/app/task_runner.py`、`backend/app/redaction.py`，因此没有把 request ID 引入 `task-request-v2`，也没有改变已有 v1/v2 执行传输协议。

终态埋点只在实际终态迁移路径计数：重复回调会被终态/租约检查拦截；stale recovery、证据不完整和执行终态分别只计一次。

N1–N5 真实 Compose 回归结果：

```text
N2 auth/rbac/logout = pass
N3 CI token/failure matrix = pass
N4 plan/CI plan/serial/cancel/restart/artifacts = pass
N5 variables/secrets/api-case-v2/plan/CI/restart/artifacts = pass
N5 Playwright page E2E run 1 = 1 passed
N5 Playwright page E2E run 2 = 1 passed
```

## 回归门禁

- `ruff check backend worker fixtures e2e`：PASS。
- `mypy backend/app worker/app`：PASS。
- `python -m compileall -q backend worker fixtures e2e`：PASS。
- `python -m pytest backend/tests worker/tests fixtures -q`：PASS。
- `python e2e/n6_observability_compose_smoke.py`：PASS，动态泄漏扫描与 RBAC/Prometheus 证据通过。
- `docker run --rm --entrypoint promtool ... check rules ...`：PASS，4 rules found。
- `npm run e2e`：连续两次各 `1 passed`。
- N2/N3/N4/N5 Compose Smoke：全部 PASS，输出见本文件上方补充证据。
- `python -m pytest backend/tests/test_n6_observability.py -q`：4 passed。
- `npm --prefix frontend run build`：PASS，包含 `/diagnostics` 页面。
- `docker compose config --quiet`：PASS。
- `docker compose build`：PASS。

## 后续验收

Prometheus 当前只负责本地采集与规则评估，不接入 Grafana、Alertmanager、短信、邮件、Slack 或外部告警平台。以上补充证据已闭合实现与回归门禁，等待 ChatGPT 将 `N6_FULL_ACCEPTANCE` 从待复核状态正式改为 PASS；在此之前不进入 N7。N1–N5 的 API、Worker、计划、CI、变量/Secret 和前端回归协议未被重建或修改。
