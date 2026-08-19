# 私有化发布清单 v1

发布清单用于记录一次私有化 Compose 发布的可复现输入，不保存任何 Secret 值。清单必须位于仓库外或受控发布目录，并由 `scripts/release_manifest.py` 生成。

必填字段：

- `manifest_version`：`release-manifest-v1`
- `created_at`：UTC 时间
- `source_git_sha`：源码提交
- `compose_files`：Compose 文件路径
- `compose_config_sha256`：渲染后 Compose 配置哈希
- `alembic_head`：数据库迁移 head
- `config_contract_version`：`release-config-v1`
- `app_env`：`release`
- `execution_mode`：`celery`
- `images`：镜像引用或 digest，不记录凭证
- `secret_status`：只记录外部注入状态和变量名
- `deployment_constraints`：Docker Socket 仅 Worker、私有 Compose、无真实客户数据等边界

禁止写入：密码、Secret Master Key、Worker Bearer、Session/CI Token、Authorization、Cookie、请求体和完整渲染配置。

清单哈希只证明发布输入版本，不替代备份、镜像签名或外部 Secret 管理。
