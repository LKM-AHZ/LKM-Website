# LKM Kubernetes 部署（Kustomize）

> 配置核对：2026-12-25。本目录只放 Kustomize 清单与配置；发布、密钥生成、备份等可执行脚本
> 统一在 [tools/k8s/](../../tools/README.md)，清单通过相对路径引用同一份脚本。
> 清单首先用于 kind 单节点验证；生产需处理下面的存储、消息持久化、证书及组件差异。
> 基础配置与密钥说明见 [部署手册](../../docs/deployment/DEPLOYMENT.md)。

## 当前验证状态

2026-12-18：`overlays/kind`、`overlays/prod`、`overlays/rabbitmq`、`overlays/rabbitmq-tls`
四套均已用 `kubectl kustomize ... --load-restrictor LoadRestrictionsNone` 离线重新渲染通过。
根 `tests/` 218 项（发布锁/Job 门禁、三镜像 bundle、RPS、备份/控制器、扩缩、证书轮换等）
全部通过；Bot 的本地 PostgreSQL + Redis HA 集成与旧库搬迁 CLI 演练见
[HA 演练手册](../../docs/operations/HA_DRILL_RUNBOOK.md)。**未连接集群执行 apply、未做真实故障注入**；
HA 档的故障演练（Pod/节点/存储/网络/证书续签）仍需在真实 ≥3 节点集群按该手册逐项执行。
第三方 CRD（Redis Operator、RabbitMQ Cluster Operator、KEDA、cert-manager）必须先安装，
否则 apply 会报 no matches for kind。

## 前置条件

- kubectl 与集群版本兼容，支持 Kustomize。发布入口需要 Python 3.10+ 和 PyYAML，Secret 生成器也需要 Python 3，本地验证另需 kind。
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
| `overlays/rabbitmq-tls/` | 可选 cert-manager 生产入口，继承 rabbitmq 并自动续签证书 |
| `release.py`、`autoscaling.py` | 分阶段发布、迁移门禁和副本管理交接 |
| `components/redis-dragonfly/` | Redis 的 Dragonfly 替换组件 |
| `signoz/` | 可选 SigNoz 清单 |
| `gen-secret.sh`、`gen-tls.sh` | 应用 Secret 与网关证书 Secret |
| `gen-backup-tls.sh` | 独立的内部备份 TLS Secret，含客户端 CA 信任材料 |

`base/kustomization.yaml` 的 configMapGenerator 直接引用根 `deploy/` 中的
APISIX 模板、initdb、Centrifugo、ClickHouse、OTel、监控及告警配置。Vector 使用单独的
CRI 日志 source，输出与持久缓冲语义见 `base/infra/vector.toml`。

引用位于 base 目录外，渲染必须开启 `LoadRestrictionsNone`。
`kubectl apply -k` 不接受此参数。下面的命令只用于查看清单，整套直接 apply 会绕过迁移顺序。

```sh
# 在根仓库执行；只渲染检查，不连接集群
kubectl kustomize deploy/k8s/overlays/kind --load-restrictor LoadRestrictionsNone > /tmp/lkm-kind.yaml
```

## 部署顺序

本地 kind 可直接运行 `sh tools/k8s/overlays/kind/setup.sh`。脚本将资源写入
`kind-$CLUSTER`，并调用与生产相同的发布入口。手工部署先确认 kubectl 上下文，
再创建命名空间、Secret 和证书。以下自签证书仅供本地使用。

```sh
kubectl apply -f deploy/k8s/base/namespace.yaml
sh tools/k8s/gen-secret.sh | kubectl apply -f -
sh tools/k8s/gen-tls.sh | kubectl apply -f -
sh tools/k8s/gen-backup-tls.sh | kubectl apply -f -
python3 tools/k8s/release.py kind --apply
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
python3 tools/k8s/release.py rabbitmq
# 确认目标集群、密钥、镜像版本及兼容性后发布
python3 tools/k8s/release.py rabbitmq --bundle /tmp/release-bundle.json --apply
```

1. 脚本在 `lkm` 命名空间创建 `lkm-release-lock` ConfigMap，防止两个发布同时执行。
   锁记录本次 owner、UID、来源主机、进程和阶段。变更集群及轮询期间会核对所有权，
   锁丢失或被替换即停止。清理时以 UID 和资源版本作为 API 删除前置条件，避免删掉新锁。
   发现仍在运行或归属不明的同名迁移 Job 时，停止发布。
2. 先拒绝需要单独迁移的旧存储拓扑和不一致凭据，再提交基础设施及配置。
   等待受管证书及关键依赖的本次 Pod 配置就绪，包括 PostgreSQL、MinIO、Redis/
   Sentinel、RabbitMQ 或 Pulsar、主端点控制器、ClamAV 和启用的 LiveKit。
   重新创建已结束的 `minio-init` 并等待建桶成功。
3. 依次创建 `migrate-auth`、`migrate-biz`。每条链只替换已结束的本项目旧 Job，
   每次等待最多 10 分钟。失败或超时后保留现场，尚未提交新应用。
   删除旧 Job 使用 UID 条件和 Foreground 传播，等待旧 Job/Pod 清理完成才创建新 Job。
   新 Job 和 Pod 模板记录 release owner，等待过程同时核对 UID 与 owner；同名替换 Job
   的 Complete 状态不能放行后续阶段。
4. 两个 Job 均成功后进入 `replica-ownership` 阶段，将已有自动扩缩 Deployment 的副本
   管理交给 HPA/KEDA，再提交应用和扩缩规则，等待各 Deployment 滚动完成。
   kind 会刷新本地镜像对应的 Pod，以便重用相同标签。

就绪判断会同时核对 Pod 模板配置摘要、控制器观察到的 generation、更新/就绪副本和
Deployment 可用副本。Operator 尚未处理新 CR 时，即使旧 Pod 仍为 Ready，也不会放行。
摘要只随声明配置变化；重复发布同一配置不会因为新随机标记而强制重启中间件。
Redis 的标记使用 CR 的 podAnnotations，RabbitMQ 使用 StatefulSet template override。
这些字段的传播仍需现场 Operator 版本验证。

依赖就绪等待预算 30 分钟，受管证书为 15 分钟，应用为 10 分钟，另受单次 API 请求超时影响。
HPA/KEDA 管理的应用可按当前副本目标判定，但不能因被缩到 0 而通过正副本目标的门禁。
显式关闭的工作负载须观察到缩容状态。失败不会自动回滚已生效的资源，尚未执行的迁移
和应用发布不会继续。OnDelete 或硬反亲和导致 Operator 无法完成滚动时，需要按维护方案
处理，发布器不自行驱逐 Pod。

迁移期间旧 Pod 仍在运行。已生效的配置和迁移不会自动回滚，须先扩展兼容结构、
再发代码，删除旧结构至少隔一个版本。失败后用 `kubectl -n lkm logs job/migrate-auth`
或 `kubectl -n lkm logs job/migrate-biz` 排查。超时不会终止正在运行的 Job。
若发布进程异常退出且锁残留，确认没有其他发布进程和运行中的迁移后才能手动删除锁。

可用只读入口查看故障现场，无需先渲染 overlay，也不会创建锁、删除 Job 或输出 Secret。

```sh
python3 tools/k8s/release.py rabbitmq --status
```

报告包括固定的 kube context、锁 owner/UID/resourceVersion/阶段/主机/进程，以及三个
初始化/迁移 Job 的身份和状态。锁存在不代表进程仍存活，锁不存在也不代表远端 Job 已停止。
确认原进程退出、Job 已结束后，残留锁的人工清理也应绑定报告中的 UID/资源版本，
不要在另一次发布启动后按名称盲删。发布器不自动接管或超时强制清锁。

Ctrl-C 或 SIGTERM 会停止本地流程并尝试有条件释放本次锁，退出码分别为 130/143。
已经创建的远端 Job 保留运行，下一次发布仍会拒绝替换活跃 Job。
若清锁失败，原迁移/发布异常会保留；主体成功但清锁失败时也会报告失败，避免隐藏残留锁。

service、auth 的 Alembic 在线入口还在执行 DDL 的同一 PostgreSQL 连接上持有
[会话 advisory lock](https://www.postgresql.org/docs/16/explicit-locking.html#ADVISORY-LOCKS)。
业务与认证使用独立锁键，默认等待最多 120 秒，锁跨提交、回滚及 Alembic autocommit block
保留，连接丢失时迁移失败。清理异常会丢弃连接，防止带锁连接返回连接池。
Redis 租约仍用于原有启动协调，不承担 Alembic 最终互斥。`create_all` 开发路径不受此保护。
数据库迁移应直接连接 PostgreSQL，或使用保持会话归属的代理，不可使用 transaction pooling。
独立 migrate CLI 强制要求 `LKM_USE_ALEMBIC=true` 和 `LKM_MIGRATE_ON_START=true`，
不会以仅校验版本或 create_all 代替迁移成功。实际并发、断连和主库切换仍待数据库演练。

迁移 CLI 收到 TERM/INT 后取消初始化流程；已进入同步 Alembic 的工作会先等待线程结束，
期间保持外层 Redis 租约续期，随后释放租约并以 143/130 退出，不继续种子数据步骤。
数据库迁移的会话锁仍由实际 DDL 连接持有。重复信号不再次取消清理；迁移 Job 的终止宽限期
为 120 秒，超过时仍可能被 kubelet 强杀，事务外 DDL 的部分效果需人工确认后重试。
本地发布命令的中断只停止发布流程；上述行为适用于迁移容器自身收到信号。

### 扩缩配置

RabbitMQ 生产入口现在由 KEDA 为 backend/auth 各管理一个同名 HPA，组合 CPU 70% 与
Prometheus RPS 触发器，范围仍为 backend 3–10、auth 2–6。kind/prod 的基础入口保留
原 CPU HPA。九组队列消费者的 RabbitMQ 触发器不变。生产路径自动启用内置 Prometheus；
集群必须预装 KEDA 和 metrics-server。发布前会读取扩缩对象和 metrics API，前置组件
缺失时停止。切换时 KEDA 沿用 `backend`/`auth` HPA 名称并显式声明交接；发布器拒绝
不同名称、不同所有者的旧控制器，也拒绝用基础 CPU HPA 覆盖已被 KEDA 管理的目标。

backend/auth 的内部指标监听为 9100，经各自 headless Service 逐 Pod 抓取。NetworkPolicy
允许同命名空间的 Prometheus Pod 访问该端口，API 的 8000/8001 入口规则保持开放。
此限制需要集群 CNI 支持 NetworkPolicy。auth 公共 API 不增加 `/metrics`，专用监听仅
导出本进程的低基数请求计数；backend 专用监听同时导出已有业务指标。
`lkm_http_requests_total{service="backend|auth"}` 仅在 HTTP 响应完成后增加，排除探针、
指标抓取和 WebSocket。RPS 阈值初设 backend 50、auth 30 请求/秒/Pod，属于待压测调整的
起点。Prometheus 取两分钟速率，空结果按错误处理，不使用 `or vector(0)` 掩盖采集失败。
应用滚动后增加最多五分钟的 `rps-readiness` 门禁，按当前 Endpoints 中的 Pod 地址逐一
要求 up 与速率样本覆盖；缺失、非有限值或数量不齐均不报告发布完成。
参考 [KEDA Prometheus scaler](https://keda.sh/docs/2.18/scalers/prometheus/)。

backend 和 auth 初始各 3 副本，CPU HPA 范围分别为 3–10 和 2–6。每组 worker 初始
2 副本，按主机分散调度，独立 PDB 保留至少 1 个可用副本。backend/auth 退出前等待
10 秒供摘流传播，终止宽限期为 60 秒，Uvicorn 请求排空预算由
`LKM_WEB_SHUTDOWN_TIMEOUT` 控制（默认 30 秒），剩余时间用于 lifespan 清理；增大该值时
需同步增大 Pod 宽限期。

已有的 HPA/KEDA Deployment 在发布时不写 `spec.replicas`，由扩缩控制器继续管理当前
数量；首次创建仍使用清单中的初始副本。旧的 client-side apply 记录若包含 replicas，
先仅删除记录中的该字段，再提交不含该字段的应用模板，避免直接删除时降到默认的 1。
更新旧记录使用原子 JSON Patch 核对 UID 和资源版本；并发更新或替换时停止发布，
不会将旧记录强行写回。所有记录先读取并解析，格式错误时不开始交接。
这一流程遵循 Kubernetes 的[迁移到自动扩缩说明](https://kubernetes.io/docs/concepts/workloads/autoscaling/horizontal-pod-autoscale/#migrating-deployments-and-statefulsets-to-horizontal-autoscaling)。

本入口支持同一命名空间内、最小副本至少为 1 的常驻 Deployment。清单中同一目标同时
配置 HPA 和 KEDA、目标缺失、初始副本越界都会在变更前拒绝。已有目标正在删除或已缩到
0 时停止交接，避免重新激活维护停用的工作负载；停用声明中的目标需同时移除其扩缩器。
固定副本的 outbox 不参与交接。调整 min/max 后，副本变化由扩缩控制器完成。
交接后若后续阶段失败，已修改的 apply 记录可保留，重复发布不重复改写已交接字段。

CPU HPA 和九组 KEDA 消费者采用相同的缩容策略：稳定窗口 300 秒，每 60 秒最多减少
1 个 Pod；扩容无稳定等待，每 30 秒可增加 2 个 Pod 或 100%，取允许变化较大的策略。
KEDA 使用 `advanced.horizontalPodAutoscalerConfig.behavior` 配置非零副本之间的变化，
并保持 `restoreToOriginalReplicaCount=false`，不在删除伸缩器时恢复历史初始副本数。
字段对应 [KEDA 2.18 的 HPA 配置](https://keda.sh/docs/2.18/reference/scaledobject-spec/#horizontalpodautoscalerconfig)。
交接实现、扩缩清单与回归用例已于 2026-12-18 运行通过（根 `tests/` 218 passed）；真实集群的 HPA/KEDA 交接与缩容行为仍待演练。

worker 的 `boot.workers.*` 入口统一处理 TERM/INT，停止接单后等待已接收任务完成。
排空预算由 `LKM_WORKER_SHUTDOWN_TIMEOUT_S` 控制（默认 120 秒）；Pod 宽限期为 150 秒，
不再设置固定 sleep 的 preStop。RabbitMQ 在 handler 及 ack/reject 完成后才关闭迭代器和
连接；超时取消 handler，并等待其事务清理，再由连接关闭使未确认消息重新投递。
Pulsar 设置停止标记，收取返回时若已停止则负确认而不再分发；等待接收线程并收尾异步
handler 后才允许关闭连接池。outbox 停止领取新行、完成当前认领的投递与状态写回，
保留轮内心跳，之后释放 leader 租约；停止后不启动新归档。

统一退出入口依次清理插件、指标发布、消息连接、ClickHouse、Redis、数据库与追踪。
排空超时后的取消依赖 handler 配合，超过 Pod 窗口仍由 kubelet 终止。突然断电、
broker 断连或在确认前中断仍可能重投，handler 和 event_id 账本继续承担幂等责任。
上述退出流程的契约/回归用例已于 2026-12-18 运行通过；真实 Pod 终止排空与 broker 重投仍待集群演练。

发布摘要同时纳入 Deployment/StatefulSet 实际引用的已渲染 ConfigMap 内容，覆盖
envFrom、单个环境变量、init container、普通卷和 projected 卷。即使镜像及 ConfigMap
名称不变，配置变更也会触发滚动；只改无关 ConfigMap 或其标签、注释不强制重启。
摘要限定同一命名空间，仅使用本次清单中的 ConfigMap，不读取外部 Secret 内容。
外部 Secret/ConfigMap 的轮换仍按各组件的热加载或人工重启流程处理。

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
  env ENV_FILE="$lkm_env_file" sh tools/k8s/gen-secret.sh | kubectl apply -f -
```

生产注入仍需可读取的 RS256 PEM 文件；可用 `JWT_PRIVATE_KEY_PATH` / `JWT_PUBLIC_KEY_PATH`
指定生成 Secret 时读取的位置。不要保存或提交渲染出的 Secret 明文。

### PostgreSQL 启动与备份

容器显式执行 `postgres/start.py` 启动 Patroni，配置来自同目录的 `patroni.yaml`，
不依赖镜像默认 postgres 入口或 Spilo 环境变量。身份和密码由 `PATRONI_*` 注入。
生产首次 bootstrap 开启严格同步复制 1 个 standby，kind 关闭同步模式。
这些是首次 bootstrap 的 DCS 配置，已有集群修改同步策略必须使用 Patroni 的配置接口，
修改文件和重启不会覆盖已有 DCS 设置。模式依据 [Patroni 配置说明](https://patroni.readthedocs.io/en/latest/yaml_configuration.html)。

初始化 SQL 通过 psql stdin 执行，密码用 psql 字面量变量转义，失败会中止初始化。
建库过程不等待 S3，避免数据库首启与 MinIO 建桶相互等待。探针使用 Patroni REST 的
readiness/liveness；生产三副本使用 Longhorn 50Gi 卷并强制分散到三个节点。
旧版默认 postgres 入口不能直接切成受管集群，发布入口会要求先规划接管或备份恢复。

pgBackRest sidecar 与数据库共享数据卷、Unix socket 和工作目录，使用本地连接。
每分钟重新判定 primary，成功全量备份后等待一天再备份；失败不会等待一天。
切主后新主可以接手，备份及过期清理失败写入 stderr。
备份监督器把 TERM/INT 转发给独立进程组，包括 shell 与 pgBackRest 子进程；
等待 90 秒后仍未退出则强杀整个进程组，再最多等待 5 秒回收，保留 PostgreSQL Pod
120 秒终止窗口内的清理余量。启动子进程或指标线程失败时也会关闭已创建的资源。

备份容器通过同进程监督器的 `:9790/metrics` 导出数字状态，Prometheus 使用
`postgres-headless` 逐 Pod 抓取。状态原子写到共享的 backup-work 卷，sidecar 重启保留
最近成功时间、失败计数，Pod 重建后重新开始。记录状态失败不会停止实际备份。
规则 `lkm-postgres-backup.yml` 覆盖抓取失败、状态无效、角色未知、无首次成功备份、
26 小时未成功备份、运行超过 6 小时、循环停滞和保留清理失败。
同时采集 `pg_stat_archiver` 的归档计数及最近成败时间，主库持续归档失败会独立告警。
数据目录通过文件系统容量接口报告总量及当前用户可用空间，低于 15%/5% 分别告警；
无法读取统计也会告警。它反映 Pod 可见文件系统，不替代 Longhorn/Ceph 的底层容量监控。
这些时间是默认告警阈值，需结合数据规模和备份窗口调整。
Exporter 只导出备份与系统统计，不导出业务数据或 S3 凭据，也不证明备份可恢复；
实际恢复演练仍需执行。Prometheus/Alertmanager 在本栈默认关闭，启用并配置接收方后才会投递告警。

固定的 Timescale 镜像包含的 pgBackRest 不能直接对当前 HTTP S3 端口发请求，
因此专用 `minio-backup:9443` 通过每个 MinIO Pod 的 TLS 代理接入本地 S3。
PG 容器只挂载 `lkm-minio-backup-tls` 中的 `ca.crt`，验证服务证书和名称，
私钥仅提供给 MinIO 备份代理。普通应用仍访问 `http://minio:9000`。
首次手工部署使用 `gen-backup-tls.sh`，生产也可由现有 PKI 提供同名 Secret。
备份代理发现证书变化后重新加载，CA 轮换需先规划新旧信任的重叠窗口。

### MinIO 与文件扫描

沿用 StatefulSet 部署，三个 MinIO Pod 各挂 3 个 20Gi 网络卷，共 9 个卷。
显式设定一个 9-drive erasure set 和 EC:4，数据片为 5，写 quorum 为 5。
损失一个节点的三盘和额外一盘后仍剩 5 盘。原计划的三节点各两盘不足以提供这个写入容错，
因此增加到每节点三盘，逻辑总容量 180Gi、标准 EC 下名义数据容量约 100Gi，
Longhorn 的复制、快照和文件系统开销另计。
容错推导参见 [MinIO erasure quorum](https://docs.min.io/aistor/operations/core-concepts/erasure-coding/)，
实际版本及存储驱动仍需真实故障演练。

`minio-headless` 发布未就绪节点的 DNS，供集群发现；客户端 Service `minio` 仅路由
就绪 Pod。建桶使用独立的 mc 镜像和每次发布重建的 Job。
旧 headless 客户端服务、原六盘 pool 或不同存储类不能原地改成当前拓扑，
发布入口会在变更前停止。应新建目标 pool/集群后迁移对象，不能删除旧卷后强行启动。
生产 ClamAV 两副本分散到不同节点，签名目录仍各 Pod 独立，重建时需重新下载和加载。

### 网关证书与通话

APISIX 生产两副本强制分散节点，保留 PDB，并在退出前等待摘流后优雅退出。
共享限流使用 `redis.lkm.svc.cluster.local`，避免 Lua DNS 对短名的解析差异。
外部 LB 仍需按 `externalTrafficPolicy: Local` 保留源 IP；终止连接的上游代理需另外配置
受信来源，不应无条件信任客户端提交的转发头。Redis 异常时网关的粗粒度计数仍按已有
allow_degradation 策略降级，应用侧鉴权和防爆破继续决定是否拒绝请求。

每个渲染 sidecar 默认每 30 秒观察挂载证书、公钥及模板变化，变化后重渲染；
6 小时周期刷新保留。实际证书加载还需等待 Secret 投影及 APISIX 的 YAML provider。
可选 `rabbitmq-tls` 入口创建 cert-manager Certificate/Issuer，公网证书引用已经配置好的
`letsencrypt-prod` ClusterIssuer，内部备份证书由命名空间 CA Issuer 签发。
使用前安装 cert-manager，并将组件内 Certificate 的域名、网关挂载目录及生产域名配置
同步改成真实站点。使用 DNS-01 或现场可达的挑战入口，仓库不配置外部 DNS 服务账号。

使用 cert-manager 时不再运行两个手工证书生成器，避免覆盖受管 Secret。
内部 CA 的引导根可由组件创建；已有内部 PKI 可替换这些 Issuer 配置。
发行流程为 `python3 tools/k8s/release.py rabbitmq-tls --bundle /tmp/release-bundle.json --apply`，镜像由发布清单中的 digest 固定。
该入口已于 2026-12-18 通过 `kubectl kustomize` 渲染；集群证书续签及两份网关的实际 TLS serial 仍待演练。

LiveKit 生产配置直接使用 [官方 Sentinel 字段](https://github.com/livekit/livekit/blob/master/config-sample.yaml)，
共享 core Redis，信令经 `wss://community.example` 的 `/rtc` 转发；站点域名变更时同步改
`LKM_LIVEKIT_PUBLIC_URL`。媒体 TCP 7881/UDP 7882 直接到 ICE 宣告的节点地址，
需保证每个节点公网地址、NAT 映射和防火墙可达，普通 HTTP LB 不能代替媒体通道。
生产开启 STUN 公网 IP 发现；私有网络可按现场调整 `rtc.use_external_ip`。
API key 与至少 32 字符的 secret 由同一 Secret 供 backend 和 SFU 使用，发布入口会核对。
Pod 最多预留一小时退出时间供连接排空，超出窗口或节点直接故障时仍依赖客户端重连。

### RabbitMQ 集群与凭据

rabbitmq overlay 使用 3 节点 Cluster Operator 集群，硬反亲和保证每个节点只放一个
本集群的数据 Pod。每个 Pod 使用 5Gi Longhorn 卷，部署前可改为其他网络块存储类。
内存 request/limit 均为 2Gi，PDB 至少保留 2 个 Pod。配置默认 quorum 队列，
应用也显式声明 quorum，已有 classic 队列不会因此转换。

凭据通过 `spec.secretBackend.externalSecret` 引用 `rabbitmq-user`，不使用
`additionalUsers`。接口以 [Cluster Operator v2.10.0 类型定义](https://github.com/rabbitmq/cluster-operator/blob/v2.10.0/api/v1beta1/rabbitmqcluster_types.go)
为基线，现场 Operator/CRD 需支持此字段。Secret 包含同源的 `username`、`password`
和 `default_user.conf`，最后一个键由 Operator 挂载给 RabbitMQ，不能遗漏。

`gen-secret.sh` 需要 Python 3 标准库辅助生成这些字段。设置
`RABBITMQ_DEFAULT_USER`（默认 lkm）和 `RABBITMQ_DEFAULT_PASS`，可省略
`LKM_RABBITMQ_URL`，脚本会对用户名、密码进行 URL 编码并生成内部 AMQP 地址。
若提供 URL，账号密码必须一致，主机须为本命名空间的 rabbitmq Service、端口为
5672、vhost 为 `/`。应用与 KEDA 读取 `lkm-secrets` 的同一对凭据。
这套 overlay 使用内部明文 AMQP，自定义 TLS/外部 broker 需另行调整清单与 KEDA。

为避免 RabbitMQ 行式配置解析改变值，K8s 生成器将用户名限定为字母、数字和
`._~-`，密码限定为字母、数字和 `._~!@$%+/:=-`。不接受空白、换行、引号、反斜线和
`#`。密码应使用足够长度的随机值，连接串中的特殊字符需要百分号编码。
凭据缺失、格式不支持或 URL 不一致时，在输出第一份 Secret 前失败，不输出部分凭据。
Pulsar/kind 未配置 RabbitMQ 时可省略该密码，此时不生成 `rabbitmq-user`。

发布入口在提交基础设施前核对两个 Secret 的 RabbitMQ 字段。缺失、不一致、
现有集群使用其他凭据来源、现有数据卷不是目标存储类时停止，不自动更换账号或存储。
这里核对的是 Kubernetes 中的声明值，不会登录 RabbitMQ 验证已有用户的实际密码。
`default_user.conf` 用于初始化，修改 Secret 不等于轮换持久化 broker 中已有用户的密码。
旧集群迁移和密码轮换需要先规划 RabbitMQ 用户更新，再协调更新两个 Secret 与应用 Pod。
保留 Erlang cookie 和数据卷，避免把删除集群当作凭据修复方式。

根目录 `tests/test_rabbitmq_credentials.py` 和扩展的 `tests/test_k8s_release.py`
已于 2026-12-18 运行通过；三节点容错、publisher confirm、重连及在途消息仍待故障演练。Pulsar 与 RabbitMQ 之间不会自动迁移队列，切换前需停写并排空积压。

### 共享博客仓库与头像

backend、默认 worker 和三个积分 worker 将同一个 `lkm-backend-data` 卷挂到
`/data`。生产使用 Longhorn ReadWriteMany，kind 使用默认存储类的 ReadWriteOnce。应用容器的卷组为
`10001`。若存储驱动不处理 `fsGroup`，需在存储端为该组授予目录写权限。
多副本上线前应在不同节点分别确认对同一仓库的读写权限。
已有 PVC 的存储类和访问模式不能原地替换，发布入口会要求先迁移数据。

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

### Redis 主端点切换

生产三套 Redis 各有 2 个数据 Pod 和 3 个 Sentinel。每套数据 Pod 强制按主机分开，
三个 Sentinel 强制分散到三个主机；选择器包含实例名和角色，不限制不同套之间共用节点。
因此需要至少 3 个满足资源和调度条件的工作节点。节点减少时允许 Pod Pending，
不通过把同套 Sentinel 挤到一台机器来伪装完整拓扑。
Sentinel Deployment 的默认滚动策略会先创建额外副本，硬反亲和在恰好三个节点上
可能阻止该副本调度。维护前可增加第四个可调度节点；只有三个节点时，须安排逐个
重建 Sentinel，确认剩余两个仍有 quorum、替换副本就绪后再处理下一个。
重建使用遵守 PDB 的驱逐操作，不能整组删除 Pod。发布入口不自动执行这类驱逐。

每个数据 Pod 分配一个 10Gi RWO PVC，默认 `storageClassName: longhorn`。
共六个 PVC，逻辑容量为 60Gi，存储系统的复制和快照另占空间。
若已有 Ceph RBD 等网络块存储，发布前修改
`overlays/prod/redis-sentinel.yaml` 的三处 StorageClass，不能使用 node-local 存储。
PVC 开启 `keepAfterDeletion`，删除 RedisFailover 后需单独处理保留卷。
持久化与调度字段依据 [Operator v1.2.4 CRD 类型](https://github.com/spotahome/redis-operator/blob/v1.2.4/api/redisfailover/v1/types.go)，
现场的 Operator 和 CRD 应使用匹配版本。

三套均开启 AOF、每秒刷盘。Redis 内存限制 1Gi，`maxmemory` 512Mi，为复制和持久化
留出余量。三套均不驱逐键，内存达到上限会拒绝需要分配内存的写入；cache 的
CAS 版本和失效代次不能被提前驱逐，缓存回填失败时读取回落 PostgreSQL。
生产 overlay 已启用缓存分流：`user:snap/content/articles/columns/qa/exam/points:balance/
points:leaderboard/moderation:rules/feed/follow/ver` 前缀走 redis-cache；锁、会话、限流、
计数、Bloom 和 pub/sub 仍走 redis-core。缓存及同事务中的失效标记使用同一客户端。
kind 保持单 Redis，不启用第二后端。

Centrifugo 在生产启用两个副本，kind 启用一个副本并使用普通 Redis 地址。
两种部署均校验聊天密钥；生产仍要求至少两个副本。允许的浏览器来源在各 overlay 的
`site-identity.yaml` 中配置，生产换域名时需同步更新。
来源列表使用[官方配置格式](https://centrifugal.dev/docs/server/configuration)：以空格分隔。

WebSocket 好友在线状态采用每实例、每用户的独立租约，心跳只续期自己的成员。
实例故障后的成员最长 90 秒失效，不会被其他实例保活；Redis 丢键后，各存活实例
在后续心跳中重建自己的租约。新版使用独立键，滚动期间不读取旧版计数；升级窗口内
只连接旧版实例的用户可能短暂显示离线。
Sentinel 的主观下线阈值为 5 秒，failover-timeout 为 60 秒；这些参数不等于故障恢复 SLA。
Redis 异步复制和每秒刷盘仍可能丢失最近写入，不能据此承诺跨切主的锁强一致或 RPO=0。

**旧临时卷升级需先迁移。** 发布入口会在提交基础设施前读取三套现有 StatefulSet，
发现没有目标 PVC 模板，或卷名、StorageClass、访问模式、容量模板不一致时停止。
不会为了使 CR 生效自动删除 StatefulSet 或数据。新增 PVC、换存储类、改卷名和扩容
都应单独规划，不能只改 RedisFailover 后期待 Operator 完成迁移。
将当前 Redis 的数据备份并恢复到新建的持久化实例，或采用 Operator 支持的
[bootstrapNode 复制迁移](https://github.com/spotahome/redis-operator/tree/v1.2.4#bootstrapping-from-pre-existing-redis-instances)。
切换前暂停所有写入方及选主、锁任务，确认数据追平，再统一切换应用 Sentinel 配置和
主端点控制器的 Sentinel 地址。锁和租约还需安排原持有者退出，避免新旧集群同时发放租约。
迁移完成并确认旧实例无写入后，再单独回收旧工作负载和卷。

prod/rabbitmq 用 Sentinel 发现主节点，控制器维护无 selector 的 `redis` Service
对应的 Endpoints。每轮重新发现主地址，并向目标请求 `ROLE` 确认它仍为 master，
只接受合法 Pod IP 和端口。端点未变化时不重复写入，变化时使用资源版本防止覆盖并发修改。
控制器无权创建或修改其他 Endpoints，对象由生产清单预建。

控制器单副本、Recreate 更新，避免滚动时出现两个写入方。发现失败立即取消就绪，
距离上次成功超过 `MAX_STALE_S`（默认 15 秒）后尝试清空端点，恢复发现后重新发布。
进程刚启动且无法发现主节点时也会撤下旧地址。15 秒是撤下的触发阈值，实际完成时间
还受轮询间隔、网络超时和 API 可用性影响。Kubernetes API 不可达时无法撤下旧地址，
应结合控制器日志和网关 Redis 错误排查。存活探针只检查循环心跳，不因依赖故障反复重启。

kind 使用单 Redis 和带 selector 的 Service，不部署此控制器。升级旧 kind 环境时，
发布入口会先等待带本项目标签的遗留控制器 Deployment 删除，再提交 selector Service。
直接 apply 不会自动清理已经移出清单的旧控制器，应使用发布入口。

根目录 `tests/test_redis_master_controller.py` 和 `tests/test_k8s_release.py` 已于
2026-12-18 运行通过。集群验收仍需按演练手册覆盖杀主、旧主降级、Sentinel 不可达、
API 暂时不可达及恢复，并观察网关连接复用期间的限流行为。
持久化验收还需覆盖数据 Pod 跨节点重建后恢复 AOF、同套 Pod 的节点分布、
删除 CR 后 PVC 保留，以及维护时 Operator 生成的 PDB 是否阻止同时驱逐多数 Sentinel。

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
| 组件覆盖 | 有 Centrifugo 和 ClamAV，未交付 Infisical、shipyard 部署单元 |
| 可选组件 | 搜索、监控、Bot 等以默认 0 副本表达，Prefect 常驻 |
| TLS | 使用 `lkm-tls` Secret；集群内未交付 certbot 自动签发/续期 |
| DNS | 网关使用 CoreDNS 与上游 FQDN；普通客户端可通过 namespace search domain 解析短名 |
| 日志 | Vector DaemonSet 读取 `/var/log/pods` 的 CRI 日志 |
| 应用探针 | backend/auth 使用 exec + urllib；worker 没有独立探针 |
| broker 探针 | Pulsar broker 与初始化 sidecar 都通过探针后 Pod 才就绪；租户/namespace/schema 未初始化不会放行发布 |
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
   覆盖 PG 各库、MinIO、backend PVC 与其他启用组件，实际演练恢复。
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


## 双镜像发布清单与 CI

该发布链路现已扩展为 service/auth/bot 三镜像，保留原章节链接。Bot 数据搬迁、共享配置、
插件恢复接口和待执行验收见 [Bot 高可用交付](../../docs/operations/BOT_HA.md)。

根仓库的手动 `Platform release` 工作流负责生产交付，限主分支和 RabbitMQ HA 入口。
根契约门禁和 service/auth/bot 固定 gitlink 的源码/schema 测试通过后，才进入 production
环境构建三个独立镜像并调用本目录的发布器。CI 发布并发不取消已运行的实例，集群内仍
由 owner/UID 发布锁互斥。service 的旧镜像更新旁路已移除。

发布所需仓库变量及环境 Secret 见 [部署手册](../../docs/deployment/DEPLOYMENT.md#后端-ci-生产部署)。
当前清单为 schema_version 2，记录根/service/auth/bot 提交、overlay 及三个完整镜像 digest，不包含
凭据。生成、预览和发布示例（仅为操作说明，本轮未执行）：

```sh
python3 tools/k8s/release_bundle.py --overlay rabbitmq \
  --service-image 'registry.example/lkm-service@sha256:<64位摘要>' \
  --auth-image 'registry.example/lkm-auth@sha256:<64位摘要>' \
  --bot-image 'registry.example/lkm-bot@sha256:<64位摘要>' \
  --output /tmp/release-bundle.json
python3 tools/k8s/release.py rabbitmq --bundle /tmp/release-bundle.json
python3 tools/k8s/release.py rabbitmq --bundle /tmp/release-bundle.json --apply
```

先检出选定根提交和对应子模块。生成与消费清单时均核对 gitlink 与实际 HEAD，并拒绝
未提交的根源码或三个构建上下文；清单应放在 checkout 外。镜像映射同时覆盖迁移 Job、
应用及引用同一镜像的 init container。其他基础设施镜像保持 overlay 中的版本。
生产 `--apply` 必须带 bundle；kind 本地验证入口与只读 `--status` 保持独立。

发布完成意味着初始化、三条迁移、新工作负载和 RPS 采集门禁全部通过；构建/推送成功
本身不代表已部署。失败可能保留已完成迁移及基础设施变化，重试仍走同一套互斥和门禁。
归档用于追溯与重发，不会回退数据库；代码回滚须另行确认当前 schema 的兼容性。
工作流契约、指标监听、控制器交接等回归用例已于 2026-12-18 在本地运行通过；工作流真实 CI 运行、镜像构建推送与集群发布仍需在流水线和集群验证。
