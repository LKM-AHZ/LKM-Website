# 聊天迁移与割接

2026-12-12：聊天迁移主体代码已写入，**尚未运行检查、迁移或割接，尚未验收**。
默认栈继续使用 Tinode。本文中的命令是后续执行步骤，本轮没有执行。

## 交付范围

| 层 | 实现 |
| --- | --- |
| AUTH | `/auth/centrifugo/connect-token`，5 分钟连接 JWT；保留既有 chat account id；新用户无需 Tinode 建号 |
| 身份 | `chat_account_links` 保留原映射；`TinodeLink` Python 名称和 `tinode_links` 可更新视图供旧桥回滚 |
| PG | 房间、成员、消息/事件、已读游标、搬迁进度、推送收据；业务迁移 `0006_chat_realtime` |
| 消息 | 房间行锁分配 seq；按房间/发送者/client_msg_id 幂等；消息与 realtime/push outbox 同事务 |
| 权限 | 成员、禁言、封禁；编辑/删除/文件补全仅作者或管理员；置顶需管理权限；移出后搜索也不可见 |
| 实时 | Centrifugo HTTP API + Redis engine；房间通道只广播消息 ID，内容由带 ACL 的 REST 返回 |
| 桌面 | `ChatTransport`；官方 `centrifuge` 0.21.0；保留原 packet/UI，编译参数选择传输层 |
| 恢复 | 重连与实时唤醒按房间 PG seq 补拉，限量分页；重复唤醒不作为新消息；Redis history 只是缓冲 |
| 删除 | 原消息墓碑 + 新 seq 删除事件；同步已越过原消息的设备仍能看见撤回；清理搜索与置顶快照 |
| 搜索 | 非 E2EE 消息由 worker 更新账号隔离索引；保留客户端上报；服务器不解密 E2EE |
| 在线 | Centrifugo presence 查询、房间 join/leave 和客户端心跳；每连接过期，不依赖不存在的 disconnect webhook |
| 推送 | FCM HTTP v1、APNs HTTP/2、原华为发送器；按安装 ID 跳过在线设备，支持免打扰/通知等级/已读/屏蔽；仅占位文案 |
| 搬迁 | 只读快照、身份 HTTP 导出、按房间分批、重复导入比对、完整 checksum；处理全局与用户级删除 |
| 部署 | Centrifugo 两副本、PDB、跨节点调度、独立 realtime Sentinel；冻结与割接 overlay、426 网关门禁 |

AUTH 迁移 `0005_chat_account_links` 只更名并保留兼容视图，不重写 account id。
业务迁移接在既有 `0005_drop_role_permissions` 后，使用 `0006_chat_realtime`，不创建第二条 head。
AUTH 的旧 create_all 通道在建表之前完成身份表更名；若两张物理身份表已同时存在，拒绝启动，要求先对账。
新库的 AUTH 基线已按当前 metadata 建表，后续更名迁移允许该形态，不会重复更名。
消息 id 为不透明字符串，历史沿用客户端实际使用的 `topic:seq`；PG SERIAL 主键不是旧客户端的消息 ID。

## 配置

新链路需要同一套非空配置同时进入 AUTH、backend 和 worker：

- `LKM_CHAT_TRANSPORT=centrifugo`；`LKM_CHAT_WRITES_ENABLED` 仅在割接后设为 `true`。
- `LKM_CENTRIFUGO_URL=http://centrifugo:8000`。
- `LKM_CENTRIFUGO_TOKEN_SECRET`、`LKM_CENTRIFUGO_SUBSCRIPTION_SECRET`、`LKM_CENTRIFUGO_API_KEY`：各自独立的至少 32 字符随机值。
- `LKM_CENTRIFUGO_ALLOWED_ORIGINS` 为**空格分隔**的真实 Web origins，生产替换 localhost，不使用 `*`。
- 网关 `LKM_CHAT_GATEWAY_PHASE=legacy|frozen|cutover`。`frozen` 返回 503，`cutover` 返回 426。
- 可选内部 presence webhook 的 `LKM_CENTRIFUGO_WEBHOOK_SECRET`；没有配置不接受调用。
- FCM service account JSON；APNs `.p8`、`LKM_APNS_KEY_ID`、`LKM_APNS_TEAM_ID`、`LKM_APNS_BUNDLE_ID`、`LKM_APNS_SANDBOX`。

连接和房间 JWT 的 `sub` **都为 LKM 用户 UUID**，`usr…` 在消息/成员中保留。
房间 token 还绑定 Centrifugo connection id；踢出时断开旧连接，使旧房间 token 无法用于新连接。
重连重新签发 token，不把旧连接的 capability 带到新连接。
桌面逐房间串行落库，消息存储成功后才确认 seq；确认游标按服务器与账号隔离保存。
每批补拉等待本地确认后继续，失败从已确认位置重放；切换账号的旧帧不能推进新会话游标。
清空本地数据库会递增缓存 epoch，旧游标与旧确认失效，重新补拉。

`deploy/k8s/gen-secret.sh` 从 `LKM_FCM_SERVICE_ACCOUNT_FILE` 和 `LKM_APNS_PRIVATE_KEY_FILE`
读取文件并输出独立 `lkm-chat-push` Secret。文件在输出任何 YAML 之前校验存在性；不要提交凭据或生成结果。
割接 component 仅给 notification worker 挂载该 Secret。Compose 使用
`deploy/centrifugo/compose.push.yml` 作为 override 映射主机凭据文件。

实时订阅由现有 `worker-content-index` 消费 `chat-realtime`，推送由现有
`worker-notification` 消费 `chat-push`。不新增常驻 worker 入口。消息总线未配置时发送拒绝，避免已落消息没有 outbox。

## 预演与历史导入

1. 备份 Tinode PG、业务 PG、AUTH PG、原客户端安装包及 Tinode 卷；记录镜像/根仓和各子仓提交。
2. 在隔离 staging 还原数据，先执行两条所属仓库 Alembic 链。新业务表只新增；AUTH 保留旧表视图。
3. 确认所有 Tinode 用户都有 AUTH 映射，原 `LKM_TINODE_UID_KEY` 可用。导入器按 Tinode XTEA 编码恢复数值用户 ID，不能直接把 PG BIGINT 当 uid。
4. 源连接使用只读账号，源事务采用 `REPEATABLE READ` + `READ ONLY`；可从只读快照进行在线 bulk。目标在整个导入期关闭写入。
5. 凭据经环境变量注入：`LKM_TINODE_SOURCE_DSN`、`LKM_CHAT_DESTINATION_DSN`、原 `LKM_TINODE_UID_KEY`、`LKM_AUTH_HTTP_TOKEN`。DSN 为 SQLAlchemy 同步 PostgreSQL URL，不放命令行或报告。
6. 后续执行示例（尚未执行）：

```sh
cd LKM-service
PYTHONPATH=. uv run python scripts/migrate_tinode_chat.py \
  --auth-url http://auth:8001 --source-id staging-tinode --dry-run \
  > /secure/chat-inventory.jsonl

PYTHONPATH=. uv run python scripts/migrate_tinode_chat.py \
  --auth-url http://auth:8001 --source-id staging-tinode --frozen --batch-size 500 \
  > /secure/chat-import.jsonl
```

也可用 `--identity-map /secure/chat-account-links.json` 替代内部 HTTP，格式为
`{"usr…": "LKM UUID"}`。该文件含身份映射，不提交 Git。

同一个 `--source-id` 可重复执行。已导入的相同消息不重复插入，冲突停止；允许源删除记录单调推进。
中断后重跑会核对已提交批次，继续补缺，再按房间完整读回目标计算 checksum。
原 Tinode head 元数据也保留为不解释的 legacy_head；已删除行不保留其 payload/head。
增量追赶仍重扫旧 seq 的删除与可见性变更；`--since` 不会跳过这些历史核对。
未解释的 seq 缺口拒绝导入；有全局删除日志的缺口补显式墓碑，报告同时给出源行数和目标消息/墓碑行数。
成员角色按有效 ACL 映射：房主保留 owner，仅持删除权限的管理者映射 admin；Share/Approve 不提升为管理员。
用户级删除保存在 `hidden_for`，该用户的 REST 历史和搜索不会重新出现正文。

报告需核对全部房间、活跃与离开成员、已读、最大 seq、源消息数量、合成墓碑、逐房间 checksum，
并抽样复核回复、编辑、反应、转发、线程、置顶、附件和 MLS 元数据。checksum 只比对原文或密文字节的规范表示，不解密。
bulk 与最终快照之间删除的房间在目标保留软删除记录，不会重新公开。

如果源中仍有未映射用户或 Tinode FS 消息附件，导入器停止，不能把它们当作空数据忽略。
本仓客户端附件原本走业务文件 API/MinIO；发现真实旧 FS 附件时必须先完成专门导出再割接。
Tinode 的设备表只做盘点；旧 Tinode push 原本关闭，新版本向已有 LKM token API 重注册安装 ID/FCM/APNs token，不复制旧系统认证会话。

## 生产冻结与割接

以下均须在后续明确的维护窗口执行，本轮未执行：

1. 各渠道准备带 `--dart-define=CHAT_TRANSPORT=centrifugo` 的新客户端；桌面、Web、Android、iOS、鸿蒙均须可下载，保留旧包。
2. 完成 staging 全量彩排、回归、N-1 压测及故障演练。记录 Centrifugo、Redis realtime、backend、PG 主切换的恢复时间和补拉结果。
3. 配置真实 origins、三把密钥、推送文件 Secret、两套应用镜像及 Bot 镜像的现有发布清单。
4. 用 `chat-migration` overlay 进入冻结阶段：Tinode replicas=0，新 PG 写入关闭，旧 `/v0/*` 返回 503。
   等待**所有旧 Pod 和已经建立的 WS 连接退出**；网关门禁不会终止已经升级的 WS 连接。
5. 对冻结源做最终导入和全量对账，保存只读源快照、导入报告 SHA-256、客户端发布版本和彩排记录。
6. 运维在集群中写入独立 `lkm-chat-cutover-record` ConfigMap，键为：

| 键 | 内容 |
| --- | --- |
| `import_report_sha256` | 最终完整报告的 SHA-256，小写 64 位十六进制 |
| `client_release` | 各渠道已可获得的客户端版本/构建记录 |
| `rehearsal_reference` | staging 彩排与故障演练记录位置 |
| `source_snapshot` | 冻结源备份标识 |
| `completed_at` | 完成对账的 ISO 时间 |

7. 使用同一套三镜像发布链路发布 `chat-cutover`。release preflight 拒绝仍运行的 Tinode、缺失凭据、缺失记录或没有 426 门禁的 PG 写入开启。
8. 确认新客户端连 `/connection/websocket`；旧 `/v0/*` 返回 426。网关响应包含升级提示和站点入口 `upgrade_url=/`；各渠道下载入口需提前配置好。
9. 观察 outbox/DLQ、发送失败、未读、推送和重连数据。Tinode 保持 0，原 DB/卷保留 1–2 周。

仅有 ConfigMap 记录不等于自动证明迁移成功；它是运维对保存的报告与演练记录的确认。
当前没有生成该记录，也没有让任何计划勾选的“验证”项冒充已通过。

## 回滚与保留边界

开放新写入前可以恢复原部署和旧客户端，从原 Tinode DB/卷重启。
开放新写入后，**新消息、新成员和新账号不反向同步 Tinode**；回滚会产生明确的数据分叉，
须先冻结新写入、保存新库和 outbox、决定新数据的处置，再恢复旧服务和旧安装包。
不能把“拉起旧容器”描述成无损回滚。

消息 outbox 是至少一次投递；Centrifugo 的发布去重有时间窗口，桌面最终以 PG seq/消息 ID 去重。
推送平台接收成功与 PG 收据提交不是同一事务，崩溃窗口可能重复提醒；collapse key 缓解重复，不能宣称 exactly-once。
未经过运行、真实数据对账和故障演练前，不对外宣称聊天已进入 HA SLA。

保留窗口结束并验证回滚不再需要之后，才另行删除 Tinode 服务/DB/卷、旧桥、兼容视图和桌面旧适配器。
这些资产目前保留，是迁移回滚的一部分。

## 待执行验收

- [ ] PG 并发 seq、幂等、事务回滚、ACL、已读与分页测试。
- [ ] AUTH 旧表更名、新 metadata 基线与双物理表拒绝的迁移回归。
- [ ] 桌面 fake transport、乱序/重复唤醒、落库后确认游标、清库 epoch、重连、离线、多设备及完整 UI 回归。
- [ ] 密文、MLS、附件、复杂事件与搜索隐私回归。
- [ ] FCM、APNs、华为真机投递，在线设备抑制、免打扰、通知等级和失效 token 清理。
- [ ] staging 全量导入/重复导入/冲突拒绝/源只读/逐房间 checksum 对账。
- [ ] Centrifugo Pod、Redis、backend、PG 主切换及 N-1 压测。
- [ ] 各渠道升级和旧客户端 426 行为。
- [ ] 生产维护窗口、最终对账、发布记录、回滚记录和观察期。

实现所依据的协议资料：[Centrifugo v6 配置](https://centrifugal.dev/docs/server/configuration)、
[订阅 JWT](https://centrifugal.dev/docs/server/channel_token_auth)、
[HTTP API](https://centrifugal.dev/docs/server/server_api)、
[代理事件及其限制](https://centrifugal.dev/docs/server/proxy)、
[Dart SDK 0.21.0](https://pub.dev/packages/centrifuge/versions/0.21.0)、
[FCM HTTP v1](https://firebase.google.com/docs/cloud-messaging/send/v1-api)、
[APNs token 认证](https://developer.apple.com/documentation/usernotifications/establishing-a-token-based-connection-to-apns)。
