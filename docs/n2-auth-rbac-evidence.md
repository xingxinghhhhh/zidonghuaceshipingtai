# N2 本地身份认证与项目级 RBAC 证据包

验收日期：2026-08-18  
项目：`D:\AI\enterprise-testops-platform`  
节点：N2 本地身份认证与项目级 RBAC 最小闭环

## 结论

`N2_LOCAL_AUTH_RBAC = PASS`

N2 已将 N1 的可信请求头身份替换为本地用户、Argon2 密码哈希、服务端会话和项目成员关系。未接入 OIDC/LDAP、外部缺陷系统、真实客户系统或生产凭证。

## 已交付

- `users`、`project_members`、`sessions` 增量迁移；`audit_events.actor_user_id` 和 `projects.owner_user_id` 保留历史字符串字段并支持精确 owner 映射。
- HttpOnly 会话 Cookie、服务端会话撤销/过期/禁用检查、CSRF Strict Origin、Redis（服务模式）/本地测试模式登录失败限流。
- `platform_admin`、`project_admin`、`tester`、`viewer` 四级项目权限；API 不再信任 `x-actor`/`x-role`，Worker 注册/心跳使用独立 Bearer 服务身份。
- `python -m backend.app.bootstrap --username <name> --password-stdin` 首次管理员初始化；只按 `owner_actor` 精确匹配历史项目，不猜测归属。
- Web `/login`、登录/登出、当前用户名/角色显示、401 返回登录页、403 显示和 Cookie 凭证请求。

## 验证结果

| 场景 | 结果 | 证据 |
| --- | --- | --- |
| 未登录访问 API | PASS | 401；伪造 `x-actor`/`x-role` 仍为 401 |
| 登录、`me`、登出 | PASS | 登录 200；登出后旧会话 `me` 为 401 |
| 禁用用户/过期会话 | PASS | 两种状态均返回 401 |
| Token 存储 | PASS | 数据库仅保存 SHA-256 token hash，不保存明文 Cookie token |
| viewer 只读 | PASS | 项目读取 200；写用例、创建项目、审计读取 403 |
| 项目隔离 | PASS | 无成员访问 403；加入成员后按角色读取 |
| 真实审计身份 | PASS | `actor` 为用户名且 `actor_user_id` 为真实用户 ID |
| Compose API/Web/Worker | PASS | 登录、创建项目、API 任务 `passed`、4 个 Artifact、退出失效 |
| PostgreSQL 迁移 | PASS | 0006/0007 升级成功；`alembic check` 无新操作 |
| 内部浏览器页面 | PASS | 登录页、用户名/角色显示、退出后回登录页 |

## 门禁

- `pytest -q`：46 passed；仅既有 FastAPI/Starlette 弃用提示及测试服务器主动断开 warning。
- `ruff check backend`：PASS。
- `mypy backend/app`：14 个源文件，无问题。
- `python -m compileall -q backend`：PASS。
- `npm --prefix frontend run build`：PASS；`/`、`/cases`、`/runs`、`/login` 构建成功。
- Compose `up -d --build`：PASS；PostgreSQL、Redis、MinIO、API、Worker、Fixture、Web 均运行。
- `python e2e/auth_rbac_compose_smoke.py`：PASS；登录、任务、证据、viewer 隔离和退出失效均通过。

## 提交

- N2 实现提交：`17f7462` (`feat: add local authentication and project RBAC`)
- N1 验收证据：`docs/n1-final-acceptance.md`

下一节点仍需由规划对话确认；本节点不扩展到企业身份集成或完整成员管理后台。
