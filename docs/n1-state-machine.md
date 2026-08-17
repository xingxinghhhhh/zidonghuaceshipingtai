# N1 状态机

```text
created -> queued -> leased -> running -> finalizing
                                      -> passed
                                      -> failed
                                      -> timeout
                                      -> cancelled
                                      -> infra_error
                                      -> evidence_incomplete
```

终态不可再次迁移。重复提交使用项目范围内的幂等键返回原 Run。重跑不覆盖旧 Attempt。
