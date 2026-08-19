# 私有化上线部署与回滚 Runbook v1

本 Runbook 面向本地或企业内网的私有化 Docker Compose 发布基线，不等同于公有云、零信任或高可用生产认证。Docker Socket 只授予受信 Worker，这是当前执行隔离的明确部署前提。

## 发布前

1. 准备仓库外的受控环境文件，参考 `.env.release.example`；替换所有 `REPLACE_WITH` 值。
2. 为 PostgreSQL、MinIO、`SECRET_MASTER_KEY` 和 `WORKER_SERVICE_TOKEN` 使用互不相同的外部值。
3. 确认 `APP_ENV=release`、`EXECUTION_MODE=celery`、`LOCAL_AUTH_BYPASS=false`、`COOKIE_SECURE=true`、显式 `WEB_ORIGIN` 和非空 `TASK_ALLOWED_HOSTS`。
4. 在发布目录执行配置预检和 Compose 配置校验：

```powershell
python scripts/release_preflight.py `
  --env-file D:\secure\testops.release.env `
  --project-name testops-release `
  --compose-file docker-compose.yml `
  --compose-file infra/docker-compose.release.yml
```

5. 确认最近一次 N7 备份/恢复演练有效，再生成发布清单：

```powershell
python scripts/release_manifest.py `
  --output D:\secure\release-manifest.json `
  --env-file D:\secure\testops.release.env `
  --project-name testops-release `
  --compose-file docker-compose.yml `
  --compose-file infra/docker-compose.release.yml `
  --alembic-head 0007_auth_unique_index_alignment `
  --image enterprise-testops-platform-worker
```

## 启动顺序

发布 Compose 固定执行：

`release config preflight → PostgreSQL/Redis/MinIO/Fixture → alembic upgrade head → alembic check → API/Worker/Web/Prometheus → healthz/readyz → 最小业务 Smoke`

API 和 Worker 在 release 配置不安全时不会启动。API 在迁移完成前不会进入可用状态；`/readyz` 还会检查数据库、MinIO、Secret key 和 Celery broker。

## 失败处理

- 配置预检失败：不启动业务服务，修正外部环境文件后重新预检。
- 迁移失败或 head 不一致：停止本次显式发布项目，保留日志和发布清单，禁止宣称发布成功。
- `/readyz` 非 200：检查 PostgreSQL、Redis、MinIO、Secret Master Key、Worker Bearer 和网络白名单。
- 不在当前开发项目上执行无范围的 `docker compose down -v`。

## 回滚

1. 先确认上一发布清单、上一镜像引用和最近备份均存在。
2. 回滚前停止 API/Worker/Web，不删除数据库和 MinIO 卷。
3. 使用上一发布清单对应的 Compose 文件、配置哈希和镜像引用重新启动。
4. 重新执行 `alembic check`、`/healthz`、`/readyz`、登录、历史 Run/Artifact 和 diagnostics Smoke。
5. 本基线不执行破坏性 migration downgrade；数据库 schema 必须保持上一版本可读。
6. 记录回滚结果和新的审计/发布清单。
