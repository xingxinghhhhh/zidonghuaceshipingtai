# 私有化上线部署与配置安全基线 v1 证据

本文件记录 release 配置安全基线、发布清单、迁移启动门禁和回滚演练结果。真实生产部署、真实客户数据和生产凭证不在本节点范围内。

## 实现边界

- `backend/app/release.py`：`release-config-v1` 配置契约和 fail-closed 校验。
- `backend/app/release_preflight.py`：容器启动前配置预检。
- `scripts/release_config_check.py`：主机配置预检。
- `scripts/release_preflight.py`：配置与 Compose 语法预检。
- `scripts/release_manifest.py`：生成不含 Secret 的 hash-addressed 发布清单。
- `infra/docker-compose.release.yml`：外部变量注入、动态端口、迁移/启动顺序和服务依赖覆盖。
- `.env.release.example`：仅变量名和占位值模板，不包含真实凭证。
- `e2e/release_deployment_compose_smoke.py`：隔离 release Compose、最小业务闭环、fail-closed 和回滚 Smoke。

N6/N7 历史证据状态已同步为最终 PASS；未修改 N1-N7 功能语义或执行协议。

## 目标验收常量

```text
RELEASE_EVIDENCE_STATUS_SYNC = PASS
RELEASE_CONFIG_CONTRACT = PASS
RELEASE_SECRET_BOUNDARY = PASS
RELEASE_MIGRATION_STARTUP_GATE = PASS
RELEASE_COMPOSE_SMOKE = PASS
RELEASE_FAIL_CLOSED = PASS
RELEASE_ROLLBACK_SMOKE = PASS
RELEASE_N1_N7_REGRESSION = PASS
RELEASE_DEPLOYMENT_BASELINE = PASS
```

当前 release Smoke 输出：`config_contract=pass`、`migration_startup_gate=pass`、`release_smoke=pass`、`fail_closed=pass`、`rollback_smoke=pass`、`source_project_preserved=pass`。

N1-N7 回归门禁：后端/Worker/Fixture pytest PASS；Ruff、mypy（backend/app、worker/app、scripts）、compileall、Compose config、Alembic check、前端生产构建和 Playwright PASS；N2、N3、N4、N5、N6 Compose Smoke PASS；N7 Backup/Restore Smoke PASS（本次恢复 776 个 Artifact、33 个加密 Secret）；API/Worker/Web release 镜像构建 PASS。
