# 后端兼容功能配置

本次补齐的功能均由实际数据或外部服务驱动。升级业务库到 Alembic head，包含
`0005_post_watch_preferences` 和 `0006_complete_backend_features`。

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
