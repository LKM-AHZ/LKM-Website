# Bot 高可用交付与切换

Bot 高可用代码覆盖 PostgreSQL 主库与迁移链、共享知识库/交互卡片/按钮状态、Redis 票据和限流、可恢复会话、跨副本 WebChat 响应、适配器与 Cron/Life 选主，以及生产双副本部署。**2026-12-18 已在本地 PostgreSQL 16 + Redis 7 上执行 HA 回归、双副本共享状态集成、旧库迁移 CLI 与逻辑备份恢复演练（记录见下节）；尚未部署到集群，也未执行 Pod/节点/存储/网络故障注入。** 上线验收尚未完成，集群演练清单见 [HA 演练手册](./HA_DRILL_RUNBOOK.md)。

## 本机验证记录（2026-12-18）

以下为单机、独立临时 PG/Redis 上实际执行的结果，不等同于生产部署或故障演练：

- 在 `LKM-bot/` 运行 `tests/test_ha_storage.py`、`tests/test_backup.py`、
  `tests/unit/test_session_waiter_pipeline.py`、`tests/unit/test_cron_manager.py`、
  `tests/unit/test_session_lock.py`：195 passed。
- 设置隔离的 `LKM_BOT_TEST_DATABASE_URL`、`LKM_BOT_TEST_REDIS_URL`、`LKM_BOT_HA=true`
  运行 `tests/integration/test_bot_ha.py`：6 passed，覆盖竞争选主、失租清理、Redis 丢失占位后的
  PG 账本保护、共享限流、会话恢复、跨实例 WebChat 响应、Cron 单 leader/去重、迁移断点续跑与冲突拒绝。
- 用旧结构 SQLite fixture 执行 `scripts/migrate_sqlite_to_pg.py --dry-run`、全量导入、重跑及
  篡改目标后的冲突停止：各表两侧校验和一致、重跑退出码 0、冲突不覆盖且源文件 SHA-256 不变。
- 对导入后的库执行 `pg_dump -Fc` 并恢复到新库，行数与内容 MD5 一致。

本轮修复了迁移脚本在批事务外使用已关闭连接写进度表的缺陷；集成用例中遗留的 SQLite 构造
（运行时已只允许 PostgreSQL）已改为纯 PG 断言。集群故障演练与真实生产 SQLite 快照切换尚未执行。

## 运行边界

Bot **只支持 PostgreSQL**：`LKM_BOT_DATABASE_URL` 必填（`postgresql://` 或 `postgresql+psycopg://`），缺失或非 PG 时启动直接失败。主库、知识库、文档库、按钮回调与诊断 trace 全部落在 PG；仅旧 SQLite 搬迁脚本、MaiBot 导入源与旧备份中的 `doc.db` 仍以只读方式打开 SQLite。生产应用只读取 Alembic 版本，`migrate-bot` Job 在应用滚动前升级数据库。

**多副本**部署设置 `LKM_BOT_HA=true`：强制共享 Redis、校验 `LKM_BOT_DASHBOARD_JWT_SECRET` 长度并启用跨副本占位/领导权；单实例 PG 部署可不设该开关。

Redis 采用 core 实例的独立 DB 4。Kubernetes 从 `lkm-config` 读取 Sentinel 地址与 `mymaster` 名称；本地 Compose 可使用 `LKM_BOT_REDIS_URL=redis://redis:6379/4`。需要 Redis 鉴权时，直接 URL 可携带凭据；Sentinel 模式使用 `LKM_BOT_REDIS_PASSWORD`、`LKM_BOT_REDIS_SENTINEL_PASSWORD`，必须向 Bot 单独注入相应 Secret 键。

支持 Telegram 轮询、Lark socket、Discord 的账号级 active-passive。账号租约使用随机 token、15 秒 TTL、约 5 秒续约和保守本地截止时间；Redis 续约不确定即停。PostgreSQL 专用连接上的 advisory lock 防止 Redis 切主丢失租约时立即形成两个消费者。旧消费者清理结束后才释放数据库锁；接管时间取决于故障发现、数据库连接断开与平台 SDK 重连，不能仅凭 TTL 宣称秒级验收通过。其他长连接适配器必须先接入领导权协议，HA 模式拒绝加载它们。统一 webhook 入口可在各副本处理，消息进入共享重放保护。

SSO、入站消息、Cron 执行与跨副本发送先在 Redis 原子占位；PostgreSQL 执行记录保留跨 Redis 故障的重放保护。SSO 按票据剩余期限加 120 秒保留；入站消息保留 7 天；Cron 计划时间保留 366 天。存储故障拒绝执行。定期清理过期记录。

**平台外部副作用不具备通用的 exactly-once 协议。** 已占位、但在回复/执行确认前进程死亡的消息或任务，可能处于结果未知状态；系统不会自动再次发送以避免重复。切换演练必须对账这些记录，人工确认外部平台结果后再恢复。Telegram polling 的平台确认、Redis/PG 占位和外部发送无法组成一笔事务；本实现不承诺已消除该窗口。Cron 亦不自动重跑已占位但结果未知的时间槽。

## 共享文件与配置

`lkmbot-shared-data` 是新建 RWX PVC，承载插件、配置、FAISS、附件和临时媒体；生产使用 Longhorn，必须支持跨节点挂载、文件锁和原子 rename。它不会原地把旧 `lkmbot-data` RWO 卷改成 RWX。发布器发现旧 SQLite Bot 仍有运行副本时会拒绝切换，必须先停止旧实例并搬迁数据。知识库元数据进入 PG，文档按集合路径分 PG schema；FAISS 仍在共享文件上，并在读写时加文件锁、重新读取当前索引与原子替换文件。必须备份 PG 和 RWX，两者的写入不是同一事务。

配置初始化由共享文件锁串行化；保存时拒绝覆盖其他副本已经更新的文件。各副本约每 5 秒刷新共享配置、适配器、供应商、流水线、路由和插件代码。插件运行环境应由相同镜像提供；运行时安装第三方 Python 包仍会改变容器本地环境，生产应把新依赖加入镜像后滚动发布。插件自身的本地数据库、文件锁以外的进程状态或后台定时器，需要插件单独适配，不能由框架自动提供容灾。

面板签名密钥只从 `LKM_BOT_DASHBOARD_JWT_SECRET` 读取，并且不写回共享配置文件。各副本必须相同，至少 32 个随机字符。它与社区 SSO RS256 公钥、内部服务令牌分别配置。诊断 trace 存于共享 PostgreSQL 的 `bot_trace` schema，多副本共享；每个副本以主机名标识自己的 running trace，重启时只收敛本机遗留记录，其他主机上仍活跃的 trace 不会被误中断。

## 插件会话恢复接口

`SessionController.state` 必须是 JSON 数据。插件加载时，在每个副本注册同名、带版本的回调，再创建 waiter：

```python
from bot.core.utils.session_waiter import (
    DefaultSessionFilter, SessionWaiter, register_shared_session_handler,
)

async def continue_form(controller, event):
    step = controller.state.get("step", 1)
    # Validate the input and persist business state before sending a response.
    controller.stop()

register_shared_session_handler("my-plugin:form:v1", continue_form)
waiter = SessionWaiter(
    DefaultSessionFilter(), event.unified_msg_origin, False,
    recovery_handler="my-plugin:form:v1",
)
waiter.session_controller.state["step"] = 1
completion = waiter.start_wait(continue_form, timeout=60)
```

会话描述、截止时间、显式状态和消息历史保存在 Redis；其他副本在访问控制与预处理之后触发恢复回调。框架不序列化 Python 闭包、正在等待的协程栈、SDK 客户端或 WebSocket 对象。HA waiter 若没有注册恢复回调会直接拒绝。内置空 @ 等待已注册恢复回调；第三方插件需要按上述接口迁移。

WebSocket 仍由建立连接的 Pod 持有。连接状态和响应路由登记到 Redis，每个响应队列有容量、归属 token 和 TTL。主动消息可以到达另一 Pod 上的订阅者。新连接会收到 `t=session` 和 `session_id`；重连时带同一管理员身份及 `?session_id=...`，可恢复会话/对话标识，重新绑定聊天订阅并从 PG 读取历史。旧连接归属过期前会拒绝并发重连。未完成的音频帧、模型执行栈和已经断开的网络连接不能迁移，需重新提交当前话轮。

## 首次部署

在密钥系统配置：

- `LKM_BOT_DATABASE_URL=postgresql+psycopg://lkm_bot:<URL编码后的密码>@postgres:5432/lkm_bot`
- `LKM_BOT_DB_PASSWORD`：用于首次 PG bootstrap 建立独立角色；与连接 URL 中的密码一致。
- `LKM_BOT_DASHBOARD_JWT_SECRET`：独立随机会话密钥。
- 既有 SSO 公钥、Bot 内部服务令牌及平台账号配置。

`gen-secret.sh` 只输出配置值，不自动生成或轮换密钥。已有 PostgreSQL 集群不会重新执行 post_bootstrap：应由运维在停止 Bot 的维护窗口使用 `deploy/initdb/04-bot-db.sh` 建立角色与库，或提前提供外部托管的数据库。不向日志输出数据库 URL 或密码。

生产通过根 `.github/workflows/release.yml` 发布，需要额外设置 `REGISTRY_BOT_IMAGE`。工作流按根 gitlink 检出 Bot，源码门禁通过后构建独立 Bot 镜像，创建 schema version 2 的 service/auth/bot 三镜像 bundle。发布顺序为依赖、MinIO 初始化、auth/biz/bot 迁移、应用滚动与就绪等待。历史 version 1 bundle 只兼容不包含启用 Bot 的旧清单。

Bot 固定初始 2 副本，HPA 2–6，滚动发布 `maxUnavailable=1,maxSurge=0`（先替换一个副本，无需额外空闲节点）、PDB 至少保留 1 副本，并要求跨节点调度。kind 保持 Bot 0 副本；单节点不承担高可用验收。Pod 按节点均匀分散，反亲和改为偏好，允许三节点运行 6 副本；拓扑分散遵守节点 taint，节点退出后在剩余可调度节点继续分散。扩容仍受实际 CPU/内存容量限制。

## 旧 SQLite 搬迁

以下为生产切换操作步骤；2026-12-18 仅以构造的旧结构快照完成本地演练，真实生产快照尚未执行。

1. 停止全部旧 Bot 实例、平台轮询、Cron 和插件写入。先用旧系统完成历史会话 schema 升级，再冻结 SQLite；搬迁工具拒绝未升级的非空旧表。
2. 保存 SQLite 数据库及 WAL/SHM 的一致快照、插件/配置/附件/FAISS 文件，保留旧 RWO 卷。将快照与共享文件复制到新 RWX 卷；原 SQLite 作为只读回滚来源。
3. 在独立维护环境安装锁定依赖、配置目标 PG，然后盘点源数据：

   ```bash
   python scripts/migrate_sqlite_to_pg.py --sqlite-path /snapshot/data_v4.db --dry-run
   ```

4. 确认没有运行期写入后执行：

   ```bash
   python scripts/migrate_sqlite_to_pg.py \
     --sqlite-path /snapshot/data_v4.db \
     --database-url "$LKM_BOT_DATABASE_URL" --batch-size 250
   ```

   工具自动处理相邻按钮库、`knowledge_base/kb.db` 与数据目录下的文档集合库，可显式传入 `--button-callback-path` 和 `--knowledge-base-path`。源文件始终以 `mode=ro`、`query_only` 打开。目标按批提交，重跑从头核对已提交主键；已有主键内容不一致立即停止，不覆盖。每表输出源/目标计数及规范化 SHA-256，并校正 PG 序列。dry-run 输出的是原始 SQLite 校验和，格式与导入后的类型化校验和分别标注，二者不直接比较。
5. 在两副本 staging 中对账会话、偏好、按钮、知识库、卡片、定时任务及平台配置。按三镜像发布链路切换到 PG，并保持旧 SQLite 不可写。
6. 发生回滚时先停止新消费者。PG 已产生的新数据不能通过直接切回旧 SQLite 保留；必须先备份 PG/RWX 并完成数据恢复或反向对账，避免两个真相源同时写入。

## 验收清单

已在本机执行（2026-12-18）：

- [x] SQLite 搬迁/校验相关回归，以及 `tests/test_ha_storage.py`。
- [x] 独立 PG/Redis 下设置 `LKM_BOT_TEST_DATABASE_URL`、`LKM_BOT_TEST_REDIS_URL` 并声明 `LKM_BOT_HA=true`，执行 `tests/integration/test_bot_ha.py`；覆盖竞争选主、失租清理、Redis 丢失占位、共享限流、PG 读写、会话恢复、跨实例响应、Cron 去重、断点续跑和冲突拒绝。
- [x] 根部署合同、三镜像 bundle、迁移屏障、文档链接与四套 overlay 离线渲染（根 `tests/` 218 passed）。
- [x] 旧结构 fixture 的迁移 dry-run、全量导入、断点续跑、冲突拒绝和两端计数/校验和对账；以及 PG 逻辑备份恢复到新库。

仍需在真实 ≥3 节点集群或生产快照上执行：

- [ ] 镜像构建与推送、三镜像 bundle 实际发布和滚动门禁。
- [ ] 真实生产 SQLite 快照的迁移演练与生产切换对账。
- [ ] 逐项演练 Bot Pod/节点故障、PG 主库切换、Redis 主从切换与网络分区、旧 leader 长时间暂停、RWX 故障、滚动发布、WS 重连与平台重复投递；记录中断时间、重复/未知结果和恢复过程（步骤见 [HA 演练手册](./HA_DRILL_RUNBOOK.md)）。

只有上述验收和切换记录完成后，才能将 Bot 标记为已纳入生产高可用 SLA。
