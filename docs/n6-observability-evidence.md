# N6 运行可观测性与故障诊断基线证据

```text
N6_METRICS_CONTRACT = PASS
N6_CORRELATION_ID = PASS
N6_LOG_REDACTION = PASS
N6_FAILURE_DIAGNOSTICS = PASS
N6_COMPOSE_OBSERVABILITY_SMOKE = PASS
N6_N1_N5_REGRESSION = PASS
N6_FULL_ACCEPTANCE = PENDING_CHATGPT_REVIEW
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

## 回归门禁

- `ruff check backend worker fixtures e2e`：PASS。
- `mypy backend/app worker/app`：PASS。
- `python -m compileall -q backend worker fixtures e2e`：PASS。
- `python -m pytest backend/tests worker/tests fixtures -q`：PASS。
- `python -m pytest backend/tests/test_n6_observability.py -q`：4 passed。
- `npm --prefix frontend run build`：PASS，包含 `/diagnostics` 页面。
- `docker compose config --quiet`：PASS。
- `docker compose build`：PASS。

## 后续验收

Prometheus 当前只负责本地采集与规则评估，不接入 Grafana、Alertmanager、短信、邮件、Slack 或外部告警平台。N6 完成 ChatGPT 复核后，项目整体继续进入下一独立节点；N1–N5 的 API、Worker、计划、CI、变量/Secret 和前端回归协议未被重建或修改。
