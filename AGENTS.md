# N1 工程规则

- 本项目是独立仓库，不得引用或修改其他工作区。
- N1 只支持 `api-case-v1` 声明式 JSON，不执行用户上传的 Python 代码。
- 所有 Run、Attempt、Artifact 和 AuditEvent 必须可追溯；重跑不得覆盖历史记录。
- 任务状态只能通过 `backend.app.state_machine` 迁移。
- 所有项目资源查询必须带项目边界和权限校验。
- 不提交真实凭证、客户数据、`.env`、本地数据库和构建产物。
- 修改后至少运行 `python -m pytest`；Docker 可用后补跑 Compose Smoke。
