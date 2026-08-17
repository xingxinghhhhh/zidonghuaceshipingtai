# N1 验收

## 必须通过

- Fixture `/health` 的 200 断言可通过。
- 错误断言稳定归类为 `failed/assertion_failed`。
- Fixture 不可达归类为 `environment_error`。
- 重复幂等键不会创建第二个 Run。
- 取消、超时、Worker 离线不会产生永久卡任务。
- 重跑创建新的 Attempt，旧 Attempt 保留。
- 报告包含 result JSON、请求响应、JUnit XML 和 execution log。
- 项目权限和项目级数据隔离有效。
- 敏感信息不出现在日志和报告。
- API 契约、状态机、单元测试和 Docker Compose Smoke 均通过。

## Docker 恢复后门禁

```text
docker compose config
docker compose up --build -d
curl http://localhost:8000/healthz
curl http://localhost:8010/health
docker compose down
```
