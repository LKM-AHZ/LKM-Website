# 聊天栈迁移：Tinode → Centrifugo

- 日期：2026-12-11
- 状态：主体实现已写入（2026-12-12），未运行检查、迁移或割接，待验收
- 前置：`2026-12-11-ha-horizontal-scaling-design.md`（Redis/PG/APISIX 的 HA 基础）
- 已确认：旧客户端可强升级；推送补 FCM/APNs；全量历史迁移；E2EE 隐私模型不变；
  **不做 Tinode 3 节点过渡，直接切 Centrifugo**（迁移期间聊天不在 HA SLA 内）

## 1. 决策与边界

选择 Centrifugo 替换 Tinode，目标是：

- 实时层节点无本地持久状态，可任意加副本；
- 消息/会话/权限的真相回到 LKM 后端 PG，去掉 Tinode 黑盒库与实验性集群；
- 客户端实时传输换成 Centrifugo（官方 Dart SDK），业务 UI 不动。

**必须明确**：Centrifugo 只是传输层。消息持久化、历史、seq、会话、成员、ACL、已读、
离线补拉、撤回、presence 语义、推送都要 LKM 自己实现。这是一次聊天域重写，
不是换容器。按已确认决定，不部署 Tinode 3 节点过渡。

## 2. 现状与迁移面

### 2.1 已有、可复用

- 桌面端**没有 Tinode SDK**，是手写 JSON-over-WS，适配层干净：替换边界集中在
  `LKM-desktop/lib/chat/tinode/tinode_client.dart` 与 `tinode_provider.dart`，
  UI、本地缓存、`ChatBackend`/`ChatRealtimeService` 接口、REST 业务接口基本不动。
- 业务面已在 LKM PG：邀请/审批、群组、成员状态/禁言、举报、封禁、MLS、置顶、
  通话记录、`message_index`（`LKM-service/app/modules/chat`）。
- 附件已走 LKM 文件 API + MinIO；Tinode 的 `fs` media 客户端未使用
  （`deploy/tinode/tinode.conf.tmpl`、`chat/send/message_sender.dart`）。
- 通话走 LiveKit，Tinode 不信令。
- 身份映射 `tinode_links` 在 auth 库；迁移后可直接用 LKM user id。

### 2.2 Tinode 目前独有、必须自建

| 能力 | 现在 | 迁移后 |
|---|---|---|
| 消息持久化 + 全局 seq + 历史分页 | Tinode DB | 后端 `chat_messages` + 每会话 seq |
| Topic/订阅/ACL | Tinode | 后端 room/member + 订阅 token |
| 成员增删/踢人 | Tinode + 部分后端 | 后端统一，事件广播 |
| 已读/未读游标 | Tinode note | 后端 `read_cursors` |
| presence/typing | Tinode info/pres | Centrifugo presence API + join/leave + TTL 心跳 |
| 撤回/墓碑 | Tinode | 后端 tombstone + 事件 |
| 离线补拉 | Tinode sync | 后端 `/chat/sync` + seq 游标 |
| 聊天离线推送 | Tinode push 关闭 | 新增：worker 消费消息事件 → 推送 |

网关 `/v0/*`（`deploy/apisix/apisix.yaml:215-238`）与 auth 的 Tinode REST 桥
（`LKM-auth/auth/router_internal_tinode.py`）在切换完成后下线。

## 3. 目标架构

```
桌面端 ──WS──> APISIX ──> Centrifugo ×2+（Redis engine）
   │                         ▲
   │ REST/GraphQL            │ publish / disconnect / presence API
   └──────────> backend ─────┘
                   │
             PostgreSQL（会话/消息/游标/墓碑）
             Redis（在线状态、Centrifugo pub/sub/history 缓冲）
             MinIO（附件）
```

### 3.1 通道模型

- `room:{room_id}`：会话消息、typing、已读事件、成员事件。
- `user:{uid}`：多端同步、跨设备事件、强制下线/封禁通知。
- 历史缓冲：Centrifugo history 只做重连缓冲（如 100 条 / 5 分钟），权威历史在 PG。
- 客户端只收不直接写消息；写操作一律走 backend REST/GraphQL。

### 3.2 鉴权与身份

- 连接：客户端用 LKM access token 换短期 Centrifugo JWT（`sub=user_id`），
  auth 签发；`user:{uid}` 自动订阅。
- 订阅房间：进入房间时向后端取短期订阅 token（含 room_id/user_id，TTL 5 分钟），
  后端校验成员/封禁；被踢/封禁时后端调用 Centrifugo API `unsubscribe`/`disconnect`。
- Centrifugo API key 只给 backend，不暴露公网；`/api` 路由不对外。
- 身份兼容：现有客户端与表以 Tinode `usr…` 作为账号 id（`chatMemberJson`、
  `ChatMemberState.account_id`、`chat_message_index.sender_uid`）。迁移期**保留
  `usr…` 作为不透明的 chat account id**，由映射表关联 LKM UUID；`tinode_links`
  改名为 `chat_account_links` 长期保留，不再代表 Tinode 依赖。若未来要全量改 UUID，
  单独做一次 API 与本地缓存迁移，不与本次切换叠加。

### 3.3 消息与一致性

- 发送：`POST /chat/rooms/{id}/messages`，带客户端 `client_msg_id` 幂等键；
  后端事务内分配 `seq = max(seq)+1`（行锁/序列），落库后通过 outbox 投递
  Centrifugo publish，失败重试；客户端以 `message_id` 去重。
- 排序：每会话单调递增 seq；历史按 seq 分页。
- 消息 id：**迁移消息保留 Tinode 现有 id（含客户端 `topic:seq` 回退形态），新消息生成
  UUID**；id 按不透明字符串处理，回复/转发/反应/置顶引用不需要改写，客户端本地库不重置。
- 已读：`POST /chat/rooms/{id}/read` 更新游标，广播 `read` 事件。
- 撤回/删除：写墓碑，广播 tombstone；历史查询过滤。
- 多端同步：**per-room seq 游标**，不是单一全局游标。`/chat/sync` 接收
  `{room_id: last_seq}`（或分房间拉历史），PG 保留全部历史，离线多久都能补；
  `user:{uid}` 只承载实时事件与强制刷新信号，不承担权威补拉。
- 复合事件：反应、编辑、置顶、线程、转发、@提及继续作为 `chat_messages` 里的事件行
  存储（与现有客户端 `messages.*` 行为一致），seq 与消息同序；不新建独立表。
- 离线推送：worker 消费消息事件，对不在线设备发 push（华为推送已有 worker）。

### 3.4 部署

- Centrifugo v6，2+ 副本，`topologySpreadConstraints` + PDB；无状态。
- Redis engine：独立 `redis-realtime`（Sentinel HA），与 `redis-core` 隔离，
  避免聊天 pub/sub 影响锁/限流。
- APISIX 新增 `/connection/*`（WS）与必需的 client 端点；旧 `/v0/*` 在切换期保留。
- presence API 查询 + 房间 join/leave + 认证客户端 TTL 心跳维护在线状态；
  OSS 不提供 disconnect webhook，节点异常后依靠过期收敛，窗口需演练验证。
- 客户端 SDK：官方 `centrifuge` Dart 包（无 v1，锁具体版本；内部 protobuf）。
  若包不满足（鸿蒙/Web），用现有 `web_socket_channel` 写最小客户端，协议 JSON。

### 3.5 强升级与割接门禁

- 新客户端连 `/connection/websocket`；旧客户端只连 Tinode `/v0/channels`。
  割接时把 `/v0/*` 在网关层改为返回 `426 Upgrade Required`（带下载/升级地址），
  旧客户端即无法建立聊天连接，只能升级。
- 强升级前提已确认可执行；仍需在发布前确认各渠道（桌面自动更新、Android、iOS、
  鸿蒙 AGC、Web）都能拿到新版本，避免 426 之后用户无路可走。
- 新客户端上报版本号，用于割接前后统计；旧客户端无法上报，用 Tinode 连接数
  下降到 0 作为额外信号。
- 回滚窗口内 Tinode Deployment 缩到 0 但保留 DB/卷（不删），回滚时重新拉起；
  旧版客户端需能从分发渠道重新安装。

### 3.6 推送（FCM / APNs / 华为）

- 发送方：复用 notification worker，新增 FCM HTTP v1（Android/Web）与 APNs
  token-based（iOS）发送器；华为推送保持现状。
- 触发：消息事件 → 收件人设备；**跳过有活跃 Centrifugo 连接的设备**（presence API 和安装 ID 区分设备）；私聊与 @提及默认推送，群聊普通消息遵循用户
  `notify_level` / 免打扰设置。
- E2EE 消息推送只带「新消息」占位与会话 id，不带正文；非 E2EE 是否带预览按用户设置。
- 凭据前提：FCM service account JSON、APNs `.p8` + key id/team id 进 Secret；
  设备 token 注册已有，补过期/注销清理。
- 推送按 `(message_id, device_id)` 幂等，支持 collapse key，避免重连风暴重复提醒。

## 4. 数据模型（新增）

- `chat_rooms`：`id`（**沿用现有 Tinode topic 字符串**，保留 p2p/grp 前缀）、type、
  名称/头像/owner、public 标志、last_seq、created_at。沿用 topic 字符串是为了让
  `ChatMessagePin/ChatInvite/ChatCall/ChatMemberState/message_index/e2ee_groups.chat_room_id`
  以及客户端 MLS group id（`room:<room_id>`）和本地缓存全部免迁移；代价是 id 形态不干净，
  换取切换风险最小。
- `chat_members`：room_id、account_id（`usr…` 不等宽字符串）、role、joined_at、
  禁言字段；迁移自 Tinode subscriptions。
- `chat_messages`：id（text，迁移消息保留原 id，新消息 UUID）、room_id、sender_id、
  seq、type、payload(JSON/密文)、client_msg_id(unique)、created_at、edited_at、
  deleted_at、recalled_by。
- `chat_read_cursors`：room_id、account_id、read_seq、updated_at。
- `chat_room_events`/outbox：成员变更、封禁、置顶等事件，供广播与推送。
- E2EE/MLS：服务端继续**内容不可读**，只存密文与 MLS 元数据；迁移不做内容对账。
- 现有 `chat_groups/group_rooms` 是用户的会话分组 UI，**不是聊天房间**，不复用为
  room 表；`member_states/room_mls/message_index` 复用，外键改用 `chat_rooms.id`。

## 5. 迁移步骤

### 阶段 0：原型验证（1 条链路）

- 起单节点 Centrifugo + Redis，桌面端分支接入官方 Dart SDK；
- 验证：APISIX WS upgrade、JWT 连接、房间订阅 token、发送/收发/重连、
  多端同步、后台 publish、断线恢复。
- 产出：协议封装层与压测脚本；不迁数据。

### 阶段 1：后端 IM 核心

1. 建 `chat_rooms`/`chat_members`/`chat_messages`/`chat_read_cursors`（expand/contract），
   迁移映射表 `chat_account_links`。
2. 发送/历史/同步/已读/撤回/复合事件 API + 幂等键 + seq 分配。
3. outbox → Centrifugo publish；成员/封禁事件广播与强制退订。
4. 订阅 token 签发；连接/断开 webhook → 在线状态。
5. 搜索索引：**保持现有隐私模型**——E2EE 房间索引由客户端上报，服务端不解析密文；
   非 E2EE 由消息写入驱动 `message_index`。
6. 推送：离线消息事件接 worker-notification，新增 FCM/APNs 发送器，华为保持；
   E2EE 消息正文用「新消息」占位，不泄露内容；跳过在线设备。
7. 割接门禁：`/v0/*` 426 开关、版本统计、Tinode 缩 0 的保留策略。

### 阶段 2：客户端切换（feature flag）

- 用 Centrifugo client 实现现有 `tinode_client` 的接口；`ChatBackend` 不改。
- 发送/历史/同步改调后端新 API；实时事件映射成现有 packet。
- 双轨构建：Tinode 与 Centrifugo 两个后端地址，内部灰度，UI 不动。
- 测试：现有 chat 单测改假 WS；新增重连、乱序、重复消息、离线补拉用例。

### 阶段 3：数据迁移与割接

1. **全量历史**迁移。先用 `pg_dump`/逻辑导出做一次 bulk 快照（Tinode 继续在线），
   再按消息 id/seq 做增量追赶；导出 users/topics/subscriptions/messages/read 状态/
   设备表（以实际 schema 为准），通过 `chat_account_links`（原 `tinode_links`）
   映射到 LKM UUID；**topic 字符串直接作为新 `chat_rooms.id`**。
2. 转换：p2p topic → 单聊 room；group topic → 群 room；消息保留原 id/seq/时间/
   发送者/墓碑；已读映射到 `chat_read_cursors`；附件元数据已在 MinIO，不改。
   导入按 room 分批、可断点续跑、幂等。
3. 对账：会话数、成员数、消息数、每会话 seq 连续性、发送者映射、已读、
   抽样内容哈希；E2EE 只比对密文与 MLS 元数据，不解密。
4. 割接窗口：停写 → 增量追平 → 全量校验 → 切流量/发布新客户端 →
   `/v0/*` 返回 426；Tinode 缩到 0、保留 DB/卷作为回滚窗口（建议 1–2 周）。
5. 旧客户端门禁：强升级已确认可执行；仍然不做双写，避免两套消息真相。
6. 回滚：重新拉起 Tinode + 客户端重装旧版；新库只进不回，明确不会反向同步。

### 阶段 4：下线 Tinode

- 移除 `/v0/*` 路由、Tinode StatefulSet/卷、tinode DB、REST 桥；
- `tinode_links` 改名为 `chat_account_links` 长期保留（`usr…` 仍是 chat account id），
  不在本次删除；
- 保留归档备份与导出脚本；
- 删除 desktop 的 Tinode 适配层与测试。

## 6. 验收

- 功能对齐：单聊/群聊/成员/邀请审批/禁言/举报/封禁/撤回/已读/typing/presence/
  离线补拉/多端同步/附件/通话/搜索/推送逐项通过。
- 复合事件对齐：反应、编辑、置顶、线程、转发、@提及沿用现有事件行语义并通过回归。
- E2EE/MLS：密文与 MLS 元数据完整迁移；服务端仍不可读；推送不含正文；
  客户端上报的 E2EE 搜索索引行为不变。
- 消息：每会话 seq 连续、无重复、无丢失；迁移消息保留原 id；幂等重试不产生重复消息。
- 故障：kill 任一 Centrifugo Pod、Redis master、backend Pod：客户端自动重连，
  离线消息补拉完整；presence 误差在约定窗口内。
- 客户端：UI/golden 不变；重连/乱序/重复/离线用例通过。
- 强升级：割接后旧客户端被 426 拦截并引导升级；各渠道新版本可安装、可回滚。
- 推送：FCM/APNs/华为逐平台验证；在线设备不推；免打扰/通知等级生效；
  E2EE 推送不含正文。
- 全量迁移：历史消息一条不少、id/seq 保持、随机房间抽样比对通过。
- 压测：目标并发连接与消息吞吐（由基线确定），N-1 节点仍满足 SLO。

## 7. 风险

| 风险 | 影响 | 缓解 |
|---|---|---|
| 自建 IM 工作量被低估 | 迁移延期 | 阶段 0 原型先验证；按功能矩阵逐项验收 |
| 消息真相双写 | 数据分叉 | 明确单写、割接窗口、旧客户端门禁 |
| Centrifugo history 被当成权威 | 离线丢消息 | history 只做重连缓冲，历史/补拉以 PG 为准 |
| presence 最终一致 | 在线状态残留 | 文档化窗口；关键场景以连接 webhook/客户端状态为准 |
| Dart SDK 无 v1 | 升级破坏 | 锁版本；封装适配层，便于替换 |
| Tinode 数据迁移黑盒 | 丢历史/映射错 | 先 dry-run + 对账；保留只读回滚窗口 |
| 推送此前未落地 | 离线触达缺失 | 阶段 1 一并接 worker-notification，单独验收 |
| 旧客户端无法升级 | 聊天不可用 | 版本门禁 + 明确升级窗口；必要时短期保留 Tinode 只读 |
| 强升级渠道不一致 | 部分平台割接后无法使用 | 发布前逐渠道演练；426 页面给下载地址；保留 Tinode 卷与旧包 |
| 全量历史导入时间长/中断 | 割接窗口拉长 | bulk + 增量追赶、断点续跑、按 room 对账 |
| FCM/APNs 凭据或推送策略出错 | 离线触达失败 | 凭据进 Secret；逐平台验收；在线设备抑制可回退 |
| E2EE 被服务端索引破坏 | 隐私泄露 | 密文只存不解析；搜索走客户端上报；推送用占位文案 |
| 复合事件被当成普通消息丢掉 | 功能回归 | 反应/编辑/置顶/线程/转发/提及按事件行迁移并进验收矩阵 |

## 8. 构建判断与待确认项

构建判断（已按评审收紧）：

- 通道命名 `room:{id}` / `user:{uid}`；订阅用短期 token，不用全量 channel claim。
- **room_id 沿用 Tinode topic 字符串**，避免重写 pins/calls/MLS/客户端缓存。
- **chat account id 保留 `usr…`**，`tinode_links` 改名长期保留；不在本次改 UUID。
- **迁移消息保留原 id**，新消息用 UUID；引用与客户端本地库不重写。
- 多端同步用 **per-room seq 游标**；`user:{uid}` 只做实时事件。
- 反应/编辑/置顶/线程/转发/@提及继续作为 `chat_messages` 事件行。
- E2EE 保持服务端不可读；搜索维持客户端上报；推送不含正文。
- 所有消息写入走 backend；typing 可走房间直发（无历史），其余事件走 backend。
- Centrifugo v6 + 官方 `centrifuge` Dart SDK，锁具体版本。
- 独立 `redis-realtime`，不与锁/限流共用实例。
- 不做双写；割接窗口 + 版本门禁 + Tinode 只读回滚。
- 过渡期：不部署 Tinode 3 节点；迁移与验收完成前聊天不计入 HA SLA。

已确认的决定：

1. 旧客户端强升级可执行；割接时网关对 `/v0/*` 返回 426，旧版只能升级。
2. 推送补 FCM/APNs，华为保持；在线设备不推，群聊普通消息遵守通知等级/免打扰。
3. 全量历史迁移；Tinode 缩 0 保留 DB/卷 1–2 周作回滚窗口。
4. E2EE 保持服务端不可读、搜索客户端上报、推送不含正文。
5. 不做 Tinode 3 节点过渡，直接切 Centrifugo；迁移期间聊天不在 HA SLA 内，
   Centrifugo 上线后纳入。

部署前置（不改变架构）：

- FCM service account、APNs `.p8`/key id/team id、华为推送凭据进入 Secret；
- 各客户端分发渠道的强升级通道可用；
- 目标 PG 存储容量足以容纳全量历史（含索引与备份）。


## 9. 实现交付说明（2026-12-12）

主体实现、迁移工具与部署阶段已写入，实际验证和割接尚未执行。
协议落地采用同一 UUID subject 的连接/订阅 JWT、connection-bound 房间 token、
X-API-Key HTTP API，以及 presence API/join-leave/TTL 心跳；不依赖 OSS 不提供的断开 webhook。
完整交付说明、操作顺序、回滚边界与未执行验收原见聊天割接手册（`docs/CHAT_CUTOVER.md`，已随 Tinode 移除而删除）。
