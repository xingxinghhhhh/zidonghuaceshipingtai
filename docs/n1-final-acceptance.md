# N1 全链路组合验收证据包

验收日期：2026-08-17  
项目：`D:\AI\enterprise-testops-platform`  
范围：声明式 `api-case-v1` 的私有化 Compose PoC；不包含 Web 自动化适配、移动端、性能测试、AI 生成用例、生产执行或外部系统集成。

## 结论

`N1_FULL_ACCEPTANCE = PASS`

本次验收使用独立 Compose 项目重建容器、网络和服务，保留命名卷以验证重启后的 PostgreSQL/MinIO 历史数据恢复。未使用真实客户数据、生产凭证或真实客户系统。

## 版本与运行环境

- Git 基线提交：`92837fcf27750768966091efe6c7797a1fcca93f`
- 并发幂等修复提交：`abfaf555f2d112f5bf8adf8367dd8324ec50fa06`
- Python：3.11.9
- Node：v22.22.3
- Docker Engine：29.7.2（客户端/服务端）
- Docker Compose：v5.4.0
- PostgreSQL：16-alpine，健康
- Redis：7-alpine，运行
- MinIO：`minio/minio:latest`，运行
- API：8000，Web：3000，Fixture：8010
- `GET /healthz`：`{"status":"ok"}`
- `GET /readyz`：`{"status":"ready","mode":"service"}`
- `GET /health`（Fixture）：`{"status":"ok"}`
- `alembic check`：`No new upgrade operations detected.`

## 场景结果

| 场景 | 结果 | 证据 |
| --- | --- | --- |
| 全新容器/网络启动 | PASS | `docker compose down` 后 `up --build -d`，7 个服务运行 |
| 正常 API 任务 | PASS | `passed`，Worker `celery-worker-1`，4 个 Artifact |
| 断言失败 | PASS | `failed / assertion_failed` |
| 环境不可达 | PASS | `infra_error / environment_error` |
| 请求超时 | PASS | `timeout / request_timeout` |
| Worker 失联回收 | PASS | `infra_error / worker_lost` |
| 取消 | PASS | `cancelled`，最终状态收敛 |
| 失败重跑 | PASS | 初次 `failed`，重跑仍正确失败，Attempt 数为 2，旧 Attempt 保留 |
| 并发幂等 | PASS | 8 个并发提交均 201，唯一 Run ID 数量为 1 |
| MinIO 故障 | PASS | API 503；Run `evidence_incomplete / artifact_write_failed` |
| Artifact 篡改 | PASS | 完整性校验返回 409 |
| 跨项目隔离 | PASS | 查询/下载返回 403 |
| Artifact 下载 | PASS | `result.json`、`request-response.json`、`junit.xml`、`execution.log` 全部 200，字节数与元数据一致 |
| API/Web/Worker 重启恢复 | PASS | 重启后历史 Run `passed`，4 个 Artifact、对象键、SHA-256、字节数均可读 |
| 审计 | PASS | 创建、运行、取消、重跑等操作可在项目审计记录中读取 |
| Docker 任务隔离 | PASS | UID 10001、无 socket、无挂载、非 privileged、PID 限制 64 |

## 门禁结果

- `python -m pytest`：40 passed；3 个既有 warning（FastAPI/Starlette 弃用提示与测试服务器断连 warning），无失败。
- `ruff check backend worker fixtures e2e`：PASS。
- `mypy backend worker fixtures`：41 个源文件，无问题。
- `python -m compileall backend worker fixtures e2e`：PASS。
- `npm --prefix frontend run build`：PASS；`/`、`/cases`、`/runs` 静态构建成功。
- `docker compose config --quiet`：PASS。
- 无残留 `com.enterprise.testops.task` 任务容器。

## 关键安全边界

- 只有受信任 Celery Worker 访问 Docker Socket；API、Web、Fixture、MinIO、PostgreSQL、Redis 和任务容器无 Socket。
- 任务镜像、命令、网络、用户、挂载、权限和资源参数由 Worker 固定，任务 payload 不能覆盖。
- 任务容器非 root、只读根文件系统、`no-new-privileges`、全量 capability drop、CPU/内存/PID/时间限制。
- 只允许访问 Compose Fixture 主机；不执行用户上传 Python、Shell 或其他脚本。
- MinIO Bucket 保持私有，Artifact 下载必须经过项目权限和 SHA-256/字节数校验。

## 本次回归修正

发现 PostgreSQL 高并发下唯一幂等键冲突会被 API 转成 500。已在 `backend/app/main.py` 增加 `IntegrityError` 回读已有 Run 的处理；修复后 8 路并发均返回 201 且只产生 1 个 Run。该修正已通过 Ruff、mypy、pytest、Compose API 镜像重建和真实并发 Smoke。

## 回滚

回滚到验收前基线：

```powershell
git revert <evidence-package-commit-sha>
git revert abfaf555f2d112f5bf8adf8367dd8324ec50fa06
```

当前仓库为独立 Git 项目，未修改 `D:\AI\AI agent`。
