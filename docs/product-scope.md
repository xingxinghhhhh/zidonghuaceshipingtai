# 产品范围 N1

Enterprise TestOps 是面向企业 Web/API/业务系统的测试资产、任务调度、隔离执行和证据平台。

N1 只支持本地 Fixture API + `api-case-v1` 声明式 JSON。平台控制层不执行任意用户代码；后续 Web、Appium、k6、JMeter 通过 `executor_kind` 和 Worker capability 扩展。

N1 不包含真实客户系统、生产环境、生产凭证、企业 SSO、外部缺陷系统、移动端、性能测试和 AI 能力。
