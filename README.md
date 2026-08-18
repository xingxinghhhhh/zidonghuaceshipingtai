# Enterprise TestOps Platform

独立企业自动化测试平台。N1 只实现声明式 API 测试的最小闭环，不依赖其他项目、真实客户系统或生产凭证。

## N1

```text
项目 -> 环境 -> API 用例版本 -> Run -> Attempt -> Worker -> Artifact -> 报告
```

本地开发默认使用 SQLite、本地 artifact 目录和 inline executor，因此 Docker 不可用时也可以运行领域、API 和 Fixture 测试。Docker Compose 提供 PostgreSQL、Redis、MinIO、API、Worker、Fixture Target 和 Web 服务。

## 快速开始

```powershell
py -3.11 -m venv .venv
.\\.venv\\Scripts\\Activate.ps1
python -m pip install -e ".[dev]"
python -m pytest
python -m uvicorn backend.app.main:app --reload --port 8000
```

Docker 可用后：

```powershell
docker compose up --build -d
```

页面 E2E 需要 Compose 已启动，并使用本地 Playwright Chromium：

```powershell
npm --prefix frontend run e2e
```

Compose 的 API 会把 Run 投递到 `testops.api` Redis 队列，非 root Celery Worker 领取任务并写回 PostgreSQL；Worker 同时运行 Beat，每 5 秒回收停止心跳的租约。证据写入 MinIO 的 `testops-artifacts` bucket，数据库只保存对象键、哈希、大小和内容类型。共享本地 artifacts 卷仍保留为开发回退，且由镜像初始化为 Worker UID 可写。

异步运行验收：

```powershell
powershell -ExecutionPolicy Bypass -File .\e2e\celery_runtime_smoke.ps1
powershell -ExecutionPolicy Bypass -File .\e2e\celery_broker_failclosed_smoke.ps1
docker compose run --rm --no-deps worker python e2e/stale_recovery_smoke.py
powershell -ExecutionPolicy Bypass -File .\e2e\minio_runtime_smoke.ps1
docker compose run --rm --no-deps worker python e2e/minio_tamper_smoke.py
powershell -ExecutionPolicy Bypass -File .\e2e\minio_failure_smoke.ps1
docker compose run --rm --no-deps -v "${PWD}/e2e:/workspace/e2e" worker python e2e/docker_isolation_smoke.py
powershell -ExecutionPolicy Bypass -File .\e2e\docker_task_runtime_smoke.ps1
```

Compose 的 Celery Worker 是受信任的 Docker 编排进程，仅 Worker 可访问 Docker socket；每个 API 用例在短生命周期任务容器内执行。任务容器使用固定镜像和固定协议，不执行用户代码，不挂载宿主机目录或 Docker socket，且启用非 root、只读根文件系统、`no-new-privileges`、全量 capability drop、CPU/内存/PID/时间限制和 `fixture` 主机白名单。

## Persistence baseline

The service uses SQLite `create_all` only for local development and tests. PostgreSQL deployments must apply the checked-in Alembic migration before starting the API:

```powershell
python -m alembic upgrade head
python -m alembic check
```

The Compose API service runs `alembic upgrade head` before Uvicorn. The initial migration creates the project, environment, case/version, run/attempt, artifact, audit, and worker tables with the required foreign keys and uniqueness constraints.
