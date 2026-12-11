# LKM Kubernetes 部署（Kustomize）

> 配置核对：2026-12-11。清单首先用于 kind 单节点验证；生产需处理下面的存储、
> 消息持久化、证书及组件差异。基础配置与密钥说明见 [部署手册](../../docs/DEPLOYMENT.md)。

## 当前验证状态

2026-12-11：`overlays/kind`、`overlays/prod`、`overlays/rabbitmq` 均已通过
`kubectl kustomize` 渲染（重复 `resources` 键已修复）。未连接集群执行 apply；
HA 档的故障演练仍需在真实 ≥3 节点集群完成。第三方 CRD（Redis Operator、
RabbitMQ Cluster Operator、KEDA）必须先安装，否则 apply 会报 no matches for kind。

## 前置条件

- kubectl 与集群版本兼容，支持 Kustomize。发布入口需要 Python 3.10+ 和 PyYAML，本地验证另需 kind。
- 集群可拉取后端镜像；启用 Bot 时另准备 Bot 镜像。
- 配齐 `.env.example` 中的必填项并生成 RS256 密钥；生产可由 Infisical CLI 注入。
- 生产准备 StorageClass、镜像仓凭据、负载均衡、DNS、受信证书和备份方案。

## 目录与配置来源

| 路径 | 用途 |
|---|---|
| `base/` | 命名空间 lkm、配置、应用、基础设施与网关 |
| `overlays/kind/` | 本地 NodePort 与站点身份，含 setup/load-image 脚本 |
| `overlays/prod/` | 生产域名、站点身份、TLS、LoadBalancer、Redis Sentinel 和 Pulsar |
| `overlays/rabbitmq/` | **HA 生产入口**，继承 prod，以 RabbitMQ 3 节点替换 Pulsar，启用 KEDA |
| `release.py` | 分阶段发布，等待两条迁移链完成后才更新应用 |
| `components/redis-dragonfly/` | Redis 的 Dragonfly 替换组件 |
| `signoz/` | 可选 SigNoz 清单 |
| `gen-secret.sh`、`gen-tls.sh` | 应用 Secret 与网关证书 Secret |

`base/kustomization.yaml` 的 configMapGenerator 直接引用根 `deploy/` 中的
APISIX 模板、initdb、Tinode、ClickHouse、OTel、监控及告警配置。Vector 使用单独的
CRI 日志 source，输出与持久缓冲语义见 `base/infra/vector.toml`。

引用位于 base 目录外，渲染必须开启 `LoadRestrictionsNone`。
`kubectl apply -k` 不接受此参数。下面的命令只用于查看清单，整套直接 apply 会绕过迁移顺序。

```sh
# 在根仓库执行；只渲染检查，不连接集群
kubectl kustomize deploy/k8s/overlays/kind --load-restrictor LoadRestrictionsNone > /tmp/lkm-kind.yaml
```

## 部署顺序

本地 kind 可直接运行 `sh deploy/k8s/overlays/kind/setup.sh`。脚本将资源写入
`kind-$CLUSTER`，并调用与生产相同的发布入口。手工部署先确认 kubectl 上下文，
再创建命名空间、Secret 和证书。以下自签证书仅供本地使用。

```sh
kubectl apply -f deploy/k8s/base/namespace.yaml
sh deploy/k8s/gen-secret.sh | kubectl apply -f -
sh deploy/k8s/gen-tls.sh | kubectl apply -f -
python3 deploy/k8s/release.py kind --apply
```

`gen-tls.sh` 默认生成自签证书，只用于验证；生产按脚本的键名导入正式证书。
生产还要修改 `overlays/prod/gateway-domains.yaml`、`site-identity.yaml` 和
`gateway-tls.yaml` 的示例地址、证书键和挂载路径。

**HA 生产用 `overlays/rabbitmq`**。prod 和 rabbitmq 需要 Redis Operator 与
metrics-server。rabbitmq 还需要 RabbitMQ Cluster Operator 和 KEDA。先安装相应 CRD。
kind 使用单 Redis 和 RWO，不含第三方 CR。

按照 `overlays/prod/kustomization.yaml` 中的 `images` 示例固定本次发布的
`lkm-service` 和 `lkm-auth` 标签或摘要。生产发布拒绝无标签和 `latest`。
指定 `LKM_KUBE_CONTEXT` 可覆盖当前上下文，整个发布使用同一上下文。

```sh
# 只预览分组和迁移镜像，不访问集群
python3 deploy/k8s/release.py rabbitmq
# 确认目标集群、密钥、镜像版本及兼容性后发布
python3 deploy/k8s/release.py rabbitmq --apply
```

1. 脚本在 `lkm` 命名空间创建 `lkm-release-lock` ConfigMap，防止两个发布同时执行。
   发现仍在运行或归属不明的同名迁移 Job 时，停止发布。
2. 提交基础设施和配置，等待 PostgreSQL 滚动完成和 `minio-init` 建桶成功。
3. 依次创建 `migrate-auth`、`migrate-biz`。每条链只替换已结束的本项目旧 Job，
   每次等待最多 10 分钟。失败或超时后保留现场，尚未提交新应用。
4. 两个 Job 均成功后提交应用和扩缩规则，等待各 Deployment 滚动完成。
   kind 会刷新本地镜像对应的 Pod，以便重用相同标签。

迁移期间旧 Pod 仍在运行。已生效的配置和迁移不会自动回滚，须先扩展兼容结构、
再发代码，删除旧结构至少隔一个版本。失败后用 `kubectl -n lkm logs job/migrate-auth`
或 `kubectl -n lkm logs job/migrate-biz` 排查。超时不会终止正在运行的 Job。
若发布进程异常退出且锁残留，确认没有其他发布进程和运行中的迁移后才能手动删除锁。

### 扩缩配置

backend 和 auth 初始各 3 副本，CPU HPA 范围分别为 3–10 和 2–6。每组 worker 初始
2 副本，按主机分散调度，独立 PDB 保留至少 1 个可用副本。每个 Pod 退出前等待
10 秒，终止宽限期共 30 秒。

rabbitmq 下的 9 组消费者复用 `lkm-secrets` 中的 RabbitMQ 账号密码，按
[KEDA 队列长度规则](https://keda.sh/docs/2.18/scalers/rabbitmq-queue/)在 2–8 副本间扩缩，
每个副本的目标积压为 100 条。默认 worker 同时监测 jobs、user-invalidate、audit、
audit-permission。outbox 依赖 Redis 选主，固定 2 副本。若调整默认租户 `lkm` 或集群 DNS 后缀，
需同步修改 `overlays/rabbitmq/keda-scaledobject.yaml` 中的队列名和服务域名。

若由 Infisical 注入配置，可用一个空的普通文件禁止本地 `.env` 回退。
`gen-secret.sh` 要求 ENV_FILE 是存在的普通文件，不能用 `/dev/null`：

```sh
# Bash；临时文件为空，不写入密钥
set -o pipefail
lkm_env_file=$(mktemp)
trap 'rm -f "$lkm_env_file"' EXIT
infisical run --env=prod -- sh deploy/infisical/check-env.sh \
  env ENV_FILE="$lkm_env_file" sh deploy/k8s/gen-secret.sh | kubectl apply -f -
```

生产注入仍需可读取的 RS256 PEM 文件；可用 `JWT_PRIVATE_KEY_PATH` / `JWT_PUBLIC_KEY_PATH`
指定生成 Secret 时读取的位置。不要保存或提交渲染出的 Secret 明文。

### 共享博客仓库与头像

backend、默认 worker 和三个积分 worker 将同一个 `lkm-backend-data` 卷挂到
`/data`。生产使用 ReadWriteMany，kind 使用 ReadWriteOnce。应用容器的卷组为
`10001`。若存储驱动不处理 `fsGroup`，需在存储端为该组授予目录写权限。
多副本上线前应在不同节点分别确认对同一仓库的读写权限。

创建系列、删除系列、Git push 和超龄孤儿仓库清理按仓库名互斥。所有写入方应使用
相同的 `LKM_ENV`、Redis 实例及键前缀路由。已配置 Redis 但无法获取锁服务时，
写请求返回 503。锁被占用时，交互请求最多等待 30 秒，后台清理跳过该仓库。
未配置 Redis 时只有进程内互斥，仅适合单进程开发。

默认租期 300 秒，每隔约 100 秒尝试续约。续约失败会中断持锁协程。已经在文件系统
线程中执行的操作仍需等待结束，Redis 故障切换时还需验证跨节点互斥。
应用锁不覆盖直接登录存储节点执行的 Git 或文件操作。升级期间应避免旧版写入方
与新版清理任务同时操作共享目录。

auth 使用 `lkm-config` 的 `LKM_STORAGE_BACKEND=s3` 和 `lkm-secrets` 的 S3 凭据
写入 MinIO。已有本地头像需另行迁移，改配置不会复制文件。

## 启动与验证

Kubernetes 不提供 Compose 的 depends_on 语义。数据服务就绪前应用可能重启；
`minio-init` 是建桶 Job，Pulsar 租户与 namespace 由 Pod 内 sidecar 初始化。

```sh
kubectl -n lkm get pods
kubectl -n lkm get jobs
kubectl -n lkm wait --for=condition=complete job/minio-init --timeout=10m
kubectl -n lkm rollout status deploy/auth
kubectl -n lkm rollout status deploy/backend

kubectl -n lkm exec deploy/backend -- python -c \
  "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8000/api/v1/readiness').read().decode())"

# kind 已映射宿主 80/443，域名需与网关配置一致
sh deploy/apisix/smoke.sh 127.0.0.1
```

若依赖已就绪而应用仍未恢复，先查看具体 Pod 日志和事件，再重启受影响的 Deployment。
不需要每次 apply 后重启全部应用。

## 与 Compose 的差异

| 事项 | 当前 K8s 行为 |
|---|---|
| 消息总线 | base/kind/prod 默认 Pulsar；rabbitmq overlay 才切到 RabbitMQ，Compose 默认 RabbitMQ |
| 镜像版本 | 各清单独立声明，部分与 Compose 不同；部署前核对，不假定同版本 |
| 组件覆盖 | 有 Tinode 和 ClamAV，未交付 Infisical、shipyard 部署单元 |
| 可选组件 | 搜索、监控、Bot 等以默认 0 副本表达，Prefect 常驻 |
| TLS | 使用 `lkm-tls` Secret；集群内未交付 certbot 自动签发/续期 |
| DNS | 网关使用 CoreDNS 与上游 FQDN；普通客户端可通过 namespace search domain 解析短名 |
| 日志 | Vector DaemonSet 读取 `/var/log/pods` 的 CRI 日志 |
| 应用探针 | backend/auth 使用 exec + urllib；worker 没有独立探针 |
| broker 探针 | Pulsar 探针只检查 broker；namespace/schema 初始化由 sidecar 负责，需另看其日志 |
| 告警地址 | 可选 Secret `lkm-alert-webhook` 的 `url`；模板和 render 脚本与 Compose 共用 |

backend/auth 的 exec 探针使用 `127.0.0.1`，避免 kubelet HTTP 探针的动态 Pod IP
被 TrustedHost 拒绝。`LKM_ALLOWED_HOSTS` 保留 `127.0.0.1`、`localhost` 与内部服务名。

## 生产前必须处理的限制

1. **Pulsar 不持久化**：数据用 emptyDir，Pod 重建时丢失已发布但未消费消息。
   容器重启不等于 Pod 重建，不能将 emptyDir 理解成每次进程启动都清空。
   未发布事件仍在 PG outbox；已发布事件不能靠 outbox 自动恢复。
   生产若要求消息跨重建保留，应另行部署可靠 broker，或评估持久化 RabbitMQ overlay。
2. **共享 backend PVC**：生产要求支持 ReadWriteMany 的存储类。kind 覆盖为 ReadWriteOnce。
3. **应用迁移**：backend/auth 启动只校验版本，发布时必须先完成两个迁移 Job。
   Bot 的多副本切换需按独立 HA 计划验收。
4. **证书外部管理**：安排签发、续期和 Secret 更新。证书变更后验证网关实际加载的新证书。
5. **备份独立设计**：根 `tools/backup.py` 面向 Compose，不能直接用于 K8s。
   覆盖 PG 各库、MinIO、backend PVC、Tinode 附件与其他启用组件，实际演练恢复。
6. **可观测数据限制**：Prometheus 使用 emptyDir，Pod 重建丢历史；Vector 节点状态和缓冲
   位于 `/var/lib/lkm/vector`，换节点时需考虑采集位置和待写入日志。
7. **Job spec 不可变**：修改 minio-init 命令时需规划删除/重建 Job，不能指望 apply 覆盖。
8. **文件扫描与沙箱**：确认 ClamAV 签名更新和扫描链路可用。需要 Bot 沙箱时指向集群外 Bay，
   当前清单不提供 Docker socket 沙箱服务。

指标端点位于 backend。auth/worker 的业务指标通过 Redis 中继由 backend 聚合；
这不包含 auth 自身独立的 HTTP QPS/延迟指标。

## 可选功能

```sh
# 监控；启用告警时还需配置 webhook
kubectl -n lkm scale deploy/prometheus deploy/grafana deploy/alertmanager --replicas=1
# Grafana 通过本机转发访问，密码来自已配置的 Secret
kubectl -n lkm port-forward svc/grafana 3000:3000

# Bot 面板；镜像须可拉取，SSO 需 RS256 公钥及管理员权限
kubectl -n lkm scale deploy/lkmbot --replicas=1
# 对外地址：https://<社群域>/bot/
```

Prefect worker 启动时注册 cron 与 flow deployments；`LKM_PREFECT_ENABLED` 控制复杂任务转交。
ClickHouse 的开关与地址在 app-config 中配置，启用后重建对应 backend/worker。
配置应写回 overlay，避免只用 `kubectl set env` 后被下一次 apply 覆盖。

停用可选组件时将副本数写回 0，同时关闭应用侧相应开关。
切换 broker 前先停写、排空积压，不能自动迁移在途消息；apply 不会自动删除旧 broker 资源。

## 卸载与切换环境

```sh
# 仅在确认目标集群与 namespace 后执行
kubectl kustomize deploy/k8s/overlays/kind --load-restrictor LoadRestrictionsNone \
  | kubectl delete -f -
```

渲染结果包含 Namespace；删除 namespace 会删除其中的 Secret、PVC 等资源，存储回收还受
PV reclaim policy 影响。卸载前完成备份，不应将此命令当作无数据影响的“回退到 Compose”。
两套环境之间的数据迁移需要单独验证。
