# Bot HA Refactor Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 让 LKM-bot 面板与平台适配器在 2+ 副本下不重复消费、不共享 SQLite 单写者，单节点故障自动接管。

**Architecture:** SQLite → PostgreSQL（共享 PG 集群）；会话/票据/限流/在线状态 → Redis；平台长连接与 APScheduler 用 Redis 租约选主；面板与 HTTP 无状态、可多副本。

**Tech Stack:** Python/SQLModel/SQLAlchemy、PostgreSQL、Redis、APScheduler、FastAPI dashboard。

**Spec:** `docs/superpowers/specs/2026-12-11-ha-horizontal-scaling-design.md` §4.6

## Implementation status — 2026-12-12

任务 1–9 的主体实现已写入 Bot 子模块和根部署链路：PG 工厂与 Alembic 链、方言 SQL、
知识库/文档/按钮/卡片共享存储、只读 SQLite 搬迁、Redis 票据/限流/可恢复会话/响应路由、
账号选主与 PG 辅助锁、Cron 时间槽去重、Life 后台选主、双副本/PDB/RWX、三镜像发布及
migrate-bot 屏障。新增风险用例已编写；仅解析更新了 uv.lock，没有安装依赖。

**2026-12-18 本地验证更新**：`tests/test_ha_storage.py` 等回归 195 passed；独立 PG 16 +
Redis 7 下 `tests/integration/test_bot_ha.py` 6 passed（选主、失租、占位/限流、会话恢复、
跨实例响应、Cron 去重、迁移续跑/冲突拒绝）；旧结构 SQLite fixture 的迁移 dry-run/全量导入/
重跑/冲突拒绝对账与 PG 备份恢复通过；根 `tests/` 218 passed，四套 overlay 离线渲染通过。
期间修复迁移脚本复用已关闭连接写进度表的问题。

**仍未执行**：镜像构建推送、集群部署与 apply、真实生产 SQLite 快照切换、Pod/节点/存储/
网络故障注入。任务 10 未完成；不能将主体代码落地等同于 SLA 验收。原步骤中的 TDD “运行
失败/运行通过/演练”复选框保持原样。插件会话需显式恢复回调和 JSON 状态；未适配的长连接
插件拒绝在 HA 中加载。外部平台发送与确认存在结果未知窗口，不宣称 exactly-once 或无损接管。
接口、切换步骤与验收项见 [Bot 高可用交付与切换](../../BOT_HA.md)，集群演练步骤见
[HA 演练手册](../../HA_DRILL_RUNBOOK.md)。

## Global Constraints

- 本仓约定：**不自动 git commit**；任务结束报告测试输出。
- Bot 测试从 `LKM-bot/` 用 `PATH=.venv/bin .venv/bin/pytest -n 8 <paths>`；裸 `uv run` 会改写 `uv.lock`。
- 不跑 `ruff format`；只跑 `ruff check`。
- 迁移期间旧 SQLite 保留只读；切换后 `data/data_v4.db` 不再作为运行期真相。
- 平台适配器按账号 active-passive；同一账号同一时刻只有一个消费者。

## Review Focus

- SQLite 专用 SQL（upsert、`json_each`、`json_extract`）在 PG 上行为一致。
- 两个副本同时启动不会重复注册/执行 cron。
- 平台长连接 leader 切换后不重复回复、不漏消息。
- SSO 票据跨副本只能消费一次。
- 面板 JWT 密钥与配置在各副本一致。

---

### Task 1: 数据库 URL 与 PG 初始化

**Files:**
- Modify: `LKM-bot/bot/core/config/default.py:39`（`DB_PATH`）
- Modify: `LKM-bot/bot/core/db/sqlite.py:133-186`（`SQLiteDatabase`）
- Modify: `LKM-bot/bot/core/db/__init__.py`（工厂）
- Test: `LKM-bot/tests/test_db_backend.py`

**Interfaces:**
- 新增 `LKM_BOT_DATABASE_URL`（默认保持 `sqlite+aiosqlite:///<data>/data_v4.db`）。
- `create_database(url: str) -> BaseDatabase`；默认 SQLite 行为不变。
- PG 初始化用 `pg_advisory_lock` 串行化 `create_all` 与补列，避免多副本竞态。

- [ ] **Step 1: 写测试**：默认 URL 是 SQLite；显式 PG URL 时引擎 dialect 为 postgresql；初始化幂等。
- [ ] **Step 2: 运行失败**
- [x] **Step 3: 实现 URL 解析与初始化锁**
- [ ] **Step 4: 运行通过（SQLite 全量回归 + 可选 PG 集成）**

### Task 2: 方言相关 SQL 收口

**Files:**
- Modify: `LKM-bot/bot/core/db/sqlite.py`（`sqlite_insert`、JSON 搜索、upsert）
- Test: `LKM-bot/tests/test_db_dialect_parity.py`

**Interfaces:**
- 新增 `_upsert(stmt)` 辅助：SQLite 用 `sqlite_insert(...).on_conflict_do_update`，
  PG 用 `postgresql.insert(...).on_conflict_do_update`。
- 会话搜索的 `json_each/json_extract` 改为方言分支：PG 用 `jsonb_array_elements` / `->>`。
- 不再出现只有 SQLite 能解析的裸 SQL 常量。

- [ ] **Step 1: 写 parity 测试**：同一组读写（UmoAlias/UmoSender/会话搜索）在 SQLite 与 PG 结果一致。
- [ ] **Step 2: 运行失败**
- [x] **Step 3: 改查询并保留 SQLite 分支**
- [ ] **Step 4: 运行通过**

### Task 3: 辅助 SQLite 存储迁移

**Files:**
- Modify: `LKM-bot/bot/core/knowledge_base/kb_db_sqlite.py`
- Modify: `LKM-bot/bot/core/platform/button_interaction.py:36-39`
- Test: `LKM-bot/tests/test_aux_storage.py`

**Interfaces:**
- 知识库与按钮交互状态改走同一个 `BaseDatabase`（PG）或明确的共享存储；
  不再各自打开 `data/*.db` 文件。

- [ ] **Step 1: 写测试**：同一 bot 账号在两个实例下读到同一知识库/按钮状态。
- [ ] **Step 2: 运行失败**
- [x] **Step 3: 迁移到共享 DB**
- [ ] **Step 4: 运行通过**

### Task 4: SQLite → PostgreSQL 数据搬迁

**Files:**
- Create: `LKM-bot/scripts/migrate_sqlite_to_pg.py`
- Test: `LKM-bot/tests/test_migrate_sqlite_to_pg.py`

**Interfaces:**
- CLI：`--sqlite-path --database-url --dry-run --batch-size`；
  按表导入、可断点续跑、幂等；输出每表计数与校验和。

- [ ] **Step 1: 写映射/计数测试**（fixture SQLite）
- [ ] **Step 2: 运行失败**
- [x] **Step 3: 实现脚本**
- [ ] **Step 4: dry-run 对账通过**

### Task 5: SSO jti 与限流落 Redis

**Files:**
- Modify: `LKM-bot/bot/lkm/sso.py:27,120-140`（`_consumed_jti`）
- Modify: `LKM-bot/bot/core/pipeline/rate_limit_check/stage.py`
- Modify: `LKM-bot/bot/core/config/default.py`（Redis URL）
- Test: `LKM-bot/tests/test_sso_jti_redis.py`

**Interfaces:**
- `_consume_jti(jti, expires_at) -> bool` 改为 Redis `SET NX EX`；
  key `lkm:bot:sso:jti:<jti>`，TTL = max(expires_at-now, 0)+120s。
- 限流窗口改 Redis INCR/ZSET，跨副本共享。

- [ ] **Step 1: 写测试**：同一 jti 第二次返回 False；并发消费只有一个成功。
- [ ] **Step 2: 运行失败**
- [x] **Step 3: 实现 Redis 版并保留 Redis 不可用时 fail-closed**
- [ ] **Step 4: 运行通过**

### Task 6: 会话与面板状态共享

**Files:**
- Modify: `LKM-bot/bot/core/utils/session_waiter.py:14`
- Modify: `LKM-bot/bot/dashboard/services/live_chat_service.py:57-134`
- Modify: `LKM-bot/bot/core/message/interactive_ui.py`（`star_map`）
- Test: `LKM-bot/tests/test_shared_sessions.py`

**Interfaces:**
- `USER_SESSIONS`、LiveChat WS 连接表、按钮交互状态改 Redis；
  key 前缀 `lkm:bot:session:` / `lkm:bot:livechat:` / `lkm:bot:ui:`。
- 面板 JWT 保持无状态，密钥从 Secret/共享配置读取。

- [ ] **Step 1: 写测试**：两个实例共享同一会话；断线后另一个实例能继续响应。
- [ ] **Step 2: 运行失败**
- [x] **Step 3: 实现 Redis 存储**
- [ ] **Step 4: 运行通过**

### Task 7: 平台适配器选主

**Files:**
- Create: `LKM-bot/bot/core/distributed/lease.py`
- Modify: `LKM-bot/bot/core/platform/sources/telegram/tg_adapter.py`
- Modify: `LKM-bot/bot/core/platform/sources/lark/lark_adapter.py`
- Modify: `LKM-bot/bot/core/platform/sources/discord/discord_platform_adapter.py`
- Test: `LKM-bot/tests/test_adapter_leader.py`

**Interfaces:**
- `Lease(name: str, ttl_s: int)`：`async def acquire() -> bool`、`async def renew() -> bool`、
  `async def release()`；Redis `SET NX EX` + token 释放。
- 每个平台账号一个 lease key（`lkm:bot:adapter:<platform>:<account_id>`）；
  非 leader 不建立长连接；leader 丢失后另一副本接管。

- [ ] **Step 1: 写测试**：两个 fake adapter 只有一个开始轮询；leader 释放后第二个接管。
- [ ] **Step 2: 运行失败**
- [x] **Step 3: 实现并接入适配器启动**
- [ ] **Step 4: 运行通过**

### Task 8: Cron 单 leader 与执行账本

**Files:**
- Modify: `LKM-bot/bot/core/cron/manager.py:116-155`
- Test: `LKM-bot/tests/test_cron_leader.py`

**Interfaces:**
- `CronJobManager.start()` 先抢 `lkm:bot:cron:leader` 租约；非 leader 不同步/不注册 job。
- 每次执行写 `(job_id, scheduled_at)` 账本（Redis SET NX），防止接管后重复跑。

- [ ] **Step 1: 写测试**：两个 manager 只有一个执行；同一 schedule 不重复。
- [ ] **Step 2: 运行失败**
- [x] **Step 3: 实现**
- [ ] **Step 4: 运行通过**

### Task 9: 多副本部署与配置统一

**Files:**
- Modify: `deploy/k8s/base/app/lkmbot.yaml`
- Modify: `docker-compose.yml`（bot 服务环境，仅本地）
- Modify: `deploy/k8s/gen-secret.sh`（面板 JWT/Redis/PG）

**Interfaces:**
- `replicas: 2`、RollingUpdate、PDB、反亲和；
- `LKM_BOT_DATABASE_URL` 指向共享 PG；Redis URL 指向 `redis-core`；
- 插件/配置目录改 RWX 或镜像内只读；`data/temp` 改 RWX/S3；
- 探针保持 tcpSocket。

- [x] **Step 1: 改清单**
- [ ] **Step 2: 渲染验证**
- [ ] **Step 3: 演练**：kill 一个 bot Pod，面板 HTTP 不中断；平台适配器在秒级内接管。

### Task 10: 验收与切换

- [ ] **Step 1:** staging 跑完整回归，确认面板/适配器/cron 无重复。
- [ ] **Step 2:** 执行 SQLite→PG dry-run + 增量切换，保留 SQLite 只读回滚窗口。
- [ ] **Step 3:** 输出切换记录与故障演练结果。
