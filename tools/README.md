# 根仓库运维与发布工具

本目录存放**可执行**的运维、发布与诊断工具，与 `deploy/` 下的**声明式**部署资产分离。
本地开发辅助脚本（由 `dev.sh` / `dev.ps1` 调用）在 `scripts/`，不在这里。

| 路径 | 用途 |
|---|---|
| `backup.py` | PostgreSQL 备份 / 恢复 / 列表（`deploy/systemd/lkm-backup.service` 调用） |
| `diagnose.py` | 部署环境诊断 |
| `preflight.py` | 部署前置检查（证书、域名等） |
| `k8s/` | K8s 发布、密钥生成、就绪判定、扩缩、Postgres 备份与控制器脚本 |
| `mock/` | 第三方 API mock 工具（WireMock / Prism / GraphQL mock） |

`deploy/k8s/` 的 Kustomize 清单通过相对路径（`--load-restrictor LoadRestrictionsNone`）引用
`tools/k8s/` 中同一份脚本，例如配置映射里的 `minio/reload.sh`、`postgres/start.py` 等，
因此清单与脚本各只有一份，不存在同步副本。

常用入口（在仓库根目录执行）：

```sh
sh tools/k8s/gen-secret.sh | kubectl apply -f -
python3 tools/k8s/release.py kind --apply
sh tools/k8s/overlays/kind/setup.sh
python3 tools/preflight.py
```

具体参数与部署步骤见 [部署手册](../docs/deployment/DEPLOYMENT.md) 与
[Kubernetes 部署说明](../deploy/k8s/README.md)。
