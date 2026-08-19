# N7 备份与恢复演练证据

## 范围

N7 只增加了运维脚本、Manifest 契约、单测、隔离 Compose Smoke 和 Runbook；没有新增 FastAPI API、Alembic migration、Celery 调度、业务模型或新的测试类型。

核心文件：

- `scripts/n7_backup.py`
- `scripts/n7_verify_backup.py`
- `scripts/n7_restore.py`
- `scripts/n7_common.py`
- `contracts/schemas/backup-manifest-v1.json`
- `backend/tests/test_n7_backup.py`
- `e2e/n7_backup_restore_compose_smoke.py`
- `docs/n7-backup-manifest-v1.md`
- `docs/n7-backup-restore-runbook.md`

## 单元和静态验证

```text
python -m pytest backend/tests/test_n7_backup.py -q = 5 passed
ruff check scripts backend/tests/test_n7_backup.py e2e/n7_backup_restore_compose_smoke.py = PASS
mypy scripts backend/tests/test_n7_backup.py e2e/n7_backup_restore_compose_smoke.py = Success, no issues found in 7 source files
python -m compileall -q scripts e2e/n7_backup_restore_compose_smoke.py = PASS
```

覆盖内容：Manifest/JSONL/文件哈希、AES-GCM dump 解密、错误备份密钥、对象篡改、路径遍历、备份包不含明文密钥、Session/CI token 撤销和 EnvironmentSecret 解密。

## 最终真实 Compose Smoke

执行脚本：

```text
$env:TESTOPS_ADMIN_PASSWORD = <redacted>
$env:N7_SECRET_MASTER_KEY = <redacted>
python e2e/n7_backup_restore_compose_smoke.py
```

输出摘要：

```text
{
  "status": "passed",
  "manifest": "pass",
  "postgres_restore": "pass",
  "minio_restore": "pass",
  "artifact_integrity": "pass",
  "secret_key_boundary": "pass",
  "fail_closed": "pass",
  "negative_restore_no_containers": "pass",
  "security_invalidation": "pass",
  "source_data_preserved": "pass",
  "prometheus_ready": 200,
  "historical_report": 200,
  "restored_artifacts": 548,
  "restored_secret_count": 26
}
```

恢复脚本同时验证了恢复后的 API `/healthz`、历史运行的报告/Artifact/diagnostics 接口，以及 Prometheus `/-/ready`；临时隔离项目最终无残留容器，源 Compose 数据保持可用。

具体证明：

- 备份包含加密 PostgreSQL logical dump、Manifest sidecar checksum、MinIO Artifact 对象清单和每对象 SHA-256/byte size；最终恢复了 548 个 Artifact 对象。
- PostgreSQL 恢复后可读取 Project、User、ProjectMember、Environment、TestPlan、PlanRun、Run、Attempt、Artifact、Audit 数据。
- 同一外部 `SECRET_MASTER_KEY` 成功解密 26 条恢复后的 EnvironmentSecret；Manifest 只保存 key fingerprint，不保存密钥。
- 所有恢复后的 Session/CI token 在业务服务启动前被撤销；旧 Session 和旧 CI token 访问恢复 API 均返回 401。
- 恢复后使用新 Worker Bearer 完成 Worker 注册；Worker Bearer 未写入备份包、Manifest 或日志。
- 业务服务只在 PostgreSQL、MinIO、Artifact、Secret、凭证失效校验全部通过后启动，`/readyz=200` 只出现在完整恢复之后。
- 负向演练验证对象篡改、错误备份密钥、损坏 dump；恢复前校验失败，且目标临时 Compose 未启动任何容器。
- 源 `enterprise-testops-platform` Compose 在演练前后保持 8 个服务运行；临时 `testops-n7-*` 项目、容器、临时卷和临时目录均已清理。
- 备份包位于仓库外临时目录，未进入 Git、`.artifacts`、MinIO Artifact bucket、API 或应用日志。

## N7 验收常量

```text
N7_BACKUP_MANIFEST = PASS
N7_POSTGRES_RESTORE = PASS
N7_MINIO_RESTORE = PASS
N7_ARTIFACT_INTEGRITY = PASS
N7_SECRET_KEY_BOUNDARY = PASS
N7_FAIL_CLOSED_RECOVERY = PASS
N7_SECURITY_INVALIDATION = PASS
N7_N1_N6_REGRESSION = PASS
N7_FULL_ACCEPTANCE = PASS
```

N1-N6 回归门禁已通过：后端/Worker/Fixture 全量测试、Ruff、mypy、compileall、Compose config、Alembic check、前端生产构建、Playwright 页面 E2E，以及 N2-N6 Compose Smoke 均通过；内部 ChatGPT 已确认 `N7_FULL_ACCEPTANCE = PASS`，后续节点由上线基线计划决定。
