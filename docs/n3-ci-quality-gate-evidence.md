# N3 项目级 CI 触发与质量门禁证据

最终状态：

```text
N3_CI_TOKEN_CONTRACT = PASS
N3_CI_API_GATE = PASS
N3_CI_RUNTIME_FAILURE_MATRIX = PASS
N3_FULL_ACCEPTANCE = PASS
```

## 范围

N3 为独立企业 TestOps 平台增加项目级 CI Service Token、CI Run 触发/查询和确定性 Quality Gate。CI Token 使用 `Authorization: Bearer`，与本地用户 Session、Worker Service Token 分离；不引入 GitLab/Jenkins/GitHub Actions 适配器、webhook、批量编排、定时策略或新测试类型。

## 实现

- `ci_service_tokens` 保存项目绑定、名称、范围、过期/撤销状态、创建者和最后使用时间；只保存 SHA-256 hash，不保存明文。
- Token 创建只在创建响应返回一次明文；列表/撤销响应只返回元数据。
- 支持 `run:submit` 和 `run:read`，CI 只能访问 Token 所属项目；用户 Session 和 Worker Bearer 不能访问 CI 路由。
- CI 触发复用既有 API Run 执行链、环境/用例版本校验和项目级幂等约束，并支持 `source/ref/commit` 元数据。
- Quality Gate 从 Run 状态和最新 Attempt 确定性派生：执行中为 `pending`，`passed` 为 `passed`，失败/超时/基础设施错误/取消/证据不完整为 `failed` 并返回原因。
- CI Token 创建、撤销、提交、查询和 Quality Gate 查询写入审计；审计、错误、运行元数据和 Artifact 引用中不包含 Token 明文。

## 验证结果

| 检查 | 结果 |
| --- | --- |
| Ruff | PASS |
| mypy backend/app | PASS |
| 后端完整 pytest | PASS（52 tests） |
| N3 CI 安全/范围/幂等/门禁测试 | PASS（6 tests） |
| SQLite Alembic fresh upgrade/repeat | PASS |
| Compose PostgreSQL migration | PASS，head=`0008_ci_tokens_and_run_metadata` |
| Compose `alembic check` | PASS，无新迁移操作 |
| Compose API/Worker 重建 | PASS，API、Worker、Fixture、PostgreSQL、Redis、MinIO、Web 运行 |
| Compose CI Smoke | PASS：Token、幂等、真实 Worker 通过、Quality Gate、撤销、敏感信息脱敏 |
| N3-R1 真实 CI 失败矩阵 | PASS：断言失败、超时、环境不可达、Worker 失联回收、证据不完整 |
| N3-R1 故障恢复 | PASS：Worker、MinIO、Fixture 恢复，服务正常，无残留任务容器 |
| OpenAPI N3 contract | PASS，新增 Token/CI Run/Quality Gate 路径 |

## 关键验收

- 无 Token、用户 Session、伪造 `x-actor/x-role`：401。
- Token 跨项目提交和查询：403；缺少 `run:read`：403。
- 相同项目/环境/用例版本/幂等键只生成一个 Run；参数改变返回 409。
- 正常 Compose Worker 执行最终为 `passed/passed`。
- 断言失败、请求超时、环境不可达、Worker 失联、证据不完整均由 CI Token 真实提交并经过异步执行链收敛：
  - `failed/assertion_failed`
  - `timeout` 与 `failed/timeout`
  - `infra_error` 与 `failed/infra_error`
  - Worker 失联的 Attempt `error_code=worker_lost`
  - `evidence_incomplete` 与 `failed/evidence_incomplete`
- 撤销和过期在下一次请求立即失效。
- 明文只在创建响应出现一次，数据库、列表、审计和运行查询均不返回明文。

## 回滚关注

代码回滚前需先保留或回滚 Alembic `0008_ci_tokens_and_run_metadata`；降级会移除 CI Token 表及 Run 的 `source/ref/commit` 列。旧用户 Run API 和 Worker 协议未改变。
