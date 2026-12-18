# 后端兼容功能配置

本次补齐的功能均由实际数据或外部服务驱动。升级业务库到 Alembic head，包含
`0005_post_watch_preferences`、`0006_complete_backend_features` 与
`0007_remaining_backend_features`；AUTH 库同步升级至 `head`。

## 消息发送和通知

SMTP 邮件、HTTP/阿里云/腾讯云短信的变量与协议见
[消息发送配置](../LKM-auth/docs-messaging.md)。生产使用真实发送配置；测试 console
不会用于生产。`worker-send` 通过内部 HTTP 调用 AUTH，凭据保留在 AUTH。

帖子偏好 `GET/PUT /api/v1/sphere/posts/watch` 按账号及 bookmark/reaction/reply 来源保存。
未配置的来源默认开启；多来源匹配时任一开启即通知一次，操作者自己不接收。
支持后续反应、回复、串帖、转发及编辑事件，私密、草稿和未到发布时间的帖子不产生通知。
站内信与 outbox 同事务落库，由 notify worker 做实时投递；全局通知类型偏好仍控制实时推送。
订阅读状态读取最新已发布且未删除的帖子，并与保存的阅读时间比较。

## Bangumi

登录账号后，调用 `POST /api/v1/pulsar/bangumi/connection`，请求体为
`{"access_token":"用户的 Bangumi Personal Access Token"}`。服务端通过 `/v0/me`
校验令牌和身份，令牌使用现有 `LKM_TOTP_ENCRYPTION_KEY` 做域分离加密保存，不在响应中返回。
切换 Bangumi 身份会把此前导入的清单改为归档，不会推送到新账号。
`DELETE` 同一路径解除绑定，清除加密令牌并保留本地清单。

`POST /api/v1/pulsar/bangumi/sync` 分页读取真实收藏，导入独立、私有的 Bangumi 清单；
本地评分、状态、短评和进度修改可以推送回远端。动画/剧集进度通过章节收藏 API 更新。
远端删除且本地未修改的条目会从同步清单移除；同步不会删除普通本地清单。
三方合并基线用于识别两端变化，冲突策略可在连接的 PATCH 接口选 `remote`、`local`、`latest`。
响应包含实际 pulled/pushed/removed/conflicts/skipped/failed 计数。
未绑定时拒绝同步，关闭同步时不请求远端；失败不更新成功同步时间，可重试。
使用 token 需具备远端收藏读写权限；API 参考见
[Bangumi 官方接口定义](https://github.com/bangumi/api/blob/master/open-api/v0.yaml)。

## MLS fanout

`POST /api/v1/stargate/e2ee/mls/messages/fanout` 使用现有客户端请求：
`room_id` 为 MLS group id，`payload` 含 `client_message_id` 和 `encryption_meta`
（ciphertext、header、epoch）。必须携带 `X-Device-Id`。
发送者必须是聊天成员且其活跃设备已加入群组；仅向仍为成员的未撤销设备建箱，排除发送设备。
不保存客户端明文 envelope，服务端不持有 MLS 密钥；按发送账号、客户端消息 ID 和目标设备去重。
待收信封和 ack 接口都按当前登录账号隔离。

## 自动补全、NFC、启动页及统计

- `@` 返回发布者及通过 AUTH 搜索的活跃账号；`:` 返回贴纸/表情短码和图片引用。
- NFC 扫描的 `is_friend` 根据扫描者与拥有者的真实好友关系计算，遵循拉黑与过期规则。
- 管理员通过 `GET /api/v1/stargate/admin/landing` 查看素材，
  `PUT/DELETE /api/v1/stargate/admin/landing/{uuid}` 保存或移除素材。
  PUT 字段包括 url、orientation、enabled、position、starts_at、ends_at、
  background_color_value 和 is_limited_time。图片 URL 仅接受 HTTP(S)，时间必须含时区。
  公开 `/api/v1/stargate/landing` 按排序下发已启用且处于生效时间内的素材。
- 活动 `top_creators` 从播放记录 subtitle（艺术家/创作者名）聚合次数和播放时长，
  按账号和所选 domain 隔离，忽略空名称并返回前五名。

## 第二轮实现与升级

业务迁移增加 `0007_remaining_backend_features`，AUTH 迁移增加
`0002_oauth_app_metadata`；分别将两个库升级至各自的 `head`。
本轮移除了积分购买邀请：后端购买入口、SDK 方法与购买响应模型均已删除。
管理员发放邀请码与账号消费邀请码仍可使用。

### 帖子与发现页

帖子响应批量读取真实标签归属、保护/活动设置、分类名称和公开使用次数、精选记录、
直接及整条回复树数量、串帖数量与成员。回复热度按实际反应计分，点踩减分；
精选回复使用该热度取前三。回复树使用防循环递归查询，线程超过 50 条时返回
`has_more=true`，层级按真实父子关系计算。收藏与反应列表支持排序，回复遵循 `orderDesc`。

发现画像的三个推荐列表由公开内容活跃度与兴趣信号生成；标签和分类兴趣影响推荐得分，
账号/发布者/板块反馈影响对应候选。社区推荐对应本站公开且启用的板块。
已关注目标、自己、屏蔽/静音账号及明确标记不感兴趣的目标会被排除。
候选不足时返回实际数量，不用虚构条目填满列表。

### 账号、在线状态与日历

NFC 账号资料读取真实经验、等级、等级徽章、信用余额、公开联系人与身份时间戳。

`POST /api/v1/stargate/accounts/me/presence` 接受本账号的设备心跳：
`device_id`、`device_name`、`device_label`、`platform`、`is_idle`、`app_identifier`。
租约 90 秒过期；桌面端每 30 秒续期，后台或 5 分钟无输入报告空闲。
状态接口聚合在线设备与空闲状态，隐身时不披露在线设备和运行应用。
过期设备租约由 jobs worker 每小时清理。

状态写入/清除时保存带起止时间的历史；月历按天汇入本账号的签到与状态历史，
不会把这些历史向其他账号公开。状态和日程的图标、背景返回实际文件引用。
合并视图同时提供 `entries` 日粒度数据、日程及今日签到/状态。

### 文件媒体信息

普通上传和直传确认均提取媒体信息并持久化。位图保存经过 EXIF 方向修正的宽高、
比例与 [BlurHash](https://github.com/woltapp/blurhash/blob/master/Algorithm.md)，
缩略图标记来自实际就绪的 WebP 规格；GIF 保留动画，仅提取尺寸和首帧 BlurHash。
音视频通过 ffprobe 提取尺寸、时长和编码信息，运行镜像已包含 ffmpeg。
不支持或损坏的媒体保留未知字段，不阻止文件登记。

历史文件可在 `LKM-service` 下运行
`uv run python -m scripts.backfill_media_metadata` 分批补齐，可重复执行。

### OAuth 应用资料

AUTH 通过 `LKM_SERVICE_HTTP_URL` 调用业务内部资料接口，使用现有
`LKM_AUTH_HTTP_TOKEN` 验证服务身份；两个进程不互相导入代码。
Compose 和 Kubernetes 已配置容器内地址，本地开发脚本使用后端监听地址。

应用所有者调用 `PUT /api/v1/develop/apps/{slug}/metadata` 保存
`project_id`、`publisher_id`、`picture_id`、`background_id`、`links`。
关联项目要求所有者持项目管理权限，发布者要求所有者权限；图片必须已审核、公开且为图片。
读取应用时查询真实项目和发布者，关联缺失会明确返回空关联，桌面授权页支持该情况。
普通所有者修改资料会清除原认证标记；管理员通过
`PUT /api/v1/develop/apps/{slug}/review` 设置 `status` 与 `verification`。

## 第三轮补齐与升级

业务库升级至 `0008_post_embeddings`，AUTH 库升级至 `0003_oauth_grant_type`
（均运行各自的 Alembic `upgrade head`）。业务迁移修正已有 feed 的可见时间，
并重置具有发布生命周期的源水位；后台会分批重放，物化条目按唯一键去重。

### 联系方式验证与账号资料

- `POST /api/v1/stargate/contacts/{id}/verify` 仅发送验证码；
  `POST .../{id}/verify/confirm` 接受 `{"code":"123456"}`，核验后才标为已验证。
  AUTH 负责创建、限流及一次性消费验证码，证明绑定账号、联系方式和联系人记录。
  发送任务与 AUTH 验证记录同事务进入发件箱；无消息总线时直接调用真实发送通道。
  桌面端支持验证码输入与确认。没有有效证明的邮箱、手机号不能设为主联系方式。
  迁移会清除旧业务联系人未经证明的验证标记和主联系方式标记，需重新核验；
  AUTH 已绑定邮箱、手机号在同步时恢复其权威验证状态。
- AUTH 绑定的邮箱、手机号会建立稳定的业务联系人记录，公开/私密及主联系方式设置
  实际保存；绑定关系仍由 AUTH 安全设置维护，联系人删除接口不能绕过解绑流程。
- 帖子、发布者、好友、聊天搜索、NFC、日历及账号详情共用批量资料读取：
  实际经验、等级、信用、徽章、公开联系人、AUTH 资料及账号创建/更新时间。
  已过期的信用记录不再计入余额。
- 好友概览合并设备心跳、WebSocket、自定义状态及公开活动；隐身时隐藏在线、
  空闲、设备、应用和活动信息，不再通过概览绕过状态设置。

### 成就与精选奖励

入门完成/跳过、项目获批、专栏文章发布及帖子精选都有真实成就事件。
成就读取同时核对历史数据；已解锁成就不会因为后续删除内容而撤销。
历史用户的成就记录可幂等回填：

```bash
uv run python -m scripts.backfill_contribution_achievements
```

管理员通过 `PUT /api/v1/sphere/posts/{id}/featured`，请求体
`{"featured":true}` / `{"featured":false}` 设置或取消精选；要求后台内容审核权限，
且只能精选已公开发布的帖子。

`LKM_FEATURED_POST_REWARD` 控制 `/sphere` 每帖首次精选的积分奖励，默认 20，0 表示关闭奖励。
奖励与精选同事务写入，按帖子去重；取消后重新精选不会重复发放。
`awarded_score` 从实际奖励流水读取。回填成就不会重发历史积分。

### 帖子检索

`searchEngine=fulltext` 使用 PostgreSQL 全文匹配和相关度排序，并支持中文子串匹配；
默认使用同一全文检索。`searchEngine=semantic` 调用 OpenAI 兼容的 embeddings API，
以向量余弦相似度排序，长文分段提取后汇总，按服务地址、模型、全文内容哈希缓存真实向量。
过滤条件与可见性先在数据库执行；私密他人帖子、草稿、未来发布和已删内容不参与。

语义检索配置：

- `LKM_SEMANTIC_EMBEDDING_URL`：完整 embeddings 端点地址。
- `LKM_SEMANTIC_EMBEDDING_MODEL`：部署的向量模型名称。
- `LKM_SEMANTIC_EMBEDDING_API_KEY`：可选鉴权密钥。
- `LKM_SEMANTIC_SIMILARITY_THRESHOLD`：最低相似度，默认 0.25。

未配置或远端失败会明确返回不可用，不会伪装成语义搜索成功。
更换模型或修改帖子后重新生成对应向量。搜索内容会发送到配置的向量服务。

### 热门信息流与日历

热门流在 `LKM_FEED_HOT_WINDOW_DAYS` 指定的时间窗内（默认 30 天）汇集真实内容，
按热度、时效和审核降权排序。分页使用绑定查看者的数据库快照，15 分钟过期；
每页重新核对删除、可见性、屏蔽和审核隐藏，过期后需刷新首页。
快照由现有 feed 后台任务清理。关注流和分发水位使用实际发布时间，草稿晚发布
不会因创建时间早于水位而漏掉。

节假日结合公历纪念日、农历节日、节气计算和年度放假调休数据；清明随年份计算。
历法及年度数据来自 [lunar-python](https://github.com/6tail/lunar-python)，年度安排随依赖更新。
没有公布安排的年份不推测调休；容器部署需先把覆盖文件挂载到容器内，可用 `LKM_NOTABLE_CALENDAR_PATH` 指向 JSON 文件覆盖：

```json
[{"date":"2027-01-02","name":"元旦","is_workday":false}]
```

### OAuth 展示及授权类型

授权首帧读取实际应用图片、背景和本次请求的 scope；已授权应用也返回真实背景。
授权记录保存最近一次授权来源：0 为 OAuth 授权码，1 为 AppConnect；列表 `type`
参数实际过滤记录和总数。文件模块状态已改为 `implemented`。
