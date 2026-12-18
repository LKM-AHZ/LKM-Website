# LKM 平台高可用与横向扩展设计

- 日期：2026-12-11
- 状态：范围已确认，待批准
- 范围：新集群直接部署；容忍任意单节点宕机；同时支撑多副本并发；含 bot 面板与 LiveKit 的零停机 SLA

## 1. 意图与为什么

当前部署是「无状态设计 + 单副本落地」：backend/auth 的主体状态已外置到 PG/Redis/MQ/MinIO，
但部署清单固定 `replicas: 1`，依赖全部单实例，backend 还依赖 RWO 共享卷和进程内缓存。
目标是把整套用户面变成：

1. 任意一个节点宕机，用户面不中断（可容忍秒级抖动，不可容忍不可用）；
2. 同构地增加副本即可提升并发，不需要改架构；
3. 数据在单节点故障下不丢（已提交写入 RPO=0）。

这不是一次代码重构，而是「依赖层 HA + 应用层去单副本假设 + 运维演练」三部分组成的平台工程。

### 1.1 部署档位（节点数 1 → N）

| 档位 | 节点数 | 能力 |
|---|---|---|
| 单机档 | 1 | 全栈可用，所有组件单副本；**不具备**节点故障容忍，不承诺 SLA |
| HA 档 | ≥3 | 本文档全部 HA 目标；控制面与业务混部，靠反亲和/资源预留保证副本分散 |
| 扩展档 | ≥4 | 控制面可与业务分离；HPA 上限更高 |

「任意单节点宕机不影响服务」只在 HA 档及以上成立；单机档复用同一批清单，但把
多副本依赖缩到 1，通过配置区分，不维护两套架构。

## 2. 目标 / 非目标 / 反目标

### 目标

- APISIX、backend、auth、workers、PG、Redis、RabbitMQ、MinIO、ClamAV 在单节点故障下继续服务。
- bot 面板与 LiveKit 通话纳入零停机 SLA（已确认）；聊天在 Centrifugo 上线后纳入，
  迁移期间 Tinode 保持单副本、不承诺 HA（已决定直接切 Centrifugo）。
- 写入路径在 PG 同步复制下 RPO=0；读路径允许秒级重连抖动。
- backend/auth/bot 可按副本水平扩，支持 HPA；worker 可按消费 lag 扩。
- 迁移、指标、定时任务在多副本下不重复、不竞态。
- 提供可重复的故障演练与压测验收标准。

### 非目标（本轮）

- 跨机房 / 可用区容灾；目标是单机房内单节点故障。
- 地理多活、双写、流量染色。
- 全量可观测性平台 HA（Prometheus/Grafana/SigNoz 单点可接受，只影响观测不影响业务）。
- 非用户面组件的零停机：Prefect、ClickHouse、Vector 节点故障只允许延迟/暂停。

### 反目标

- 为了「看起来 HA」把所有组件都做成多副本，却没有故障切换演练与数据校验。
- 保留共享可写文件卷 + 多副本写同一份 git 仓库这类伪无状态方案。
- 用粘滞会话掩盖进程内状态；本系统不需要粘滞会话，也不应引入。

## 3. 当前事实（审计结论）

### 3.1 已有优势

- access token 为 RS256 JWT，验签无状态；refresh token 哈希入 PG、一次性轮换。
- 限流、锁、计数、缓存失效走 Redis（`app/db/migration_lock.py`、`app/user_cache_events.py`）。
- WebSocket 通过 Redis `psubscribe ws:*` 跨进程扇出（`app/ws/manager.py`）。
- outbox relay 有 Redis 租约选主；worker 消费是 Pulsar `Shared` / RabbitMQ 竞争消费，且消息有
  event_id 账本或 DB 约束兜底。
- RabbitMQ 队列已声明为 quorum（`app/bus/transports/rabbitmq.py`）。
- 对象存储已支持 S3/MinIO，预签名直传不经过应用进程。

### 3.2 硬卡点

| 层 | 卡点 | 位置 |
|---|---|---|
| 部署 | backend 固定 1 副本 + Recreate + RWO `/data` | `deploy/k8s/base/app/backend.yaml:32-39,109-127` |
| 部署 | auth 固定 1 副本；k8s 清单误用 `lkm-service` 镜像跑 `auth.main`（service 镜像不含 auth/） | `deploy/k8s/base/app/auth.yaml:44,51` |
| 部署 | lkmbot 0/1 副本 + Recreate + RWO + SQLite 单写者 | `deploy/k8s/base/app/lkmbot.yaml:7-9,40-42` |
| 部署 | APISIX 1 副本；自建集群无外部 LB | `deploy/k8s/base/gateway/apisix.yaml:47` |
| 应用 | 每个 backend/auth 副本在 lifespan 里跑 schema 初始化/迁移 | `LKM-service/app/main.py:110`、`LKM-auth/auth/main.py` lifespan |
| 应用 | `/metrics` 无 multiprocess；`metrics_relay` 每个 API 副本重复累加远端快照 | `app/metrics_relay.py:196-248` |
| 应用 | 权限负缓存 60s 在进程内 | `app/permission_http.py` |
| 应用 | auth 头像默认 local 存储，且 compose 容器未挂数据卷 | `LKM-auth/auth/config.py:478`、`auth/service.py:83` |
| 应用 | 存量文件迁移与归档仍依赖共享 `/data`；博客已调整为 PG 正文和版本 | `docker-compose.yml:712,790-793` |
| 依赖 | PG/TimescaleDB 单实例、无副本 | `deploy/k8s/base/infra/postgres.yaml:31` |
| 依赖 | Redis 单实例，承担锁/限流/WS/缓存/选主 | `LKM-service/app/redis.py` |
| 依赖 | 消息总线单 broker（k8s Pulsar standalone；compose RabbitMQ 单容器） | `deploy/k8s/base/infra/pulsar.yaml:61`、`overlays/rabbitmq/rabbitmq.yaml` |
| 依赖 | MinIO 单实例 | `deploy/k8s/base/infra/minio.yaml` |
| 依赖 | Tinode 单实例；其集群 failover 为实验特性 | `deploy/k8s/base/infra/tinode.yaml:37` |
| 依赖 | ClamAV 单实例；不可用时上传 fail-closed | `docker-compose.yml:641-659` |

## 4. 目标架构

```
                    MetalLB / 现有硬件 LB + VIP
                              │
                  APISIX ×2（反亲和, PDB）
                              │
        ┌──────────────┬──────┴───────┬──────────────┐
        │              │              │              │
   backend ×3     auth ×3        workers ×2+      bot ×2
        │              │         （每订阅）          │
        └──────┬───────┴──────┬─────────┬───────────┘
               │              │         │
   PostgreSQL HA ×3    Redis HA（master+replica+3 sentinel）
   TimescaleDB+pgBackRest  core / cache 两套实例
               │              │
        RabbitMQ ×3 quorum   MinIO 分布式（≥3 节点 / 6 盘）
               │              │
          ClamAV ×2      Tinode 单副本（过渡）→ Centrifugo ×2+
                         + LiveKit 多节点
```

### 4.1 入口

- APISIX 使用 `Deployment` 2 副本、按节点反亲和 + `PodDisruptionBudget(minAvailable: 1)`。
- 外部入口提供两种可选实现（部署时按现场二选一，不叠加）：
  - A：MetalLB L2 模式提供 `LoadBalancer` VIP（裸机优先）；
  - B：现有硬件/云 LB → 集群，APISIX 用 NodePort 或 ClusterIP + 前置转发。
  两种方式都必须满足下面的客户端 IP 约束。
- APISIX 保持 standalone 声明式 YAML，每个 Pod 自带 render sidecar；证书从 Secret 渲染。
- 客户端真实 IP：
  - 方案 A 用 `externalTrafficPolicy: Local`，APISIX 只调度到可拥有 VIP 的节点；
  - 方案 B 由前置 LB 透传 PROXY protocol（或只信任已知代理的 XFF）；
  - 禁止默认 `externalTrafficPolicy: Cluster`，否则 kube-proxy SNAT 会让所有请求共享一个
    `remote_addr`，限流退化成全局桶。
- 登录限流从 `policy: local` 改为 Redis 共享计数（APISIX `limit-count` 的 redis policy），否则
  扩网关等于把阈值放大 N 倍。应用层账号级限流保持现状。
- APISIX 3.9 的 `limit-count` Redis policy 不支持 Sentinel 发现，需要一个**稳定的主节点
  端点**：部署 `redis-master-proxy`（HAProxy + Sentinel 感知）或由控制器维护指向当前
  master 的 Service；否则 Redis 切主后网关限流失效，需明确降级策略。
- 灰度/滚动期间用 `preStop` + 连接 draining；不启用对非幂等方法的网关自动重试。

### 4.2 应用层

- backend/auth 目标 3 副本；每 Pod `LKM_WEB_WORKERS=1`，用 Pod 副本而不是进程数扩，
  避免每进程各跑一份 lifespan/指标。
- `topologySpreadConstraints` 按节点打散；PDB；`terminationGracePeriodSeconds: 30`，
  `preStop` sleep 10s，让 Service 先摘流量。
- HPA：backend 3→10、auth 2→6，按 CPU + RPS 扩；worker 按消费 lag 扩。
  实现阶段在 RabbitMQ HA 入口使用 KEDA 为 backend/auth 生成同名 HPA，组合 CPU 与
  Prometheus RPS 触发器；基础 kind/prod 保留 CPU HPA。旧 HPA 必须显式交接，不能并存。
- 迁移移出 lifespan：
  - 新增 `migrate-biz` Job（业务链）与 `migrate-auth` Job（auth 链），在 rollout 前执行；
  - k8s 设置 `LKM_USE_ALEMBIC=true`，并新增「启动时不迁移、只校验 schema」模式；
  - readiness 保持依赖就绪语义，schema 未就绪不接流量。
- 修复 k8s auth 镜像：使用 `lkm-auth` 镜像，或构建合并镜像；当前清单不可运行。
- auth 头像存储改为 S3/MinIO（`LKM_STORAGE_BACKEND=s3`），去掉本地盘状态。
- 权限负缓存：缩短到 ≤5s，或复用 Redis 失效通道；接受短暂一致窗口但写进文档。

### 4.2.1 发布与迁移顺序

- 旧 Pod 与新 schema 会在 rollout 窗口内共存，迁移一律采用 **expand/contract**：
  先加列/加表/加索引 → 发布兼容代码 → 再删旧结构（至少隔一个 release）。
- 两个迁移 Job 的执行顺序：先 auth 链、后业务链（backend 会开 auth 库只读会话）；
  两者都成功后才滚动 app。
- 两个仓库独立发版，但发布时必须固定同一 release 组合（backend 镜像 + auth 镜像）；
  compose 的 auth 镜像与 k8s 清单必须一致（当前 k8s 清单误用 service 镜像，本方案修复）。
- 禁止回滚已前进的 schema：回滚只回代码，数据库保持向前兼容；破坏性迁移必须拆成两次发布。
- 现有 CI 只跑契约测试、镜像靠手工；本方案需要补一条镜像构建/推送/固定 tag 的发布流水线。
  实现阶段已写入根仓库手动发布工作流：固定根与两个 gitlink，经过源码/契约门禁后构建
  独立 service/auth 镜像，以 digest 发布清单调用统一发布器。service 原先直接更新镜像
  的旁路已移除。以上代码尚未执行检查、构建或集群验证。

### 4.3 数据与存储

**PostgreSQL / TimescaleDB**

- 3 节点 Patroni 集群（含 primary + 2 副本），使用 `timescale/timescaledb-ha` 镜像以保留
  完整 TimescaleDB 功能（连续聚合等；CNPG 自带 Apache-2 版不含 caggs）。
- DCS 使用 Kubernetes API（Patroni 原生支持），不额外部署 etcd。
- 同步复制 1 个 standby：单节点故障 RPO=0；故障切换由 Patroni 完成。
- pgBackRest 备份到 MinIO；定期恢复演练。
- 连接数：3 backend + 3 auth 副本按 `10+20` 池估算接近 PG 默认上限。先调高
  `max_connections` 并收紧池；并发上来后再加 PgBouncer（验证 asyncpg prepared statement 兼容）。
- 读副本：GraphQL/列表读可走只读副本是后续吞吐优化，本轮不做应用层读写分离。

**Redis**

- 1 master + 1 replica + 3 Sentinel；应用客户端改为 Sentinel-aware（service/auth 各自的
  `redis.py` 一处集中修改，保留单 URL 兼容）。
- 拆两套实例：`redis-core`（锁、限流、WS、presence、选主）与 `redis-cache`（L2 缓存），
  用现有 `redis_url_secondary` 前缀路由实现，避免缓存抖动影响锁与限流。
- Redis 故障语义保持现状：auth 限流 fail-close；service 锁 fail-open 但有 Redis 才有多副本
  WS/选主，生产必须确保 Redis 可用。

**存储底座**

- 默认部署 **Longhorn**（自建集群轻型选择）：块卷跨节点复制 2 副本，节点故障后可在其他节点
  重新挂载；RWX 由 Longhorn share-manager（NFS）提供。
- 若集群已具备 Rook-Ceph，则用 Ceph RBD + CephFS，能力等价，不重复部署两套。
- 禁止使用 node-local `local-path` 作为 HA 组件卷：节点死后 Pod 会永久 Pending。

**共享文件**

- backend `/data` 与 Tinode media 放 RWX（Longhorn share-manager / CephFS）。
- 博客正文与追加式版本统一存 PG，保存/恢复/发布使用版本 CAS，移除 Git 与仓库锁；存量文件迁移源保留共享卷，备份/归档迁到 MinIO 生命周期策略。

**MinIO**

- 部署分布式 MinIO，保持至少 3 个节点。实现阶段发现原 3 × 2 盘不能在损失
  1 节点 + 1 盘后继续写，因此清单改用 3 × 3 盘、单 9-drive erasure set、EC:4。
  数据片及写 quorum 均为 5，损失一节点三盘及额外一盘后仍剩 5 盘。
  沿用既有 StatefulSet；旧 pool 必须单独迁移对象，不能原地增改 erasure 拓扑。
- 优先使用每节点直挂数据盘（MinIO 自带 EC）；若只有 Longhorn，则用复制 2 的 RWO 卷，
  接受一定的写放大。
- 预签名公共 endpoint 指向网关 VIP；桶初始化保持 Job。

**消息总线**

- k8s 生产路径统一到 RabbitMQ 3 节点集群（官方 Cluster Operator），quorum 队列已就绪；
  Pulsar 保留为可选开发路径。理由：Pulsar 3 broker + 3 bookie + ZK 的运维面显著更大，
  而现有代码已支持 RabbitMQ quorum。
- 发布端保持 confirm；消费端竞争消费；outbox 选主不变。

**其他依赖**

- ClamAV：2 副本 Deployment，独立签名卷；上传路径 fail-closed 语义不变。
- Tinode：**已决定直接迁移 Centrifugo**（见
  `2026-12-11-centrifugo-chat-migration-design.md`），不做 3 节点过渡；迁移期间
  Tinode 保持单副本、聊天不在 HA SLA 内，Centrifugo 上线后纳入并下线 Tinode。
- Tinode media：过渡期单副本不影响；迁移后附件继续走 MinIO，不再使用 Tinode media。
- LiveKit：已确认在 SLA 内，部署多节点（Redis 协调房间）+ 每节点 UDP 端口；
  前置 LB 需支持 UDP 或直接暴露节点端口。
- Prefect / ClickHouse / Vector / Prometheus / Grafana / SigNoz：允许单点，节点故障只影响
  cron 与观测，不影响用户面。

### 4.4 指标与一致性

- 每 Pod 一个进程后，Prometheus 改为 Pod 级服务发现（headless Service / k8s_sd），
  不再抓单个 `backend:8000`。
- `metrics_relay` 的聚合改成 Redis 租约选主：只有一个 API 副本把 worker/auth 快照累加进
  自己的 Counter，避免多副本重复计数；leader 故障后秒级接管。
- 监控抓取目标、告警规则同步覆盖新副本拓扑。
- 自动扩缩底座：安装 metrics-server + kube-prometheus-stack（或 Prometheus Operator），
  HPA 的 RPS 指标来自 APISIX 指标或应用 `/metrics`；worker 按队列 lag 扩，使用 KEDA
  （RabbitMQ scaler）或 Prometheus Adapter。缺这层则 HPA 不可实现。

### 4.5 吞吐（多并发）

- 扩容顺序：先副本（backend/auth/bot/APISIX/worker）→ 再 DB 连接与 Redis 拆分 → 最后读副本。
- worker 每个订阅 2 副本起步，按 lag 扩；outbox 靠租约保持单写。
- bot 面板 HTTP 可水平扩；平台适配器按账号 active-passive，吞吐上限由平台 API 决定，
  不通过堆副本放大。
- APISIX 打开 HTTP/2、keepalive 与合理 worker 数；MinIO 走预签名直传，应用只发券。
- 压测基线使用现有 locustfile（GraphQL），目标在 N-1 容量下仍满足 SLO，再上 HA 故障演练。

### 4.6 bot 面板去状态化（已确认纳入 SLA）

bot 是当前唯一真正的有状态服务，必须重构后才能多副本：

- **存储**：SQLite → PostgreSQL（共享 PG 集群内独立 `lkm_bot` 库）。现有
  `sqlite_insert` 等方言特定写法改方言无关实现，补 alembic 迁移链，做一次性数据搬迁；
  `data/` 不再作为运行期真相，插件/配置进镜像或 RWX，密钥进 Secret。
- **会话与票据**：面板 JWT 保持无状态；`USER_SESSIONS`、限流窗口、SSO 一次性 `jti`
  全部落 Redis（`jti` 用 SET NX + TTL 原子消费）；LiveChat/WebSocket 连接表改 Redis 扇出。
- **平台长连接**：Telegram 轮询 / Lark socket / Discord 每账号只允许一个活跃消费者，
  用 Redis 租约选主；leader 故障后另一个副本接管。Telegram 可优先改 webhook 走网关，
  彻底去掉轮询主从。
- **定时任务**：APScheduler 改为单 leader（Redis 租约）执行，任务本身幂等并带执行账本。
- **部署**：2+ 副本、PDB、反亲和；HTTP 无粘滞，WS 连接按连接落到单个 Pod，
  共享状态后不要求会话亲和。
- **沙箱**：继续使用集群外 Shipyard Bay，不挂 docker.sock；本地 temp 改 RWX/S3。
- **迁移路径**：旧 SQLite 数据导入一次 → 双读校验 → 切 PG → 下线 SQLite。

2026-12-12：上述主体代码和三镜像发布链路已写入。
2026-12-18：本地已运行根 `tests/`（218 passed）、四套 overlay 离线渲染、Bot 独立 PG/Redis
HA 集成与旧库 fixture 迁移/备份恢复演练；尚未连接集群执行部署、真实生产迁移或故障演练，
步骤见 [HA 演练手册](../../HA_DRILL_RUNBOOK.md)。
[Bot 交付与切换说明](../../BOT_HA.md) 列出共享存储、恢复接口和验收边界。
外部消息发送/确认仍有结果未知窗口；可恢复会话只保存显式 JSON 状态，不迁移协程栈。
只有 staging 对账与故障演练完成后，才能将 Bot 纳入生产 SLA。

## 5. 实施阶段

### 阶段 0：前置与清单修复

- 修复 k8s 清单已知问题：auth 镜像、重复 `resources` 键导致 kustomize 渲染失败。
- 入口二选一：MetalLB L2 / 现有硬件 LB；安装 cert-manager（可选）、
  metrics-server + kube-prometheus-stack + KEDA。
- 存储：部署 Longhorn（或复用已有 Rook-Ceph）提供跨节点重挂的块卷与 RWX；
  禁止用 node-local `local-path` 承载 HA 组件。
- 控制面：HA 档至少 3 个控制面/etcd 节点。3 节点档允许与业务混部，但必须做资源预留
  和反亲和；6 节点档可把控制面独立。Patroni 用 Kubernetes API 做 DCS，控制面失去多数派
  会停止续约，因此「任意单节点」包含控制面。
- 节点硬盘满足 MinIO（≥3 节点 × 2 盘）与 PG 副本；单机档跳过上述 HA 前提。

### 阶段 1：依赖层 HA

1. PostgreSQL 3 节点 Patroni + pgBackRest + 恢复演练。
2. Redis Sentinel 拓扑 + 客户端 Sentinel 支持。
3. RabbitMQ 3 节点 quorum（切换 k8s 生产路径）。
4. MinIO 分布式 + 桶初始化 Job。
5. ClamAV 2 副本。
6. 聊天 HA 由 Centrifugo 迁移工作流承担（独立文档）；迁移前 Tinode 单副本，
   不纳入 HA 验收。

验收：逐个 kill primary/replica/sentinel/rabbit 节点/minio 节点/drive，业务保持可用且数据一致。

### 阶段 2：应用去单副本

1. 迁移 Job + 启动期迁移开关；打开 `LKM_USE_ALEMBIC=true`。
2. auth 头像 S3；backend `/data` 改 RWX + git 仓库锁；备份迁 MinIO。
3. metrics_relay 选主；Prometheus Pod 级发现。
4. backend/auth 3 副本、反亲和、PDB、preStop、HPA。
5. worker 2+ 副本。

验收：任意一个 app Pod 被杀，客户端无感或单请求重试成功；HPA 扩缩稳定；指标不重复。

### 阶段 3：入口

1. APISIX 2 副本 + 入口方案 A/B + PDB；确认客户端真实 IP 不丢失。
2. 登录限流改 Redis 共享（含 `redis-master-proxy`）。
3. 证书轮换流程（cert-manager 或 CronJob + Secret）验证。

### 阶段 4：聊天、通话与 bot（SLA 内，必做）

- 聊天：按 `2026-12-11-centrifugo-chat-migration-design.md` 直接切 Centrifugo；
  上线并通过故障演练后，聊天才纳入 HA SLA。
- LiveKit 多节点（Redis 协调）+ UDP 入口验证。
- bot 按 §4.6 重构并扩到 2+ 副本；与阶段 1 并行启动，完成前 bot 仍在 SLA 外。

### 阶段 5：演练与压测

- 单节点 kill、PG 主切换、Redis 主切换、Rabbit 节点、MinIO 节点/盘、APISIX Pod。
- bot 适配器 leader 切换、cron 单例接管；Tinode 节点故障；LiveKit 节点故障。
- 压测：N-1 容量、故障期间错误预算、恢复时间。
- 备份恢复演练：从 MinIO 恢复到新 PG 集群。

## 6. 验收标准

- HA 档（≥3 节点）任意单节点宕机：用户面（含 bot 面板、通话；聊天在 Centrifugo
  上线后）p99 错误率 < 0.1%，恢复时间 < 60s，无手工介入。
- 已提交写入在 PG 同步复制下 RPO=0。
- backend/auth/bot 多副本时，单 Pod 滚动发布不产生 5xx。
- 指标无重复计数；cron 与 worker 任务不重复执行；bot 适配器与 cron 不双跑。
- 压测 SLO（RPS、p95、错误率）由实施前基线确定，至少达到现状 N-1 容量线性扩展。
- 单机档只验收功能可用，不验收节点故障容忍。

## 7. 风险

| 风险 | 影响 | 缓解 |
|---|---|---|
| Tinode 单副本过渡期节点故障 | 聊天中断 | 已决定直接切 Centrifugo；过渡期聊天不在 HA SLA，迁移排期优先 |
| bot SQLite→PG 重构范围大 | 面板上线延期 | 与阶段 1 并行；先迁数据再切读，保留回滚窗口 |
| bot 适配器 leader 切换 | 平台消息短暂中断/重复 | Redis 租约 + 幂等去重；演练主从切换 |
| LiveKit UDP 入口 | 通话不可用 | 入口 LB 支持 UDP 或暴露节点端口；单独演练 |
| TimescaleDB + Patroni 镜像升级兼容 | 迁移/升级失败 | 固定版本、预演升级、保留旧版本库文件 |
| RWX 存储不可用 | blog/附件多副本分裂 | 先确认 StorageClass；否则降级博客、附件改 S3 |
| RabbitMQ 切换 | 事件路径回归 | 保留 Pulsar 双实现，灰度验证 outbox/DLQ |
| 连接数耗尽 | API 5xx | 调 max_connections、收紧池、必要时 PgBouncer |
| 指标选主故障 | 指标缺口 | 只影响观测；租约 TTL 秒级 |
| 控制面单节点 | Patroni 失去 DCS，可能误降主 | 3 控制面/etcd，独立于业务节点；演练包含控制面 |
| node-local 存储 | Pod 无法漂移，HA 失效 | 只用可跨节点重挂的网络块存储；验收时实测重挂 |
| APISIX 不支持 Sentinel | Redis 切主后网关限流降级 | `redis-master-proxy` 稳定端点；演练切主 |
| 手工镜像发布 | 两仓版本漂移 | 补 CI 构建/推送/固定 tag，发布清单锁组合 |

## 8. 部署时确认项（无阻塞性待定）

以下不改变架构，按现场条件选择即可：

1. 入口方案 A（MetalLB）或 B（现有硬件 LB）——两套清单都保留。
2. 部署档位：单机档 / 3 节点 HA 档 / 4+ 扩展档。
3. 存储：默认 Longhorn；若已有 Rook-Ceph 则复用。
4. 证书：cert-manager（有 DNS API 时优先）或 CronJob + Secret。
5. 镜像仓库与 CI 发布流水线的落地位置。

已确认：新集群直接部署（不做旧数据割接）；bot 面板、Tinode、LiveKit 均在零停机 SLA；
消息总线采用 RabbitMQ quorum，Pulsar 保留为开发可选。

## 附录：评审采纳的构建判断

- 外部流量：入口 A/B 二选一，但都必须保真实客户端 IP；禁止默认 Cluster 策略导致 SNAT。
- 存储：Longhorn（或已有 Ceph）提供跨节点重挂块卷与 RWX；禁止 node-local 卷承载 HA 组件。
- 发布：expand/contract，auth 链先迁移，两仓库固定同一 release 组合；补镜像发布流水线。
- 网关共享限流：增加 Sentinel 感知的 `redis-master-proxy` 稳定端点。
- 观测/扩缩：把 metrics-server、kube-prometheus-stack、KEDA 纳入阶段 0，而非假设集群已有。
- bot：纳入 SLA，按 §4.6 改为 PostgreSQL + Redis + 领导者选举。
