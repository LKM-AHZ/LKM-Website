# Platform HA Foundation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 让 backend/auth/workers 在 ≥3 节点自建集群上多副本运行，依赖层单节点故障可自动切换，同时保持现有 API/测试行为。

**Architecture:** 先修清单与迁移模式，再替换单实例依赖（PG Patroni、Redis Sentinel、RabbitMQ quorum、MinIO、ClamAV），最后放开应用副本并补指标/存储/网关 HA。聊天 HA 与 bot HA 见各自计划。

**Tech Stack:** Kubernetes/Kustomize、PostgreSQL+TimescaleDB(Patroni)、Redis Sentinel、RabbitMQ Cluster Operator、MinIO Operator、APISIX、Prometheus/KEDA、FastAPI/uvicorn。

**Spec:** `docs/superpowers/specs/2026-12-11-ha-horizontal-scaling-design.md`

## Global Constraints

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

**Files:**
- Modify: `LKM-service/app/config.py`（`use_alembic` 附近）
- Modify: `LKM-service/app/db/init_db.py`
- Create: `LKM-service/app/db/migrate.py`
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

**Files:**
- Modify: `LKM-auth/auth/config.py`
- Modify: `LKM-auth/auth/db/init.py`
- Create: `LKM-auth/auth/db/migrate.py`
- Test: `LKM-auth/tests/test_auth_migrate_mode.py`

**Interfaces:**
- 与 Task 2 同名：`LKM_MIGRATE_ON_START`、`python -m auth.db.migrate`；
  校验 `alembic.auth.ini` 的 head。

- [ ] **Step 1: 写失败测试**（false 模式不调用 `_run_auth_upgrade`；版本不一致抛错）
- [ ] **Step 2: 运行确认失败**
- [ ] **Step 3: 实现同构分支与入口**
- [ ] **Step 4: 运行通过并记录命令**

### Task 4: Redis Sentinel 客户端（service + auth）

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

**Files:**
- Modify: `LKM-service/app/metrics_relay.py:324-360`
- Modify: `LKM-service/app/ports_http/permission_http.py:19`
- Test: `LKM-service/tests/test_metrics_relay_leader.py`

**Interfaces:**
- Produces: `_run_reporter()` 用 Redis `SET NX EX` 租约（key `lkm:metrics:relay:leader`，
  TTL 30s，每轮续约）；只有 leader 调 `collect_once()`。
- 权限负缓存 TTL 60s → 5s。

- [ ] **Step 1: 写测试**：fake redis 返回 acquire=True 时 `collect_once` 被调；False 时不调；租约丢失后停止。
- [ ] **Step 2: 运行失败**
- [ ] **Step 3: 实现租约与 TTL 修改**
- [ ] **Step 4: 运行通过**

### Task 6: Prometheus Pod 级发现

**Files:**
- Create: `deploy/prometheus/prometheus.k8s.yml`
- Modify: `deploy/k8s/base/infra/prometheus.yaml`（或 kustomization 的 configMap 来源）
- Modify: `deploy/k8s/base/app/backend.yaml`（新增 headless Service）

**Interfaces:**
- Produces: 无头 Service `backend-headless`（`clusterIP: None`，与 backend 同 selector）；
  k8s 抓取配置用 `dns_sd_configs` 指向它；compose 继续用现有静态配置。

- [ ] **Step 1: 添加 headless Service 与 k8s 抓取配置**
- [ ] **Step 2: 验证**

Run: `kubectl kustomize deploy/k8s/overlays/prod --load-restrictor LoadRestrictionsNone >/tmp/lkm-prod.yaml && grep -q backend-headless /tmp/lkm-prod.yaml`
Expected: 存在；若本机有 promtool，再跑 `promtool check config deploy/prometheus/prometheus.k8s.yml`。

- [ ] **Step 3: 报告**

### Task 7: PostgreSQL 3 节点 Patroni

**Files:**
- Replace: `deploy/k8s/base/infra/postgres.yaml`
- Create: `deploy/k8s/base/infra/postgres-patroni.yaml`
- Create: `deploy/k8s/base/infra/postgres-backup.yaml`

**Interfaces:**
- Produces: StatefulSet `postgres` 3 副本，镜像 `timescale/timescaledb-ha:<pinned>`；
  服务 `postgres` 选择 `role=master`，`postgres-replicas` 选择 `role=replica`；
  Patroni 用 Kubernetes API 做 DCS；pgBackRest 备份到 MinIO。
- 应用连接串不变（`postgres:5432`）。

- [ ] **Step 1: 写清单**：downward API 注入 `PATRONI_NAME`；`PATRONI_KUBERNETES_NAMESPACE=lkm`；`PATRONI_SCOPE=lkm`；superuser/replication 密码来自 Secret；数据卷 `ReadWriteOnce` 由 Longhorn/网络块存储提供。
- [ ] **Step 2: 渲染验证**

Run: `kubectl kustomize deploy/k8s/overlays/prod --load-restrictor LoadRestrictionsNone | grep -n 'kind: StatefulSet'`
Expected: 渲染成功且含 postgres。

- [ ] **Step 3: 集群演练**

Run: `kubectl -n lkm exec postgres-0 -- patronictl list`
Expected: 1 Leader + 2 Replica；kill 主 Pod 后 60s 内新 Leader，`/readiness` 恢复。

### Task 8: Redis Sentinel 与稳定主端点

**Files:**
- Create: `deploy/k8s/base/infra/redis-sentinel.yaml`
- Create: `deploy/k8s/redis-master-controller/`（小控制器 + 测试）
- Modify: `deploy/k8s/base/app-config.yaml`（Sentinel 环境变量）

**Interfaces:**
- Produces: 每套 1 master + 1 replica + 3 Sentinel；共 `redis-core`、`redis-cache`、
  `redis-realtime`（Centrifugo 专用，Plan C 使用）三套。
- `redis-master` Service 的 Endpoints 由控制器按 Sentinel `get-master-addr-by-name`
  更新，供 APISIX `limit-count` 使用。

- [ ] **Step 1: 写 Sentinel 拓扑与控制器**

控制器接口：`async def current_master(sentinel_urls, name) -> tuple[str, int]`；
`async def reconcile(...)` 写 Endpoints；单元测试用 fake Sentinel 返回不同地址。

- [ ] **Step 2: 控制器测试**

Run: 对应 pytest 命令
Expected: PASS（地址变化时 Endpoints 更新）。

- [ ] **Step 3: 演练**

kill master Pod → Sentinel 提升 replica → 控制器更新 Endpoints；应用读写恢复。

### Task 9: RabbitMQ 3 节点 quorum

**Files:**
- Replace: `deploy/k8s/overlays/rabbitmq/rabbitmq.yaml`
- Modify: `deploy/k8s/base/app-config.yaml`（`LKM_MESSAGE_BUS=rabbitmq`）
- Modify: `deploy/k8s/gen-secret.sh`（URL/凭据）

**Interfaces:**
- 使用 RabbitMQ Cluster Operator `RabbitmqCluster` 3 副本；队列已是 quorum
  （`app/bus/transports/rabbitmq.py`）。

- [ ] **Step 1: 写 CR 与 secret 引用**
- [ ] **Step 2: 渲染验证**
- [ ] **Step 3: 演练**：kill 一个 Rabbit Pod，outbox 发布与消费恢复，无消息丢失。

### Task 10: MinIO 分布式与 ClamAV 多副本

**Files:**
- Replace: `deploy/k8s/base/infra/minio.yaml`
- Modify: `deploy/k8s/base/infra/clamav.yaml`（或新增 `clamav.yaml`）

**Interfaces:**
- MinIO Operator Tenant：≥3 节点 × 2 盘，EC 容忍 1 节点 + 1 盘；`minio` Service 不变。
- ClamAV Deployment 2 副本 + Service `clamav:3310`；签名卷每 Pod 独立。

- [ ] **Step 1: 写 Tenant/Deployment 清单**
- [ ] **Step 2: 渲染验证**
- [ ] **Step 3: 演练**：kill MinIO 节点/盘后读写恢复；kill 一个 ClamAV Pod 后上传扫描继续。

### Task 11: APISIX 2 副本与共享限流

**Files:**
- Modify: `deploy/k8s/base/gateway/apisix.yaml`
- Modify: `deploy/apisix/apisix.yaml`
- Modify: `deploy/apisix/render.sh`
- Modify: `deploy/k8s/base/gateway/config.yaml`

**Interfaces:**
- APISIX `replicas: 2`、PDB、反亲和；Service `externalTrafficPolicy: Local`；
  MetalLB 或现有硬件 LB 二选一。
- 登录限流改为 `policy: redis`，指向 `redis-master:6379`；`__REDIS_MASTER__` 由 render 展开。

- [ ] **Step 1: 改清单与模板**
- [ ] **Step 2: 渲染验证**
- [ ] **Step 3: 演练**：kill 一个 APISIX Pod，流量不中断；两个网关副本看到同一限流计数；`X-Real-IP` 为真实客户端。
- [ ] **Step 4: 证书轮换**：cert-manager（优先）或 CronJob + Secret；验证 APISIX 两个副本都加载新证书。

### Task 12: LiveKit 多节点（SLA 内）

**Files:**
- Modify: `deploy/k8s/base/infra/livekit.yaml`
- Modify: `deploy/livekit/livekit.yaml`
- Modify: `deploy/k8s/base/app-config.yaml`（`LKM_LIVEKIT_*`）

**Interfaces:**
- LiveKit 2+ 副本，Redis 协调房间；每个 Pod 暴露 7880/tcp、7881/tcp、7882/udp；
  入口 LB 支持 UDP，或明确使用节点端口。
- 客户端 JWT 仍由 backend 签发。

- [ ] **Step 1: 改清单与配置**
- [ ] **Step 2: 渲染验证**
- [ ] **Step 3: 演练**：kill 一个 LiveKit Pod，新通话在另一节点建立；已有通话按客户端重连恢复。

### Task 13: 应用多副本与 HPA/KEDA

**2026-12-11 进度**：发布入口和扩缩清单已实现。三套 overlay 已在开发过程中渲染过，
最后调整了 KEDA 跨命名空间连接和发布脚本，待复测。尚未在真实集群执行发布和故障演练。
操作步骤见 [Kubernetes 部署说明](../../../deploy/k8s/README.md)。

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

**Interfaces:**
- backend 3 副本 RollingUpdate（`maxUnavailable: 0`）；auth 3；每个 worker 2；
  Pod 反亲和/`topologySpreadConstraints`、PDB、`preStop` 10s、`terminationGracePeriodSeconds: 30`。
- backend HPA 3→10，auth 2→6；worker 用 KEDA RabbitMQ lag 扩。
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
