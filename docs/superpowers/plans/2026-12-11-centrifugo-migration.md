# Centrifugo Chat Migration Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 把聊天从 Tinode 迁到「backend PG 权威消息 + Centrifugo 实时传输」，保持桌面 UI/业务接口不变，并完成全量历史迁移与强升级割接。

**Architecture:** 后端新增房间/成员/消息/已读模型与消息 API；发送落 PG 后经 outbox 发布到 Centrifugo；客户端用官方 `centrifuge` Dart SDK 替换手写 Tinode WS 适配层；割接时 `/v0/*` 返回 426，Tinode 缩 0 保留回滚窗口。

**Tech Stack:** FastAPI/SQLAlchemy/Alembic、Centrifugo v6(Redis engine)、Flutter `centrifuge` SDK、PostgreSQL、Redis、APISIX、FCM/APNs。

**Spec:** `docs/superpowers/specs/2026-12-11-centrifugo-chat-migration-design.md`

## 实现状态（2026-12-12）

Tasks 1–11 的主体代码、针对性用例及 Task 12 的割接门禁/runbook 已写入工作区。
**没有运行检查、安装依赖、渲染部署清单、执行 dry-run、真实导入或生产割接。**
运行/彩排/验收项保持未勾选；本轮未提交 Git。原操作入口与边界见聊天割接手册（`docs/CHAT_CUTOVER.md`，已随 Tinode 移除而删除）。

实施时修正的协议冲突：连接与订阅 JWT 都用 LKM UUID 作为 sub，usr account id 保留在业务数据；
订阅 token 绑定 connection id；Centrifugo HTTP API 使用 X-API-Key；OSS 没有断开 webhook，
在线状态改用 presence API + join/leave + 有 TTL 的客户端心跳。历史回放只依赖 PG。
导入器保留实际客户端的 topic:seq id、用户级删除；旧设备 token 在强升级后重注册，旧认证会话不复制。
Tinode 服务、旧客户端适配器与旧割接脚本均已移除，不再保留回滚窗口；旧库仅作为只读历史归档。

## Global Constraints

- `room_id` 沿用 Tinode topic 字符串；chat account id 沿用 `usr…`；迁移消息保留原 id。
- E2EE 服务端不可读；搜索保持客户端上报；推送不含正文。
- 多端同步用 per-room seq 游标；Centrifugo history 只做重连缓冲。
- 本仓约定：**不自动 git commit**；任务结束报告测试输出。
- 后端测试：在 `LKM-service/` 用 `PATH=.venv/bin .venv/bin/pytest -n 8 <paths>`；桌面 `flutter analyze && flutter test <paths>`。
- 不跑 `ruff format`；Dart 用仓库 formatter。
- 割接前旧客户端不升级到新版本；割接时 `/v0/*` 返回 426。

## Review Focus

- 并发发消息时每会话 seq 连续、无重复。
- 幂等重试（相同 `client_msg_id`）不产生第二条消息。
- 订阅鉴权：非成员/被封禁用户拿不到订阅 token，被踢后实时退订。
- E2EE：服务端不解析密文，推送/搜索不泄露正文。
- 割接后旧客户端被 426 拦截，不会静默丢消息。

---

### Task 1: 聊天数据模型与迁移

**Files:**
- Modify: `LKM-service/app/modules/chat/models.py`
- Create: `LKM-service/alembic/versions/0006_chat_realtime.py`
- Test: `LKM-service/tests/test_chat_models_realtime.py`

**Interfaces:**
- Produces：`ChatRoom`(`id: str` PK、`type`、`last_seq: int`、`created_at`)、
  `ChatMember`(`room_id`、`account_id: str`、`role`、`joined_at`)、
  `ChatMessage`(`id: str` PK、`room_id`、`sender_id: str`、`seq: int`、`kind`、`payload: dict`、
  `client_msg_id: str`、`created_at`、`deleted_at`、`recalled_by`)、
  `ChatReadCursor`(`room_id`、`account_id`、`read_seq`)。
- 唯一约束：`(room_id, seq)`、`(room_id, sender_id, client_msg_id)`。

- [x] **Step 1: 写模型约束测试**：重复 `(room_id, seq)` 报 IntegrityError；重复 client_msg_id 报错。
- [ ] **Step 2: 运行失败**
- [x] **Step 3: 建模型与迁移**（按 0001/0004 的命名风格；不修改已发布迁移）
- [ ] **Step 4: 运行通过**：迁移 upgrade/downgrade 在测试库执行。

### Task 2: 发送消息与 seq/幂等

**Files:**
- Create: `LKM-service/app/modules/chat/message_service.py`
- Test: `LKM-service/tests/test_chat_message_service.py`

**Interfaces:**
- `async def send_message(db, *, room_id, sender_id, client_msg_id, payload, kind="message") -> ChatMessage`
  - `SELECT ... FOR UPDATE` 锁 `ChatRoom` 行，`last_seq += 1`；
  - 先查 `(room_id, sender_id, client_msg_id)`，命中直接返回旧消息；
  - 同一事务写 `chat_messages` + realtime outbox。
- `async def recall_message(db, *, room_id, message_id, actor_id) -> ChatMessage`。

- [x] **Step 1: 写测试**：并发两次发送得到 seq 1/2；相同 client_msg_id 只产生一条。
- [ ] **Step 2: 运行失败**
- [x] **Step 3: 实现**
- [ ] **Step 4: 运行通过**

### Task 3: 历史、同步、已读

**Files:**
- Modify: `LKM-service/app/modules/chat/message_service.py`
- Test: `LKM-service/tests/test_chat_history_sync.py`

**Interfaces:**
- `async def list_messages(db, *, room_id, before_seq: int | None, limit: int) -> list[ChatMessage]`
- `async def sync_rooms(db, *, account_id, cursors: dict[str, int]) -> dict[str, list[ChatMessage]]`
- `async def mark_read(db, *, room_id, account_id, seq) -> int`
- 事件行（reaction/edit/pin/thread/forward/mention）与普通消息同表同 seq，按 `kind` 区分。

- [x] **Step 1: 写测试**：分页无重叠；sync 只返回每房间游标之后；已读单调不回退。
- [ ] **Step 2: 运行失败**
- [x] **Step 3: 实现**
- [ ] **Step 4: 运行通过**

### Task 4: 实时 outbox 与 Centrifugo 发布

**Files:**
- Modify: `LKM-service/app/bus/topics.py`（`RKEY_CHAT_REALTIME = "chat.realtime"`）
- Modify: `LKM-service/app/event_contract.py`（注册 `publish_chat_realtime`）
- Create: `LKM-service/app/modules/chat/realtime.py`
- Create: `LKM-service/app/modules/chat/tasks.py`
- Test: `LKM-service/tests/test_chat_realtime_publish.py`

**Interfaces:**
- `async def publish(room_id: str, event: str, payload: dict) -> None`：HTTP POST Centrifugo
  `/api/publish`，`X-API-Key: <api_key>`，Body `{"channel": f"room:{room_id}", ...}`。
- `async def enqueue_realtime(db, *, room_id, event, payload) -> None`：同事务写 outbox。
- worker handler `async def publish_chat_realtime(room_id: str, event: str, payload_json: str) -> None`。

- [x] **Step 1: 写测试**：payload 形状、URL/头正确；发布失败抛错进入 outbox 重试；重复 event_id 不重复发布。
- [ ] **Step 2: 运行失败**
- [x] **Step 3: 实现并接入 Task 2/3 的写入路径**
- [ ] **Step 4: 运行通过**

### Task 5: 连接 token 与订阅 token

**Files:**
- Create: `LKM-auth/auth/router_centrifugo.py`
- Modify: `LKM-auth/auth/main.py`（挂路由）
- Create: `LKM-service/app/modules/chat/subscription.py`
- Modify: `LKM-service/app/modules/chat/router.py`
- Test: `LKM-auth/tests/test_centrifugo_token.py`
- Test: `LKM-service/tests/test_chat_subscription_token.py`

**Interfaces:**
- auth：`POST /api/v1/auth/centrifugo/connect-token` → `{"token": str, "expires_at": iso}`，
  JWT `sub=<user uuid>`，HMAC `CENTRIFUGO_TOKEN_SECRET`，TTL 5 分钟。
- backend：`POST /api/v1/chat/rooms/{room_id}/subscription-token` →
  `{"token": str, "expires_at": iso}`；JWT `sub=<user uuid>` + `channel="room:<id>"`，
  HMAC `CENTRIFUGO_SUBSCRIPTION_SECRET`；先校验成员/封禁。
- 被踢/封禁：`async def ensure_unsubscribed(room_id, account_id)` 调 Centrifugo API
  `unsubscribe`/`disconnect`。

- [x] **Step 1: 写测试**：非成员 403；封禁 403；token 的 sub/channel 正确；TTL 正确。
- [ ] **Step 2: 运行失败**
- [x] **Step 3: 实现**
- [ ] **Step 4: 运行通过**

### Task 6: REST 端点与 schemas

**Files:**
- Modify: `LKM-service/app/modules/chat/router.py`
- Modify: `LKM-service/app/modules/chat/schemas.py`
- Test: `LKM-service/tests/test_chat_rooms.py`

**Interfaces:**
- `POST /chat/rooms/{room_id}/messages` → ChatMessage JSON
- `GET /chat/rooms/{room_id}/messages?before_seq=&limit=`
- `POST /chat/sync` body `{cursors: {room_id: int}}`
- `POST /chat/rooms/{room_id}/read` body `{seq: int}`
- `POST /chat/messages/{message_id}/recall`
- `POST /chat/realtime/webhook`（内部；连接/断开/订阅事件）

- [x] **Step 1: 写契约测试**：请求/响应字段、权限、404。
- [ ] **Step 2: 运行失败**
- [x] **Step 3: 实现路由**
- [ ] **Step 4: 运行通过**

### Task 7: 在线状态 API 与可选 webhook

**Files:**
- Create: `LKM-service/app/modules/chat/presence.py`
- Modify: `LKM-service/app/modules/chat/router.py`
- Test: `LKM-service/tests/test_chat_presence.py`

**Interfaces:**
- `async def on_connect(user_id: str, conn_id: str) -> None` / `on_disconnect(...)`：
  Redis ZSET `lkm:<env>:chat:online:<uid>`，每连接过期分数，TTL 由认证心跳刷新；在线设备判断以 Centrifugo presence API 为准。
- `async def online_users(uids: list[str]) -> set[str]`。
- webhook 用共享 secret 头校验；错误一律 401。

- [x] **Step 1: 写测试**：connect/disconnect 更新集合；伪造 secret 401。
- [ ] **Step 2: 运行失败**
- [x] **Step 3: 实现**
- [ ] **Step 4: 运行通过**

### Task 8: 桌面端传输层替换

**Files:**
- Create: `LKM-desktop/lib/chat/transport/chat_transport.dart`
- Create: `LKM-desktop/lib/chat/centrifugo/centrifugo_client.dart`
- Modify: `LKM-desktop/lib/chat/tinode/tinode_client.dart`（实现接口，保留灰度）
- Modify: `LKM-desktop/lib/chat/tinode/tinode_provider.dart`
- Modify: `LKM-desktop/lib/chat/backend/chat_backend.dart`（依赖接口）
- Modify: `LKM-desktop/pubspec.yaml`（`centrifuge: <pinned>`）
- Test: `LKM-desktop/test/chat/centrifugo_client_test.dart`

**Interfaces:**
- `abstract class ChatTransport`：`connect(String accessToken)`, `Stream<ChatEvent> events`,
  `subscribe(String roomId, {required String token})`, `unsubscribe(String roomId)`,
  `send(String roomId, Map payload, {required String clientMsgId})`, `history(...)`, `close()`。
- `CentrifugoClient` 用 `centrifuge` SDK：连接 `/connection/websocket`，订阅 `user:{uid}`；
  房间消息通过 backend REST 发送，实时事件从 `room:{id}` 接收并映射成现有 `ChatEvent`。
- `ChatBackend` 的公开方法签名不变。

- [x] **Step 1: 写接口与 fake transport 测试**：ChatBackend 在 fake 下行为与 Tinode 版本一致。
- [ ] **Step 2: 运行失败**
- [x] **Step 3: 实现 CentrifugoClient 与 provider 切换**
- [ ] **Step 4: 运行通过**：`flutter analyze && flutter test test/chat`。
- [ ] **Step 5: 手工验证**：连接/重连/收发/多端/离线补拉。

### Task 9: Tinode 全量数据迁移脚本

**Files:**
- Create: `LKM-service/scripts/migrate_tinode_chat.py`
- Test: `LKM-service/tests/test_migrate_tinode_chat.py`

**Interfaces:**
- 纯函数：`map_topic_to_room(topic) -> str`（恒等）、`map_user_uid(uid) -> str`、
  `normalize_message(row) -> dict`。
- CLI：`--dsn --dry-run --batch-size --since`；按 room 分批、断点续跑、幂等；
  输出每房间 `{messages, max_seq, checksum}`。

- [x] **Step 1: 写映射/对账单测**：p2p/grp topic、墓碑、已读、E2EE 密文不解析。
- [ ] **Step 2: 运行失败**
- [x] **Step 3: 实现脚本**
- [ ] **Step 4: dry-run 验证**：对 staging 快照输出与源库计数一致。

### Task 10: FCM/APNs 推送

**Files:**
- Create: `LKM-service/app/modules/notification/fcm.py`
- Create: `LKM-service/app/modules/notification/apns.py`
- Modify: `LKM-service/app/modules/notification/service.py`
- Modify: `LKM-service/app/config.py`
- Test: `LKM-service/tests/test_notification_fcm.py`
- Test: `LKM-service/tests/test_notification_apns.py`

**Interfaces:**
- `async def send_fcm(tokens: list[str], data: dict) -> list[str]`（返回失效 token）。
- `async def send_apns(tokens: list[str], payload: dict) -> list[str]`。
- 配置：FCM service account 文件、APNs `.p8`/key id/team id/bundle id。
- 触发：跳过在线设备；私聊/@提及默认推；群聊普通消息遵守 `notify_level`/`break_until`；
  E2EE 只带占位文案。

- [x] **Step 1: 写测试**：按平台选 sender；在线设备被跳过；E2EE 不含正文；失效 token 被返回。
- [ ] **Step 2: 运行失败**
- [x] **Step 3: 实现**
- [ ] **Step 4: 运行通过**

### Task 11: 部署 Centrifugo 与网关

**Files:**
- Create: `deploy/k8s/base/infra/centrifugo.yaml`
- Modify: `deploy/apisix/apisix.yaml`
- Modify: `deploy/apisix/render.sh`
- Modify: `deploy/k8s/gen-secret.sh`
- Modify: `deploy/k8s/base/gateway/config.yaml`

**Interfaces:**
- Centrifugo v6 Deployment 2 副本 + PDB；config：Redis engine 指向 `redis-realtime`，
  `token_hmac_secret_key`、`api_key`、`allowed_origins`、namespaces（history 100/5m）。
- APISIX：`/connection/websocket`（WS）→ centrifugo:8000；`/api` 不对外；
  旧 `/v0/*` 割接时返回 426。

- [x] **Step 1: 写清单与路由**
- [ ] **Step 2: 渲染验证**
- [ ] **Step 3: 演练**：kill 一个 Centrifugo Pod，客户端自动重连；Redis 主切换后恢复。

### Task 12: 割接门禁与验收

**Files:**
- Modify: `deploy/apisix/apisix.yaml`（`/v0/*` 426）
- Create: `docs/CHAT_CUTOVER.md`（runbook）
- Test: `LKM-desktop/test/chat/upgrade_gate_test.dart`（可选）

**Interfaces:**
- 割接顺序：停写 → 增量追平 → 对账 → 新客户端发布 → `/v0/*` 426 →
  Tinode 缩 0（保留 DB/卷 1–2 周）。
- 回滚：重新拉起 Tinode + 旧客户端重装；新库不回写。

- [ ] **Step 1: 用 staging 全量彩排**
- [ ] **Step 2: 执行故障演练**：Centrifugo Pod、Redis、backend、postgres 主切换。
- [ ] **Step 3: 输出割接记录与验收报告**
