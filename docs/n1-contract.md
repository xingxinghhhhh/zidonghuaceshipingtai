# N1 契约

- API 前缀：`/api/v1`
- 标识：UUID 字符串
- 时间：UTC ISO-8601
- 用例：`api-case-v1`
- 结果：`result-v1`
- Worker：`worker-v1`
- 证据：内容 SHA-256；大文件只存对象引用
- 所有未知状态、未知协议和未知字段默认拒绝
- 重跑创建新 Attempt，不覆盖历史执行

敏感 Header（Authorization、Cookie、Password、Token、Secret）不得写入用例正文；只能使用 credential reference。日志和请求响应上传前必须脱敏。
