# Platform HA Foundation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 让 backend/auth/workers 在 ≥3 节点自建集群上多副本运行，依赖层单节点故障可自动切换，同时保持现有 API/测试行为。

**Architecture:** 先修清单与迁移模式，再替换单实例依赖（PG Patroni、Redis Sentinel、RabbitMQ quorum、MinIO、ClamAV），最后放开应用副本并补指标/存储/网关 HA。聊天 HA 与 bot HA 见各自计划。

**Tech Stack:** Kubernetes/Kustomize、PostgreSQL+TimescaleDB(Patroni)、Redis Sentinel、RabbitMQ Cluster Operator、MinIO Operator、APISIX、Prometheus/KEDA、FastAPI/uvicorn。

**Spec:** `docs/superpowers/specs/2026-12-11-ha-horizontal-scaling-design.md`

**2026-12-11 连续实现记录**：本批继续补齐 Tasks 5、7、10、11、12、13 的运行入口及
回归用例。用户要求先写代码、不运行检查，因此所有新增用例、清单和配置仍待验证。
Tasks 1–4、6 的既有实现保留，补齐 Sentinel 初始化失败/取消时的连接清理。
新增 `rabbitmq-tls` 入口，发布和迁移细节统一见 [Kubernetes 说明](../../../deploy/k8s/README.md)。
代码完成不代表验证或故障演练完成，下方运行步骤继续保持待办。

**本轮续进**：增加关键依赖/证书的发布关卡，使用稳定的配置摘要和实际更新副本判断
Operator 是否已处理本次声明，避免旧 Ready 状态放行。增加 PostgreSQL 备份状态指标、
Pod 级抓取及告警，sidecar 重启保留最近成功时间，状态错误不阻断备份。
补充 WAL 归档成败和数据卷容量指标/告警；Pulsar 的初始化完成标记纳入 Pod readiness，
避免 broker 已启动但 namespace/schema 尚未完成时继续发布。
新增 `tests/test_k8s_readiness.py`、`tests/test_postgres_backup_state.py` 并扩展发布用例。
按用户要求仍未运行任何测试、渲染、静态检查或部署。

**本轮并发保护续进**：发布锁新增 owner/UID/资源版本条件清理和阶段记录，
初始化/迁移 Job 按 UID 删除、等待和核对 release owner。增加只读 `--status` 与
SIGTERM/Ctrl-C 的退出清理。service/auth 的在线 Alembic 接入同连接 PG advisory lock，
独立 migrate CLI 拒绝非升级模式。新增根目录控制器用例和 service 中同时覆盖两仓的
迁移锁/CLI 用例，仍全部未执行。
另写入 integration 标记的真实 PostgreSQL 双连接用例，验证提交后仍互斥及释放后可接管，
该用例同样未执行。

**本轮退出流程续进**：两仓自持 `migration_runner.py`，取消时等待同步 Alembic 线程
结束再走外层租约清理。迁移 CLI 处理 TERM/INT，清理后返回非零状态；Job 预留 120 秒。
backend/auth 预留 60 秒退出，HTTP 请求排空默认 30 秒。备份监督器增加进程组级限时
停止、强杀和部分启动失败清理。新增迁移取消、信号恢复和备份监督器用例，全部未运行。

**本轮 worker 续进**：新增 `app/worker_runtime.py`，全部 `boot.workers.*` 入口处理
TERM/INT，先结束订阅及 outbox 主循环，再清理插件、指标、broker、Redis 和数据库。
RabbitMQ 将当前 handler 和消息确认纳入排空；Pulsar 延长接收线程等待并跟踪 handler
清理，停止后新收到的消息不再分发。outbox 停止新认领、维持当前轮心跳，当前认领写回后
才释放 leader 租约，停止时跳过新归档。排空默认 120 秒，K8s/Compose 宽限期 150 秒；
worker 移除 preStop sleep。新增 `test_worker_drain.py`、`test_worker_runtime.py` 并扩展
清单回归用例，仍未运行测试、静态检查、渲染或部署。

**本轮配置滚动续进**：直接管理的 Deployment/StatefulSet 模板摘要包含所引用的
本次清单内 ConfigMap 内容，避免固定名称、相同镜像时的 envFrom 配置变更不滚动。
覆盖 init container、环境变量与 projected/普通卷；忽略无关 ConfigMap 和纯元数据修改，
不读取外部 Secret。扩展 `readiness.py` 与发布用例，所有新增场景仍未运行。

**本轮自动扩缩续进**：新增 `deploy/k8s/autoscaling.py`，发布前拒绝同目标多控制器、
缺失目标和不合法的 HA 区间；迁移成功后交接已有 Deployment 的副本管理。仅从旧
last-applied 记录移除 replicas，用 UID/资源版本条件更新，再在应用提交中省略 replicas，
避免高峰发布被默认值缩容或交接时降到 1。新建目标保留初始副本，固定 outbox 不变。
HPA/KEDA 增加 300 秒缩容稳定窗口、每分钟最多缩 1 个 Pod。新增交接、并发变化及重复
发布用例，仍未运行检查、渲染或部署。

## Global Constraints

**底座交付链路收尾（代码已写，未执行验证）**：新增根仓库手动发布工作流，固定根提交
及 service/auth gitlink，经过契约和源码门禁后构建两个独立镜像，以 digest 生成发布清单。
生产 CLI 强制核对清单、源码和 overlay，复用初始化/双迁移/副本交接/滚动门禁；移除
service CI 直接更新镜像的旁路。新增 `release_bundle.py`、`rps_readiness.py` 及回归用例。
RabbitMQ 生产入口用 KEDA 为 backend/auth 组合 CPU 与 RPS，沿用同名 HPA 有条件交接，
启用内置 Prometheus；私有 9100 监听按 Pod 抓取完成请求计数，排除探针和 WS。
应用滚动后要求当前全部 Pod 的 up/速率样本覆盖，缺失数据不按零负载放行。
本轮未运行任何检查、构建、工作流、发布或集群验证；后续验证和故障演练步骤保持待办。

- 1 节点档不承诺节点故障容忍；HA 验收只在 ≥3 节点执行。
- 应用 Pod 固定 `LKM_WEB_WORKERS=1`，用副本扩容。
- 不用 node-local `local-path` 承载 PG/Redis/RabbitMQ/MinIO。
- 本仓约定：**不自动 git commit**；每个任务结束只报告测试/验证输出，由用户提交。
- Python：LKM-service 从 `LKM-service/` 用 `PATH=.venv/bin .venv/bin/pytest -n 8 <paths>`；LKM-auth 用它自己的测试入口，运行命令写进任务证据。
- Ruff 只跑 `ruff check`，不跑 `ruff format`。
- K8s 清单必须能通过：
  `kubectl kustomize deploy/k8s/overlays/prod --load-restrictor LoadRestrictionsNone`

## Review Focus

- 迁移 Job 与应用启动并发：`LKM_MIGRATE_ON_START=false` 时进程不得再执行 upgrade/create_all。
- Redis 主从切换：Sentinel 客户端必须重连到新主，不得静默 fail-open 成无锁。
- 前置 LB/MetalLB 后的客户端 IP：限流键不能退化成网关节点 IP。
- `metrics_relay` 多副本重复计数：只能有一个聚合者。
- RWX `/data` 上 git 仓库的并发写：必须有仓库级锁，否则会损坏。

---

### Task 1: 修复 kustomize 渲染缺陷

**Files:**
- Modify: `deploy/k8s/base/app/auth.yaml`
- Modify: `deploy/k8s/base/app/backend.yaml`
- Modify: `deploy/k8s/base/app/workers.yaml`

**Interfaces:**
- Produces: 可渲染的 prod overlay；auth 容器使用 `lkm-auth:latest`（或明确合并镜像）。

- [ ] **Step 1: 确认失败**

Run: `kubectl kustomize deploy/k8s/overlays/prod --load-restrictor LoadRestrictionsNone >/tmp/lkm-prod.yaml`
Expected: 报重复 `resources` 键或镜像/命令矛盾。

- [ ] **Step 2: 修复**

auth 容器 `image` 改 `lkm-auth:latest`；每个容器只保留一个 `resources` 块；worker 同样去重。

- [ ] **Step 3: 验证渲染**

Run: 同 Step 1
Expected: 退出码 0，输出 YAML。

- [ ] **Step 4: 报告**

记录渲染命令与结果，交给用户提交。

### Task 2: backend 迁移 Job 模式

**本轮进度**：Alembic online 在实际执行 DDL 的连接上持有 PG 会话锁，跨事务和
autocommit block 保留；等待超时和断连会失败。migrate CLI 强制开启升级模式。
新增 `app/db/advisory_lock.py`、`tests/test_migration_advisory_lock.py` 和
`tests/test_migration_entrypoints.py`，用例未运行，PG 并发与切主行为待演练。
取消同步 upgrade 时先等待线程退出，避免提前释放外层租约；CLI 收到中断后不报成功。

**Files:**
- Modify: `LKM-service/app/config.py`（`use_alembic` 附近）
- Modify: `LKM-service/app/db/init_db.py`
- Create: `LKM-service/app/db/migrate.py`
- Create: `LKM-service/app/db/migration_runner.py`
- Test: `LKM-service/tests/test_migration_runner.py`
- Test: `LKM-service/tests/test_init_db_migrate_mode.py`

**Interfaces:**
- Produces: `Settings.migrate_on_start: bool = True`（env `LKM_MIGRATE_ON_START`）；
  `init_db()` 在 false 时只校验不迁移；
  `_schema_revision() -> str | None` 与 `_alembic_head() -> str | None`；
  `python -m app.db.migrate` 入口。

- [ ] **Step 1: 写失败测试**

```python
async def test_verify_mode_does_not_call_upgrade(monkeypatch):
    # settings.migrate_on_start=False, _schema_revision == _alembic_head
    # assert _run_upgrade/create_all 未被调用，且 init_db 标记就绪
```

再写一条 `revision != head` 时抛错的用例。

- [ ] **Step 2: 运行确认失败**

Run: `PATH=.venv/bin .venv/bin/pytest tests/test_init_db_migrate_mode.py -v`
Expected: FAIL（属性/函数不存在）。

- [ ] **Step 3: 实现**

在 `_init_db_schema` 顶部分支：`if not settings.migrate_on_start: await _verify_schema_ready(); await _seed_base_data(); return`。
`_verify_schema_ready` 比较当前 `alembic_version` 与脚本 head；不等则抛 `RuntimeError`。
`migrate.py` 调 `init_db()` 后退出。

- [ ] **Step 4: 通过**

Run: 同 Step 2
Expected: PASS。

### Task 3: auth 迁移 Job 模式

**本轮进度**：auth 自持 advisory lock 实现和独立锁键，在线迁移及 CLI 模式保护与
service 同构，不引入跨仓生产 import。回归用例在 service 测试套件覆盖两仓，未运行。
迁移线程取消等待与 CLI 信号处理同样由 auth 仓库自持。

**Files:**
- Modify: `LKM-auth/auth/config.py`
- Modify: `LKM-auth/auth/db/init.py`
- Create: `LKM-auth/auth/db/migrate.py`
- Create: `LKM-auth/auth/db/migration_runner.py`
- Test: `LKM-auth/tests/test_auth_migrate_mode.py`

**Interfaces:**
- 与 Task 2 同名：`LKM_MIGRATE_ON_START`、`python -m auth.db.migrate`；
  校验 `alembic.auth.ini` 的 head。

- [ ] **Step 1: 写失败测试**（false 模式不调用 `_run_auth_upgrade`；版本不一致抛错）
- [ ] **Step 2: 运行确认失败**
- [ ] **Step 3: 实现同构分支与入口**
- [ ] **Step 4: 运行通过并记录命令**

### Task 4: Redis Sentinel 客户端（service + auth）

**进度**：既有两仓 Sentinel 接入增加了初始化失败和取消时的 master/Sentinel 池清理。
回归用例位于 service 的 `tests/test_sentinel_cleanup.py`，同时覆盖 service 与 auth。
尚未运行，实际 Sentinel 切主后的重连演练仍待执行。

**Files:**
- Modify: `LKM-service/app/config.py`
- Modify: `LKM-service/app/redis.py`
- Modify: `LKM-auth/auth/config.py`
- Modify: `LKM-auth/auth/redis.py`
- Test: `LKM-service/tests/test_redis_sentinel_config.py`
- Test: `LKM-auth/tests/test_redis_sentinel_config.py`

**Interfaces:**
- Produces: `redis_sentinel_hosts: str = ""`（`host:port,host:port`）、
  `redis_sentinel_master: str = ""`、`redis_sentinel_password: SecretStr = ""`；
  `_make_primary_client() -> Redis | None`；`get_redis(key)` 行为不变。
- 未配置 Sentinel 时继续 `Redis.from_url(redis_url)`。

- [ ] **Step 1: 写测试**：hosts 为空走 `from_url`；hosts 非空调用 `Sentinel(...).master_for(master)`；密码传入。
- [ ] **Step 2: 运行失败**
- [ ] **Step 3: 实现两仓同构逻辑**（保留 `_client_pool` 测试替换点）
- [ ] **Step 4: 运行通过**

### Task 5: 指标聚合选主与权限缓存收敛

**进度**：Redis 不可用时不再把本地进程视作 leader；SCAN 完成后、写指标和基线前
再次按 token 核对并续约，异常后丢弃 leader 状态并重新建立基线。
`test_metrics_relay_leader.py` 已补无 Redis、异常和扫描期间丢租约的用例，未运行。
原 `permission_http.py` 已不在当前代码树中，权限裁决现走 auth HTTP 端口，
不为旧负缓存接口重新引入缓存。权限一致性按当前权限中心实现继续验收。

**Files:**
- Modify: `LKM-service/app/metrics_relay.py:324-360`
- Modify: `LKM-service/app/ports_http/permission_http.py:19`
- Test: `LKM-service/tests/test_metrics_relay_leader.py`

**Interfaces:**
- Produces: `_run_reporter()` 用 Redis `SET NX EX` 租约（key `lkm:metrics:relay:leader`，
  TTL 30s，每轮续约）；只有 leader 调 `collect_once()`。
- 权限负缓存 TTL 60s → 5s。

- [x] **Step 1: 写测试**：fake redis 返回 acquire=True 时 `collect_once` 被调；False 时不调；租约丢失后停止。
- [ ] **Step 2: 运行失败**
- [x] **Step 3: 实现租约保护**（旧负缓存模块已退役，沿用当前权限中心裁决）
- [ ] **Step 4: 运行通过**

### Task 6: Prometheus Pod 级发现

**Files:**
- Create: `deploy/prometheus/prometheus.k8s.yml`
- Modify: `deploy/k8s/base/infra/prometheus.yaml`（或 kustomization 的 configMap 来源）
- Modify: `deploy/k8s/base/app/backend.yaml`（新增 headless Service）

**Interfaces:**
- Produces: 无头 Service `backend-headless`（`clusterIP: None`，与 backend 同 selector）；
  k8s 抓取配置用 `dns_sd_configs` 指向它；compose 继续用现有静态配置。

- [x] **Step 1: 添加 headless Service 与 k8s 抓取配置**（既有实现，后续验证仍待执行）
- [ ] **Step 2: 验证**

Run: `kubectl kustomize deploy/k8s/overlays/prod --load-restrictor LoadRestrictionsNone >/tmp/lkm-prod.yaml && grep -q backend-headless /tmp/lkm-prod.yaml`
Expected: 存在；若本机有 promtool，再跑 `promtool check config deploy/prometheus/prometheus.k8s.yml`。

- [ ] **Step 3: 报告**

### Task 7: PostgreSQL 3 节点 Patroni

**进度**：已显式启动 Patroni，配置与 shell 入口集中到 `deploy/k8s/postgres/`。
生产首次 bootstrap 开严格同步，kind 关闭；修复 psql 变量替换与错误吞没。
备份与主容器共享数据目录、socket、工作目录，通过验证 CA 的独立 MinIO TLS 端点归档。
主从探针改用 Patroni API；生产强制跨节点及 Longhorn 卷。旧入口接管需单独迁移，
发布脚本不自动重建或接管旧数据库。代码及回归用例尚未运行验证。
已补 `backup_server.py` 和 `backup_state.py`，在端口 9790 暴露无秘密的数字状态，
Prometheus 按 PG Pod 抓取并告警，同时报告 WAL 归档成败及数据卷空间。
备份可恢复性、WAL 故障和容量告警仍需真实验收。
备份监督器按进程组发送 TERM，90 秒未退出则 KILL，额外等待回收最多 5 秒；
子进程或指标线程启动失败时清理已创建资源。新用例未执行。

**Files:**
- Replace: `deploy/k8s/base/infra/postgres.yaml`
- Create: `deploy/k8s/base/infra/postgres-patroni.yaml`
- Create: `deploy/k8s/base/infra/postgres-backup.yaml`
- Create: `deploy/k8s/postgres/{start.py,patroni.yaml,post_bootstrap.sh,backup.sh}`
- Create: `deploy/k8s/minio/`、`deploy/k8s/gen-backup-tls.sh`（兼容镜像内 pgBackRest 的 HTTPS）
- Test: `tests/test_postgres_bootstrap.py`、`tests/test_k8s_release.py`
- Create: `deploy/k8s/postgres/backup_server.py`、`backup_state.py`
- Create: `deploy/prometheus/rules/lkm-postgres-backup.yml`
- Test: `tests/test_postgres_backup_state.py`
- Test: `tests/test_postgres_backup_server.py`

**Interfaces:**
- Produces: StatefulSet `postgres` 3 副本，镜像 `timescale/timescaledb-ha:<pinned>`；
  服务 `postgres` 选择 `role=master`，`postgres-replicas` 选择 `role=replica`；
  Patroni 用 Kubernetes API 做 DCS；pgBackRest 备份到 MinIO。
- 应用连接串不变（`postgres:5432`）。

- [x] **Step 1: 写清单**：downward API 注入 `PATRONI_NAME`；`PATRONI_KUBERNETES_NAMESPACE=lkm`；`PATRONI_SCOPE=lkm`；superuser/replication 密码来自 Secret；数据卷 `ReadWriteOnce` 由 Longhorn/网络块存储提供。
- [ ] **Step 2: 渲染验证**

Run: `kubectl kustomize deploy/k8s/overlays/prod --load-restrictor LoadRestrictionsNone | grep -n 'kind: StatefulSet'`
Expected: 渲染成功且含 postgres。

- [ ] **Step 3: 集群演练**

Run: `kubectl -n lkm exec postgres-0 -- patronictl list`
Expected: 1 Leader + 2 Replica；kill 主 Pod 后 60s 内新 Leader，`/readiness` 恢复。

### Task 8: Redis Sentinel 与稳定主端点

**2026-12-11 进度**：已补充控制器切主收敛代码和离线回归用例，按用户要求未运行检查。
控制器仅在 prod/rabbitmq 加载，kind 发布时先停掉旧版遗留控制器。
地址发布前验证 IP、端口与 Redis ROLE，更新携带资源版本。
持续失败会撤下旧端点，恢复后重发；RBAC 限定到预建的 `redis` Endpoints。
三套 Redis 已补 10Gi 网络 PVC、AOF 每秒刷盘、保留卷及按实例/角色区分的硬反亲和。
core/realtime 使用 noeviction，cache 使用 LRU。发布入口会拒绝原地增加/替换现有卷模板，
迁移与扩容需单独处理。三节点 Sentinel 硬反亲和下的维护更新需逐个驱逐或临时增加节点。
Sentinel 拓扑及真实故障切换仍待验证，不将代码完成视为 HA 验收通过。

**Files:**
- Create: `deploy/k8s/base/infra/redis-sentinel.yaml`
- Create: `deploy/k8s/redis-master-controller/`（小控制器 + 测试）
- Modify: `deploy/k8s/base/app-config.yaml`（Sentinel 环境变量）
- Modify: `deploy/k8s/base/kustomization.yaml`、`deploy/k8s/overlays/prod/kustomization.yaml`（控制器环境归属）
- Modify: `deploy/k8s/release.py`（kind 旧控制器退役）
- Test: `tests/test_redis_master_controller.py`、`tests/test_k8s_release.py`

**Interfaces:**
- Produces: 每套 1 master + 1 replica + 3 Sentinel；共 `redis-core`、`redis-cache`、
  `redis-realtime`（Centrifugo 专用，Plan C 使用）三套。
- `redis-master` Service 的 Endpoints 由控制器按 Sentinel `get-master-addr-by-name`
  更新，供 APISIX `limit-count` 使用。

- [x] **Step 1: 写 Sentinel 拓扑与控制器**

  控制器收敛、Sentinel 持久化与跨节点调度配置及回归用例已补，均待运行验证。

控制器接口：`async def current_master(sentinel_urls, name) -> tuple[str, int]`；
`async def reconcile(...)` 写 Endpoints；单元测试用 fake Sentinel 返回不同地址。

- [ ] **Step 2: 控制器测试**

Run: 对应 pytest 命令
Expected: PASS（地址变化时 Endpoints 更新）。

- [ ] **Step 3: 演练**

kill master Pod → Sentinel 提升 replica → 控制器更新 Endpoints；应用读写恢复。

### Task 9: RabbitMQ 3 节点 quorum

**2026-12-11 进度**：已将不受支持的 additionalUsers 改为 externalSecret 接口，
补齐 username/password/default_user.conf 同源生成及应用 URL 编码。
三节点集群使用网络卷、硬反亲和、PDB 和默认 quorum 队列。
发布前核对声明凭据，拒绝直接切换已有集群的凭据来源或存储类。
新增生成器和发布入口回归用例，按用户要求未运行任何检查，故障演练仍待执行。

**Files:**
- Replace: `deploy/k8s/overlays/rabbitmq/rabbitmq.yaml`
- Modify: `deploy/k8s/base/app-config.yaml`（`LKM_MESSAGE_BUS=rabbitmq`）
- Modify: `deploy/k8s/gen-secret.sh`（URL/凭据）
- Create: `deploy/k8s/rabbitmq_credentials.py`（统一生成凭据、配置和 URL）
- Modify: `deploy/k8s/release.py`（凭据及已有存储保护）
- Test: `tests/test_rabbitmq_credentials.py`、`tests/test_k8s_release.py`

**Interfaces:**
- 使用 RabbitMQ Cluster Operator `RabbitmqCluster` 3 副本；队列已是 quorum
  （`app/bus/transports/rabbitmq.py`）。

- [x] **Step 1: 写 CR 与 secret 引用**（代码及回归用例已补，未执行验证）
- [ ] **Step 2: 渲染验证**
- [ ] **Step 3: 演练**：kill 一个 Rabbit Pod，outbox 发布与消费恢复，无消息丢失。

### Task 10: MinIO 分布式与 ClamAV 多副本

**进度**：沿用 StatefulSet，客户端/节点发现服务分离，节点 DNS 发布未就绪地址。
原三节点各两盘不足以满足“一节点加一盘故障后继续写”的目标，改为各三盘、
一个 9-drive erasure set、EC:4、写 quorum 5。总逻辑容量增至 180Gi。
生产硬反亲和与网络卷已接入，ClamAV 两副本跨节点。原六盘 pool 的对象需另行迁移，
不能原地替换拓扑。新增用例、渲染和真实节点/盘故障演练均未执行。

**Files:**
- Replace: `deploy/k8s/base/infra/minio.yaml`
- Modify: `deploy/k8s/base/infra/clamav.yaml`（或新增 `clamav.yaml`）

**Interfaces:**
- MinIO StatefulSet：3 节点 × 3 盘，EC:4，满足 1 节点 + 1 盘后仍有写 quorum；
  客户端仍用 `minio`，节点发现用 `minio-headless`。沿用既有 StatefulSet，不新增 Operator。
- ClamAV Deployment 2 副本 + Service `clamav:3310`；签名卷每 Pod 独立。

- [x] **Step 1: 写 StatefulSet/Deployment 清单**（原 Tenant 方案调整为沿用既有 StatefulSet）
- [ ] **Step 2: 渲染验证**
- [ ] **Step 3: 演练**：kill MinIO 节点/盘后读写恢复；kill 一个 ClamAV Pod 后上传扫描继续。

### Task 11: APISIX 2 副本与共享限流

**进度**：生产硬反亲和、PDB、优雅退出、共享限流 FQDN 已补。
渲染器每 30 秒监听证书/公钥/模板变化，保留六小时周期刷新；
新增 cert-manager 组件及 `rabbitmq-tls` 入口，公网 Issuer 需由现场预先配置。
新增持续运行的证书投影替换回归用例，尚未执行，真实 TLS serial 和客户端 IP 演练待做。

**Files:**
- Modify: `deploy/k8s/base/gateway/apisix.yaml`
- Modify: `deploy/apisix/apisix.yaml`
- Modify: `deploy/apisix/render.sh`
- Modify: `deploy/k8s/base/gateway/config.yaml`
- Create: `deploy/k8s/components/cert-manager/`、`deploy/k8s/overlays/rabbitmq-tls/`
- Test: `tests/test_apisix_rotation.py`、`tests/test_k8s_release.py`

**Interfaces:**
- APISIX `replicas: 2`、PDB、反亲和；Service `externalTrafficPolicy: Local`；
  MetalLB 或现有硬件 LB 二选一。
- 登录限流改为 `policy: redis`，指向 `redis-master:6379`；`__REDIS_MASTER__` 由 render 展开。

- [x] **Step 1: 改清单与模板**
- [ ] **Step 2: 渲染验证**
- [ ] **Step 3: 演练**：kill 一个 APISIX Pod，流量不中断；两个网关副本看到同一限流计数；`X-Real-IP` 为真实客户端。
- [ ] **Step 4: 证书轮换**：cert-manager（优先）或 CronJob + Secret；验证 APISIX 两个副本都加载新证书。

### Task 12: LiveKit 多节点（SLA 内）

**进度**：生产使用直接 Sentinel 发现；信令经 APISIX `/rtc` 共享站点 TLS。
媒体使用 hostNetwork 和 STUN 宣告节点公网地址，需现场放行 TCP/UDP 媒体端口。
预留一小时连接排空，发布前核对 backend/SFU 凭据。kind/Compose 保留原直接 Redis 配置。
配置与回归用例已写，未运行检查，多节点通话及节点故障重连仍待演练。

**Files:**
- Modify: `deploy/k8s/base/infra/livekit.yaml`
- Modify: `deploy/livekit/livekit.yaml`
- Modify: `deploy/k8s/base/app-config.yaml`（`LKM_LIVEKIT_*`）
- Create: `deploy/k8s/overlays/prod/livekit.yaml`（Sentinel 与公网 ICE 配置）
- Modify: `deploy/apisix/apisix.yaml`、`deploy/k8s/overlays/prod/site-identity.yaml`（TLS 信令）

**Interfaces:**
- LiveKit 2+ 副本，Redis 协调房间；每个 Pod 暴露 7880/tcp、7881/tcp、7882/udp；
  入口 LB 支持 UDP，或明确使用节点端口。
- 客户端 JWT 仍由 backend 签发。

- [x] **Step 1: 改清单与配置**
- [ ] **Step 2: 渲染验证**
- [ ] **Step 3: 演练**：kill 一个 LiveKit Pod，新通话在另一节点建立；已有通话按客户端重连恢复。

### Task 13: 应用多副本与 HPA/KEDA

**2026-12-11 进度**：发布入口和扩缩清单已实现。三套 overlay 已在开发过程中渲染过，
最后调整了 KEDA 跨命名空间连接和发布脚本，待复测。尚未在真实集群执行发布和故障演练。
操作步骤见 [Kubernetes 部署说明](../../../deploy/k8s/README.md)。
本轮增加关键依赖及证书的就绪门禁；Operator 的旧模板/旧副本不能通过本次发布。
使用稳定摘要，不因重复发布同一声明而强制滚动中间件。HPA/KEDA 按当前非零副本目标
判断，显式关闭的负载须观察到缩容；部署失败或等待超时后停止后续阶段。
新增 `release_control.py`，写入及等待核对锁 owner/UID，清锁使用 UID/资源版本条件。
Job 替换使用 UID 条件并等待旧 Pod 清理，完成状态绑定本次 Job UID 和 owner。
增加只读状态报告和本地中断处理，异常清理不掩盖原始失败，远端活跃 Job 不自动终止。
backend/auth 的 Pod 宽限期调为 60 秒，HTTP 排空预算默认 30 秒；保留 10 秒 preStop，
为 lifespan 释放连接和后台任务留余量。迁移 Job 的信号清理预算为 120 秒。
队列 worker/outbox 统一信号退出，默认排空 120 秒并预留 150 秒容器宽限期；
完成当前工作后再释放连接和租约。worker 无 Service 摘流需求，移除原先的 preStop sleep。
重复发布将自动扩缩目标的 replicas 留给控制器，先以 UID/资源版本保护旧 apply 记录的
交接；HPA 和 KEDA 缩容窗口 300 秒、每分钟最多缩 1 个 Pod，避免与排空窗口叠加突降。

**Files:**
- Modify: `deploy/k8s/base/app/backend.yaml`
- Modify: `deploy/k8s/base/app/auth.yaml`
- Modify: `deploy/k8s/base/app/workers.yaml`
- Create: `deploy/k8s/base/app/scaling.yaml`（PDB/HPA/ScaledObject）
- Create: `deploy/k8s/base/app/migrate-jobs.yaml`（`migrate-biz`、`migrate-auth`）
- Create: `deploy/k8s/release.py`（顺序发布、并发互斥、失败中止）
- Modify: `deploy/k8s/overlays/kind/setup.sh`（复用发布入口）
- Move: `deploy/k8s/overlays/rabbitmq/keda-scaledobject.yaml`（仅 RabbitMQ 启用）
- Test: `tests/test_k8s_release.py`
- Create: `deploy/k8s/readiness.py`
- Test: `tests/test_k8s_readiness.py`
- Create: `deploy/k8s/release_control.py`
- Test: `tests/test_k8s_release_control.py`
- Create: `LKM-service/app/worker_runtime.py`、`LKM-service/app/bus/drain.py`
- Modify: `LKM-service/app/bus/consumer.py`、`LKM-service/app/bus/transports/rabbitmq.py`
- Modify: `LKM-service/app/outbox_relay.py`、`LKM-service/boot/workers/`
- Modify: `LKM-service/app/config.py`、`LKM-service/pyproject.toml`
- Modify: `docker-compose.yml`、`deploy/k8s/base/kustomization.yaml`
- Test: `LKM-service/tests/test_worker_drain.py`、`LKM-service/tests/test_worker_runtime.py`
- Create: `deploy/k8s/autoscaling.py`
- Test: `tests/test_k8s_autoscaling.py`

**Interfaces:**
- backend 3 副本 RollingUpdate（`maxUnavailable: 0`）；auth 3；每个 worker 2；
  Pod 反亲和/`topologySpreadConstraints`、PDB；backend/auth `preStop` 10s、宽限期 60s；
  worker 无 preStop、排空 120s、宽限期 150s。
- backend HPA 3→10，auth 2→6；worker 用 KEDA RabbitMQ lag 扩。
- 已有扩缩目标发布时省略 replicas；首次创建保留清单初始副本。缩容窗口 300s，限 1 Pod/60s。
- `LKM_MIGRATE_ON_START=false`，迁移由 Job 执行。

- [x] **Step 1: 改清单**：通过 `release.py` 先执行 auth 再执行 biz，两者成功后才滚动 app。
  10 组 worker 各有独立 PDB 和调度分散规则，9 组队列消费者按 12 个订阅扩缩，outbox 固定 2 副本。
- [ ] **Step 2: 渲染验证**：用已安装 pytest 和 PyYAML 的 Python 在根目录执行
  `python -m pytest tests/test_k8s_release.py -q`，覆盖 kind、prod 和 rabbitmq。
- [ ] **Step 3: 演练**：`kubectl delete pod` 任一副本，客户端只有单请求失败或重试成功；滚动发布无 5xx；Job 未完成时 app 不接流量。

### Task 14: 共享存储与 git 仓库锁

**2026-12-11 进度**：已补齐系列创建、删除、push 和对账清理之间的仓库锁。
复用已有的生产 RWX 卷和 auth S3 配置，为挂载共享目录的 Pod 增加组权限。
新增用例尚未运行，共享存储及 Redis 切主时的行为待集群演练。

**Files:**
- Modify: `deploy/k8s/base/app/backend.yaml`（PVC `ReadWriteMany`）
- Create: `LKM-service/app/modules/blog/locks.py`
- Modify: `LKM-service/app/modules/blog/git_http.py`
- Modify: `LKM-service/app/modules/blog/tasks.py`
- Modify: `LKM-service/app/modules/blog/service.py`、`repository.py`、`git_svc.py`
- Modify: `deploy/k8s/base/kustomization.yaml`（共享卷组权限）
- Modify: `deploy/k8s/base/app-config.yaml` / auth（`LKM_STORAGE_BACKEND=s3`）
- Test: `LKM-service/tests/test_blog_repo_lock.py`

**Interfaces:**
- 新增 `repo_lock(repo_id: str) -> AsyncContextManager[None]`，基于 Redis `SET NX EX` +
  token 释放；git HTTP 与后台任务的所有写操作包在该锁内。
- auth 头像改 S3，不落本地盘。

- [x] **Step 1: 写并发测试**：同仓互斥、不同仓并行、等待超时、续约丢失、取消和清理竞态。
- [ ] **Step 2: 运行失败**
- [x] **Step 3: 实现锁并接入写路径**：验密后入锁，锁内判定属主。清理前重新读取隔离记录和系列，跳过忙碌仓库。
- [ ] **Step 4: 运行通过；渲染清单验证 RWX + S3 环境变量**。覆盖 service 的
  `test_blog_repo_lock.py`、`test_blog.py`、`test_blog_git_http.py`、`test_blog_reconcile.py`
  及根仓库的 `tests/test_k8s_release.py`。
