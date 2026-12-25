# LKM 高可用、迁移与发布演练手册

> 适用：`deploy/k8s/overlays/{prod,rabbitmq,rabbitmq-tls}` 的 ≥3 节点生产拓扑，
> 以及 Bot SQLite → PostgreSQL 切换与三镜像发布。配置核对：2026-12-18。
>
> 本手册是执行清单，不表示演练已经完成。**2026-12-18 仅完成第 1 节列出的本机可执行项；
> 第 3 节的集群故障注入全部仍需真实 ≥3 节点 K8s 集群执行并留存记录。**

## 1. 本机已执行记录（2026-12-18）

环境：Linux 单机；PostgreSQL 16.15（容器 `127.0.0.1:39677`）、Redis 7.0.15
（本地临时实例）、`kubectl` 仅做离线渲染，无 K8s 集群、无 Docker Compose 全栈。

| 检查 | 命令要点（在根仓库执行） | 结果 |
|---|---|---|
| 根仓库发布/备份/控制器契约 | `PATH=/tmp/lkm-tools:$PATH LKM-bot/.venv/bin/python -m pytest tests -q` | 218 passed |
| Bot HA 存储与备份等回归 | 在 `LKM-bot/` 运行 `test_ha_storage.py`、`test_backup.py`、`unit/test_session_waiter_pipeline.py`、`unit/test_cron_manager.py`、`unit/test_session_lock.py` | 195 passed |
| Bot 双副本共享状态集成 | 在 `LKM-bot/` 设置 `LKM_BOT_TEST_DATABASE_URL`、`LKM_BOT_TEST_REDIS_URL`、`LKM_BOT_HA=true` 后运行 `tests/integration/test_bot_ha.py` | 6 passed |
| 旧的 SQLite 搬迁 CLI | 对构造的旧结构 `data_v4.db`（4 表）执行 `migrate_sqlite_to_pg.py --dry-run`，再带 `--database-url` 全量导入、重跑、篡改目标行后重跑 | dry-run 通过；各表 source/destination SHA-256 一致；重跑退出码 0；冲突退出码 1 且不泄露 URL；源文件 SHA-256 不变 |
| 逻辑备份恢复 | 对导入后的库执行 `pg_dump -Fc`，恢复到新库后比对行数与 `cron_jobs` 内容 MD5 | 一致（152K dump） |
| 清单渲染 | 对 `kind`、`prod`、`rabbitmq`、`rabbitmq-tls` 执行 `kubectl kustomize ... --load-restrictor LoadRestrictionsNone` | 4 套均退出 0 |
| 文档链接 | `python3 scripts/check_doc_links.py` | 全部有效 |

本轮本机演练同时修复：

- `migrate_sqlite_to_pg.py` 在批事务外复用已关闭连接写 `bot_import_progress` 的缺陷，并让
  `import_file` 自身确保进度表存在。
- `tests/integration/test_bot_ha.py` 中仍构造 SQLite 的过时用例（运行时已强制 PostgreSQL），
  改为纯 PostgreSQL 断言，并移除轮询循环 lint 告警。

**未在本机执行**：真实生产 SQLite 快照的切换、镜像构建与推送、任何集群 apply、Pod/节点/
存储/网络故障注入、证书真实续签。下面第 3 节每项都必须补执行记录。

## 2. 集群演练前置条件

- ≥3 个可调度工作节点（反亲和与 Longhorn 副本可分布）；控制面独立更佳。
- 已安装清单依赖：Redis Operator（v1.2.4 类型）、RabbitMQ Cluster Operator（v2.10.0 类型）、
  KEDA（2.18 类型）、cert-manager（仅 `rabbitmq-tls`）、metrics-server、Longhorn RWX。
- 已按 [Kubernetes 部署说明](../../deploy/k8s/README.md) 配齐 `lkm-secrets`、站点身份、TLS、
  `lkmbot-shared-data`（RWX）、`lkm-backend-data`（RWX）；`kind` 保持 Bot 0 副本，不作为验收环境。
- staging 环境与生产同构，具备指标、日志、网关访问日志和可回滚的数据快照。
- 发布使用 `tools/k8s/release.py --bundle`，bundle 绑定根/service/auth/bot 提交与镜像 digest。

```sh
export KUBECONFIG=/path/to/staging.kubeconfig
kubectl config current-context
kubectl -n lkm get nodes,pods,pvc,pdb,hpa
kubectl -n lkm get redisfailovers,rabbitmqclusters,scaledobjects
python3 tools/k8s/release.py rabbitmq --status
```

开始前记录基线：当前 context、镜像 digest、`patronictl` 主库、三套 Redis 主节点、RabbitMQ
队列积压、MinIO 在线盘、网关证书序列号、Bot 副本与 leader。每项演练使用独立编号记录，
不要在一次窗口内叠加多个故障。

## 3. 集群故障演练清单

### D1 Bot 单 Pod 故障与选主接管

```sh
kubectl -n lkm get pods -l app.kubernetes.io/name=lkmbot -o wide
kubectl -n lkm delete pod <lkmbot-pod> --wait=false
kubectl -n lkm rollout status deploy/lkmbot --timeout=5m
```

验收：面板 HTTP 不中断（或仅单请求可重试失败）；替代 Pod 在另一节点就绪；平台长连接
（Telegram/Lark/Discord）由存活副本重新取得租约，记录接管耗时、是否重复回复、是否存在
「已占位未确认」的外部结果需人工对账；SSO 票据和 Cron 时间槽不重复执行。统一 webhook
平台（含 WhatsApp）由存活副本继续接收，重复投递被重放保护拦截。

### D2 Bot 节点故障/驱逐

```sh
kubectl drain <node> --ignore-daemonsets --delete-emptydir-data --timeout=10m
# 观察 PDB、新 Pod 调度与 leader 迁移；恢复后
kubectl uncordon <node>
```

验收：`lkmbot` PDB 至少保留 1 个可用副本；节点不可用期间一个副本接管长连接与 Cron；共享
RWX 上的配置、插件、FAISS 可被新节点读取；节点恢复后可重新调度。记录中断时间与未知结局数量。

### D3 Bot 滚动发布与迁移屏障

```sh
python3 tools/k8s/release.py rabbitmq --bundle /tmp/release-bundle.json --apply
kubectl -n lkm get jobs migrate-auth migrate-biz migrate-bot -w
```

验收：`migrate-bot` 先于新 Bot 副本成功；`maxUnavailable=1,maxSurge=0` 一次只替换一个副本；
滚动期间无重复 Cron/重复消费；旧 leader 租约过期或被安全释放；发布锁、Job owner/UID 核对生效。

### D4 Redis Sentinel 切主与网络分区

```sh
kubectl -n lkm get pods -l redisfailovers.databases.spotahome.com/name=redis-core -o wide
kubectl -n lkm delete pod <redis-core-master-pod> --wait=false
kubectl -n lkm logs deploy/redis-master-controller --tail=100
```

`redis-cache`、`redis-realtime` 按同一方式分别演练；网络分区可在 staging 用 NetworkPolicy
隔离单节点替代删除 Pod。

验收：Sentinel 3 节点在 1 个数据 Pod 丢失后完成选主；`redis-master-controller` 在阈值内把无
selector 的 `redis` Service Endpoints 指向新主；清空过期端点期间网关限流按降级策略处理，
应用鉴权不放行；Redis 短暂丢失占位时 SSO/入站/Cron 的 PostgreSQL 账本仍拒绝重复执行；
观察切主期间锁/租约是否被两个持有者同时使用（不得声称跨切主强一致或 RPO=0）。

### D5 PostgreSQL Patroni 主库切换

```sh
kubectl -n lkm exec postgres-0 -- patronictl -c /tmp/lkm-patroni.yaml list
kubectl -n lkm exec postgres-0 -- patronictl -c /tmp/lkm-patroni.yaml switchover \
  --leader postgres-0 --candidate postgres-1 --force
kubectl -n lkm get pods -l app.kubernetes.io/name=postgres -w
```

验收：Patroni 选举新主且旧主降为 replica；应用与迁移 Job 短暂报错后可重连；同步复制模式
下不出现双主写入；发布锁、advisory lock 与 Bot 选主不会在两个主库上同时成立；切换前后
数据抽样一致；pgBackRest 备份由新主接手并在一天内产生成功记录。再演练一次仅主 Pod 被删除
（非计划切换）。

### D6 MinIO 9 盘 EC:4 容错与恢复

```sh
kubectl -n lkm get pods -l app.kubernetes.io/name=minio -o wide
kubectl -n lkm delete pod minio-0 --wait=false   # 丢失该节点 3 盘
```

验收：剩余 6 盘中仍有 5 盘可写（EC:4 quorum=5），上传/下载与头像访问不中断；Pod 恢复后
自动 heal 到 9 盘健康；再在 staging 模拟额外 1 盘不可用（标记一块卷不可用）仍可读且恢复后
heal；备份代理 `minio-backup:9443` 不中断，`pgBackRest` 备份继续成功。禁止在未备份的数据上
直接删除卷。

### D7 `lkmbot-shared-data` RWX 单节点故障

```sh
kubectl -n lkm describe pvc lkmbot-shared-data
kubectl -n lkm get pods -l app.kubernetes.io/name=lkmbot -o wide
kubectl -n lkm delete pod <lkmbot-pod-on-affected-node> --wait=false
```

在 staging 通过 cordon/停止一个挂载节点或 Longhorn 副本维护制造单节点不可用。

验收：另一节点上的 Bot Pod 仍能读写共享配置、插件目录、FAISS 与临时媒体；文件锁和原子
rename 正常，无半写索引；配置保存不会用旧内容覆盖其他副本提交；受影响 Pod 重建后重新读取
最新配置与索引。若 RWX 整体不可用，记录 Bot 面板与消息处理的失败方式及恢复步骤（不静默
丢写）。

### D8 LiveKit 多节点故障

```sh
kubectl -n lkm get pods -l app.kubernetes.io/name=livekit -o wide
kubectl -n lkm delete pod <livekit-pod> --wait=false
```

验收：新通话在另一副本建立；已有通话按客户端重连恢复，记录媒体中断时间；TCP 7881 / UDP
7882 与 `/rtc` 信令在新节点可达；Sentinel 配置下 Redis 切主后 LiveKit 能重新发现主节点。

### D9 RabbitMQ 三节点与消费者恢复

```sh
kubectl -n lkm get pods -l app.kubernetes.io/name=rabbitmq -o wide
kubectl -n lkm delete pod <rabbitmq-pod> --wait=false
kubectl -n lkm get scaledobjects
```

验收：quorum 队列在损失 1 个节点后仍可发布/消费；未确认消息在重连/重投后被幂等处理；
outbox 在中断期间保留未发布行并在恢复后补发；KEDA 按积压扩缩且不超界；发布器等待
RabbitMQ 就绪后才继续。记录在途消息与重复消费情况。

### D10 网关副本、限流与证书轮换

```sh
kubectl -n lkm get pods -l app.kubernetes.io/name=apisix -o wide
kubectl -n lkm delete pod <apisix-pod> --wait=false
echo | openssl s_client -connect <site-host>:443 -servername <site-host> 2>/dev/null | openssl x509 -noout -serial -dates
```

验收：删除 1 个 APISIX 副本时流量不中断；两个副本共享 Redis 限流计数；`X-Real-IP` 为真实
客户端地址（`externalTrafficPolicy: Local` + 上游可信配置）；`rabbitmq-tls` 下证书续签后
两个副本都加载新 serial，旧连接按预期结束；APISIX 退出前等待摘流。

### D11 发布中断与残留锁

在 staging 执行 `release.py rabbitmq --apply`，在 `migrate-*` 或等待依赖阶段发送 SIGINT/SIGTERM。

验收：本地进程停止并释放本次锁（或保留可诊断锁）；已生效迁移/基础设施不回滚；新应用未
提交；`python3 tools/k8s/release.py rabbitmq --status` 输出锁 owner/UID/阶段与 Job 状态；
确认无运行中发布和迁移后按 UID/resourceVersion 手工清理残留锁，再重跑发布可继续完成。
另验证旧拓扑/凭据不一致时发布器在提交前拒绝。

### D12 备份恢复与 SQLite 切换（真实数据）

- Compose 形态按 `docs/operations/OPS-CHEATSHEET.md`/`tools/backup.py` 执行全量备份并恢复到隔离环境。
- K8s 形态按 `deploy/k8s/README.md` 的 pgBackRest/MinIO/共享卷方案恢复到新库/新 namespace，
  逐库校验行数与关键表校验和，记录 RPO/RTO。
- Bot 旧库切换前按 [Bot 高可用交付与切换](./BOT_HA.md) 停写、冻结快照，执行全量导入并对账；
  本轮已完成的是构造 fixture 的本地演练，生产快照仍需在维护窗口执行并记录。

## 4. 演练记录模板

每项演练在变更单/发布记录中填写：

```text
演练编号：D?
环境与提交：context / 根 commit / service·auth·bot digest
开始-结束时间：
故障动作：
观测：中断时长、错误率、接管耗时、恢复副本
数据：重复/丢失/未知外部结果数量与对账结论
回滚/恢复步骤：
结论：通过 / 有条件通过 / 失败；遗留问题与负责人
```

只有第 1 节本机项与第 3 节集群项全部有通过记录、Bot SQLite 切换完成两端对账后，才能将
Bot/平台标记为纳入生产高可用 SLA。
