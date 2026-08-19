# 企业身份接入与权限上线化基线 v1 证据

本节点只增加通用 OIDC Authorization Code + PKCE 适配器、现有 User 的 `issuer+subject` 关联、OIDC 管理成员标记和登录入口；不改变 API Case、Task、Artifact、TestPlan/PlanRun、CI Token、Worker Bearer 或默认八服务 Compose。

## 配置与安全边界

- `development` 默认保留本地账号；`service/release` 强制 `AUTH_MODE=oidc`、`COOKIE_SECURE=true` 和完整外部 OIDC 配置。
- OIDC discovery、JWKS、签名算法白名单、issuer、audience、nonce、exp、nbf、iat、azp 均在服务端校验；JWKS 缓存遇到未知 `kid` 会强制刷新以支持密钥轮换。
- state、nonce、PKCE verifier 只写入 Redis 临时状态，单次消费、5 分钟过期；ID Token、Access Token、Client Secret、Cookie、Authorization 和原始 Group 不落库、不入日志、不进入 Artifact/Manifest。
- OIDC 用户由 `oidc_issuer + oidc_subject` 唯一关联，不通过邮箱自动合并本地用户；未知用户默认没有项目访问权。
- 角色和项目成员只由服务端 allowlist 映射；`platform_admin` 使用独立 allowlist；`ProjectMember.assignment_source` 区分 `local` 与 `oidc`，外部 Group 移除不会删除人工成员。
- Alembic `0012_oidc_identity` 增加 nullable 的 `users.oidc_issuer/oidc_subject` 唯一关联、允许 OIDC 用户无密码哈希，并为项目成员增加 `assignment_source`；现有本地用户和成员默认保持 `local`。
- release/service 本地登录默认关闭；break-glass 必须显式启用并指定已有用户，登录审计标记 `local_break_glass`。

## 验证结果

```text
OIDC_CONFIG_CONTRACT = PASS
OIDC_DISCOVERY_JWKS = PASS
OIDC_TOKEN_VALIDATION = PASS
OIDC_PKCE_STATE_NONCE = PASS
OIDC_SUBJECT_MAPPING = PASS
OIDC_ROLE_MAPPING = PASS
OIDC_SESSION_SECURITY = PASS
OIDC_RBAC_ISOLATION = PASS
OIDC_AUDIT_REDACTION = PASS
OIDC_BREAK_GLASS = PASS
OIDC_COMPOSE_E2E = PASS
OIDC_N1_N7_REGRESSION = PASS
OIDC_IDENTITY_BASELINE = PASS
```

`e2e/oidc_provider_smoke.py` 使用进程内合成 Provider、合成 RSA 密钥和临时 SQLite/Redis 状态替身，验证 discovery、PKCE/state/nonce、JWT、subject 映射、内部 Session 创建和 state 重放拒绝；不连接真实 IdP，也不加入默认 Compose。

release Compose Smoke 同时验证 OIDC 配置缺失时 fail-closed、显式 break-glass 登录、迁移启动门禁、回滚和既有 N1-N7 执行数据保留。全量 pytest、Ruff、mypy、compileall、前端生产构建和 Compose Smoke 均通过。
