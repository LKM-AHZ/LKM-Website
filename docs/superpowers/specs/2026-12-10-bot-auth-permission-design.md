# 权限中心下沉 LKM-auth 设计

日期：2026-12-10
状态：待批准

## 1. 意图

把 LKM-bot 的权限系统重构到 LKM-auth 上，并借此把 LKM-service 现有的 RBAC 一并迁入，使 auth 成为三个仓唯一的身份与授权源。

具体要解决的问题：

- bot 的消息侧命令/工具权限靠 `admins_id` 配置和本地枚举判定，面板 scope、API key scope 又是第三套规则。
- service 的 43 个权限点与 `role_permissions` 表在业务库里，auth 只有角色、没有权限点，两边无法共享。
- Discord/QQ 平台账号没有独立身份，无法被稳定授权、封禁和管理。
- 现有管理员是写死在配置里的 ID 列表，没有管理面。

目标状态：

1. auth 拥有唯一的权限点目录、角色授权表和平台账号表。
2. service 的 RBAC 判定改为调用 auth，不再读本地 `role_permissions`。
3. bot 的消息侧、面板、管理页统一消费 auth 的权限点。
4. Discord/QQ 账号作为独立 principal 存在，由持有管理权限点的管理员增删改。
5. 管理面只对管理员开放。

## 2. 非目标

- 不给平台账号做登录、密码、token。平台（Discord/QQ）已完成认证，平台账号只作为被授权主体参与权限判定，不签发会话。
- 不改 bot 的平台接入层（消息收发、适配器）。
- 不迁移 service 的对象归属判断（`check_owner` / `check_owner_id`）。归属是数据关系，不是权限点。
- 不新建 auth 自己的管理前端页面。管理面放在现有 bot-panel。
- 不处理 API key（`abk_`）的远端存储。API key 是 bot 自有凭据，见 §7.4。

## 3. 现状事实（设计依据）

### 3.1 LKM-service

- 权限点：`app/modules/rbac/permissions.py:16` 共 43 个，15 个命名空间；默认授予 `DEFAULT_GRANTS:94`。
- 授权表：`role_permissions`，`app/modules/rbac/models.py:18-31`，唯一键 `(role_name, permission)`。
- 查询与判定：`repository.py:23-68`、`service.py:18-107`；依赖工厂 `deps.py:28`。
- 种子：`seed.py:30`，`ON CONFLICT DO NOTHING`。
- 调用面：`RequirePermission` 约 41 处；后台 `require_permission` 41 处，分布在 14 个 router；`check_owner*` 12 处。
- `/admin/auth/me`：`app/modules/admin/auth_router.py:26-48`，返回 `permissions` 供桌面端 `can()` 控菜单（`LKM-desktop/lib/core/api/admin_api.dart:23-47,534`）。
- 迁移链：`0001_initial`（表在 `:978`）→ `0004_chat_message_pins`；默认 `LKM_USE_ALEMBIC=false` 走 `create_all`（`app/db/init_db.py:483`）。
- 启动种子：`app/bootstrap.py:887-889` 注册，`app/db/init_db.py:450-469` 执行。
- 判定主体只有人类 `user_id`（`app/contracts/__init__.py:99-111`），无 principal 概念。

### 3.2 LKM-auth

- 内部接口：5 个 router 挂 `/api/v1/auth/internal`，Bearer 校验在 `auth/router_read.py:43-64`，token 读 `settings.auth_http_token`（`config.py:375-376`）。
- 管理员：cookie `admin_session`，JWT `aud=lkm:admin`（`auth/ports/authz.py:25-33`）；进程内判定 `_require_admin_from_cookie`（`auth/admin_router.py:380`）。
- 角色：`User.account_level` / `Profile.role` / `UserRole`（`models.py:464-575`），`KNOWN_ROLES` 与继承在 `auth/rbac_roles.py:8-29`，激活角色由 `service_authz.py:145-151` 计算。
- 数据模型里没有任何 permission 表或权限点。
- alembic：`0001_auth_baseline → 0002_auth_session_metadata → 0003_auth_oauth_client_picture`，基线用 `create_all` + 加性 ALTER。
- bot SSO：`POST /auth/internal/bot-ticket`（`router_bot_sso.py:34`），票据含 `sub`（user_id），不含角色（`bot_sso.py:80-90`）；bot 验签见 `LKM-bot/bot/lkm/sso.py:189-213`。
- 部署：compose `auth`（`docker-compose.yml:820-905`），端口 8001，`LKM_AUTH_HTTP_URL/TOKEN` 已被 backend 与 bot 使用。

### 3.3 LKM-bot

- 面板：`require_scope` / `ScopeDependency` / `require_dashboard_user` 在 `bot/dashboard/api/auth.py:44,106,169`；scope 清单 `services/auth_service.py:61-86`；SSO 后本地 JWT 只存 username（`auth_service.py:488-498`）。
- API key：`api_keys` 表 `bot/core/db/po.py:568-599`，scope 校验 `dashboard/api/auth.py:134-166`，与面板 scope 同一套。
- 消息侧：`admins_id` 默认 `["lkmbot"]`（`core/config/default.py:240`），`WakingCheckStage` 匹配后置 `event.role="admin"`（`core/pipeline/waking_check/stage.py:105-116`）；命令权限枚举 `core/star/filter/permission.py:18`；工具权限 `core/provider/func_tool_manager.py:430-443`；`get_agent_permissions` 16 个调用点，定义 `core/agent/runtime.py:79`。
- 身份：`sender_id` 来自适配器；`umo=platform_id:message_type:session_id`（`core/platform/message_session.py:18-27`）；事件带 `platform_meta.name/id`。
- 无 Redis；有 SQLite 与进程内 Preference 缓存。
- 外调：`bot/lkm/backend_client.py` 已有 Bearer、超时与熔断模式，可复用。

### 3.4 部署契约

- service 与 auth 的迁移由启动时执行，默认 `create_all` + 加性同步，`LKM_USE_ALEMBIC=true` 才走 `upgrade head`。
- 跨仓测试通过 `PYTHONPATH` 拿到 auth；部署契约测试在 `LKM-service/tests/deploy`（env、compose、apisix、bot SSO 单源等）。
- 三仓分别提交，根仓最后更新 submodule 指针。

## 4. 目标架构

### 4.1 Principal 模型

auth 内统一两类主体：

| 类型 | 来源 | 角色来源 |
| --- | --- | --- |
| `user` | 现有 `users` 表 | `account_level` + `Profile.role` + `UserRole`，经 `authorize_user` 算激活角色 |
| `platform_account` | 新增 `platform_accounts` 表 | 表内单一 `role_name` |

平台账号不签发 token，不参与登录；它只回答"这个平台 ID 对应什么角色、有哪些权限点"。

平台角色固定两个（由 auth 种子写入 `role_permissions`）：

- `platform:member`：bot 普通成员权限点。
- `platform:admin`：bot 管理员权限点。

不复用 `normal:member` / `admin:super_admin`，避免人类角色授权意外扩散到平台账号。

### 4.2 数据模型（auth 新表）

```
platform_accounts
  id               uuid pk
  platform         varchar(16)  not null      -- discord | qq | webchat
  platform_user_id varchar(128) not null
  display_name     varchar(128) null
  role_name        varchar(40)  not null default 'platform:member'
  status           varchar(16)  not null default 'active'   -- active | disabled
  bound_user_id    uuid null references users(id) on delete set null
  created_by       uuid null
  created_at, updated_at
  unique (platform, platform_user_id)
  index (bound_user_id)

role_permissions
  id           uuid pk
  role_name    varchar(40) not null
  permission   varchar(80) not null
  enabled      boolean not null default true
  created_at   timestamp
  unique (role_name, permission)
```

`role_permissions` 从 service 原样迁入，共用给人类复合角色、平台角色和 bot 权限点。

权限点目录不建表，保持代码内静态枚举（与现状一致），管理面通过只读接口暴露。

### 4.3 权限点目录

auth 新增 `auth/permissions.py`，包含：

1. service 现有 43 个权限点，**名字一个不改**，例如 `admin.dashboard`、`content.article.create`。
2. bot 面板权限点：现有 scope 按 `bot.dashboard.` 前缀映射，`:` 换成 `.`。
   - `chat:admin` → `bot.dashboard.chat.admin`
   - `config:edit_admin` → `bot.dashboard.config.edit_admin`
3. bot 消息侧权限点：
   - `bot.command.member` / `bot.command.admin`
   - `bot.tool.member` / `bot.tool.admin`
4. 平台账号管理：
   - `platform.account.read` / `platform.account.manage`
5. 授权管理：
   - `auth.permission.read` / `auth.permission.grant`

service 保留自己的 `Permission` 枚举（名字与 auth 一致），跨仓不 import；增加一个契约测试断言 service 枚举值是 auth 目录的子集，防漂移。

### 4.4 默认授予

- 原 `DEFAULT_GRANTS` 全部迁入 auth 种子，语义不变。
- 所有 `admin:*` 复合角色追加 `platform.account.read`、`platform.account.manage`、全部 `bot.dashboard.*`。
- `admin:super_admin` 追加全部权限点，含 `auth.permission.grant`。
- `platform:member` → `bot.command.member`、`bot.tool.member`。
- `platform:admin` → `bot.command.member/admin`、`bot.tool.member/admin`。
- 非管理员人类角色（`local:member`、`normal:*`）默认不获得任何 `bot.dashboard.*`，落实"管理面只限管理员"。

以上为默认值；管理员后续可通过授权接口调整。

### 4.5 判定逻辑

```
resolve(principal, selected_roles=None):
  user:
    roles = authorize_user(user, selected_roles).active_roles
      # selected_roles 必须是 authorized 角色的子集，由 auth 校验
      # 不传 = 全部已授权角色
    perms = union(enabled role_permissions of role_closure(roles))
  platform_account:
    if not found: return unregistered member snapshot
    if status != active: return empty perms
    perms = union(enabled role_permissions of role_closure(role_name))
  return {roles, permissions, status, registered}
```

**会话角色语义必须保留。** 现有链路里 auth 的 `/auth/internal/authz` 已经接收 token 的 `selected_roles`，service 用它构造 `CurrentUser.active_roles`，`role_closure` 再展开。权限判定迁走后：

- service 继续走这条既有 seam，不新增每请求调用；auth 在 verdict 中增加 `permissions` 字段，按 `selected_roles` 计算。用户切到低权限角色后，判定不得放宽为全部角色。
- bot 面板没有角色切换能力，`uid` 直接按全部激活角色计算。
- 平台账号没有会话角色概念，只用表内 `role_name`。

注意：`auth/rbac_roles.py:106-116` 的 `role_closure` **会过滤掉不在 `KNOWN_ROLES` 里的角色**，并不会返回自身。因此平台角色不能走 `role_closure`：

- 平台角色单独定义 `PLATFORM_ROLES = {"platform:member", "platform:admin"}`，求值时直接取 `role_name`（无继承），再查 `role_permissions`。
- 平台角色不加入 `KNOWN_ROLES`，避免人类角色分配/激活接口接受它们。
- 人类用户仍走 `role_closure`，并按现有 `role.startswith(account_level + ":")` 规则过滤，保持会话角色语义不变。

### 4.6 接口

内部接口（Bearer `LKM_AUTH_HTTP_TOKEN`，`/api/v1/auth/internal`）：

- 扩展现有 `POST /authz`（`auth/router_authz.py`）：verdict 增加 `permissions` 字段，仍接收 `selected_roles`。service 用它替代本地 `role_permissions` 查询，不新增每请求 HTTP 调用。
- `POST /authz/resolve`（bot 用）
  - 入参：`{principal: {type:"user", id} | {type:"platform_account", platform, platform_user_id}}`
  - 出参：`{registered, status, roles, permissions}`
  - 未注册平台账号返回 `registered=false` + 默认 `platform:member` 权限，避免调用方各自兜底。
- `POST /authz/check-role`
  - 入参：`{role, permission}`；出参：`{allowed}`。用于 service 零星的按角色判定（`role_has_permission`）。
- `GET /platform-accounts?platform=&role=&q=&status=&page=`
- `POST /platform-accounts`
- `PATCH /platform-accounts/{id}`（改角色、状态、绑定、显示名）
- `DELETE /platform-accounts/{id}`
- `GET /permissions`（目录，按命名空间分组）
- `GET /role-permissions?role=`
- `PUT /role-permissions`（`{role, permission, enabled}`，幂等）
- `POST /role-permissions/import`（批量幂等导入，供迁移脚本用）

写接口额外要求调用方传 `actor_id`，auth 复核该 user 持有 `platform.account.manage` 或 `auth.permission.grant`。内部 token 是共享信任，但管理写入再加一层主体校验，避免 bot 进程被利用后任意改权。

管理界面链路：

```
bot-panel → bot backend（校验当前 SSO user 的权限点）
          → auth internal 管理接口（带 actor_id）
```

bot backend 的管理路由统一用新依赖 `require_permission("platform.account.manage")`，不允许前端绕过。

### 4.7 缓存与失败策略

- service：不新增缓存。权限随既有 authz verdict 每请求下发；`role_has_permission` 的角色判定可按角色名缓存 60s。
- bot：进程内有界字典 TTL 60s，键为 `(platform, platform_user_id)`；消息热路径不打 auth。多 worker 各一份，改权最迟 60s 生效。
- auth 不可用：
  - service 管理操作与判定返回 503（拒绝），不降级放行。
  - bot 有缓存快照则继续用；冷缓存时未注册主体按 `platform:member` 处理，管理员命令/工具拒绝。
- 不做显式失效通知。`ponytail:` 进程内 60s TTL 缓存；需要秒级一致时再加版本号轮询。

## 5. 各仓改造

### 5.1 LKM-auth

1. 新增迁移 `0004_auth_permissions`：创建 `platform_accounts`、`role_permissions`，写法沿用现有加性约定。
2. 新增 `auth/permissions.py`：目录与默认授予。
3. 新增授权服务与仓储：resolve、check-batch、角色授权读写、目录读取。
4. 新增内部 router：`authz`、`platform_accounts`、`permission_admin`，挂内部 Bearer；写接口校验 actor。
5. 启动种子：幂等写入默认授予（`ON CONFLICT DO NOTHING`）。
6. 审计：平台账号与授权的写操作记录 actor、动作、前后值，复用现有审计通道或结构化日志。
7. 测试：判定矩阵（人类角色、平台 admin/member、disabled、未注册）、内部 token、actor 校验、幂等种子、迁移。
8. 不新增对外端口；compose/k8s 只加环境变量则同步部署契约。

### 5.2 LKM-service

1. 扩展既有 authz seam：auth 的 `/auth/internal/authz` verdict 增加 `permissions`；service 在 `app/ports_http/claims.py` 的 `build_current_user` 把权限写进 `CurrentUser`（新增字段），不改 token 与验签逻辑。
2. `app/modules/rbac/service.py` 的 `user_has_permission` / `user_permissions` 改读 `cur.permissions`，保持函数签名与返回结构，41+41 个调用点不动。
3. `role_has_permission` 改调 auth 的 `check-role` 或读缓存的 `role-permissions`，按角色名缓存 60s。
4. `RequirePermission`、`/admin/auth/me` 响应字段不变，桌面端无感；`/admin/auth/me` 直接返回 `cur.permissions`。
5. 删除 `repository.py` 的 `role_permissions` 读写、`seed.py` 的 RBAC 种子；`check_owner` 保留本地。
6. 迁移脚本 `scripts/migrate_rbac_to_auth.py`：读 service 库 `role_permissions`，调 auth 的 `import` 接口，幂等可重跑；需要 `LKM_DB_*` 与 auth URL/token。
7. 清理阶段新增迁移删除 `role_permissions` 表（与切换不在同一发布，见 §6）。
8. 测试：claims 构建带权限、rbac 服务读 `cur.permissions`、`check-role` 客户端、契约测试断言枚举子集、迁移脚本幂等测试。

### 5.3 LKM-bot

1. 新增 `bot/lkm/authz.py`：
   - `resolve_platform(platform, platform_user_id)`、`resolve_user(user_id)`、`check(user_id, permission)`；
   - 复用 `backend_client` 的 Bearer/超时/熔断风格，TTL 60s 有界缓存。
2. 消息侧：
   - `WakingCheckStage` 从事件取 `platform_meta.name`，映射 `aiocqhttp→qq`、`discord→discord`、webchat→`webchat`；调 `resolve_platform`，按快照设置 `event.role`。
   - 删除 `admins_id` 判定与默认值；`event.role` 只来自 auth 快照（未注册即 member，disabled 即无权限）。
   - 命令过滤：`MEMBER→bot.command.member`，`ADMIN→bot.command.admin`；`GROUP_ADMIN`/`SHARED_GROUP_ADMIN` 的群结构判定保留，额外要求 member 权限点。
   - `get_agent_permissions` 内部改为读快照；16 个调用点不动。工具配置仍是"工具→admin/member"策略，判定目标换成 `bot.tool.admin/member`。
3. 无真实消息的路径（`admins_id` 另有 3 个消费点，必须一起改）：
   - **cron**：`CronJob.payload` 已有 `session(umo)`、`sender_id`、`origin`、`allow_admin_role`。工具创建的任务按 `(umo 平台, sender_id)` 查平台账号；dashboard 创建的任务新增 `creator_user_id` 并按其权限执行。`allow_admin_role=false` 仍是上限，否则以账号当前角色为准（撤销即时生效）。
   - **shell 管理员复核**（`computer_tools/shell.py:146-157`）：不再读 `admins_id`，改为按 creator 的 `(umo 平台, sender_id)` 查 `bot.tool.admin`。
   - **open_api 保留用户名**（`open_api_service.py:157-168`）：改为查询 `platform=webchat` 且角色为 `platform:admin` 的账号名并缓存，禁止冒用。
   - **API key 合成事件**：`_api_key_allow_admin_role` 是 bot 本地凭据的显式委派，保留；`_role_resolved` 合成事件跳过平台解析的语义保留，不用 auth 覆盖。
4. 面板：
   - SSO 兑换时把票据 `sub` 写入本地 JWT 的 `uid`；`auth_mode=backend/both` 的密码委托登录若返回 `user_id` 也写 `uid`（`bot/lkm/sso.py`、`bot/lkm/account_auth.py`、`dashboard/services/auth_service.py`）。
   - `require_scope` 内部改为映射到 `bot.dashboard.*` 权限点，有 `uid` 则调 auth 判定并缓存；返回 403 语义不变。
   - 权限点只在 `auth_mode=local`（无 uid）时走本机全放行，且仅限开发文档标注；`both` 的本地密码分支没有 uid，不获得任何权限点（403），不作为生产回退。
5. API key：scope 存储与本地校验不变；scope 字符串按同一映射规则对应权限点，但**不再调 auth**。API key 的 scope 列表本身就是授权数据；带 `chat:admin` 的 key 仍可合成管理员事件。
6. 新增 bot backend 管理路由与 bot-panel 页面：
   - 列表/搜索/新建/改角色/禁用/删除/绑定社区 UID；
   - 受 `platform.account.read/manage` 保护；调用 auth 内部接口并传当前用户 uid 作为 actor。
7. 删除 `admins_id` 配置项、默认值、配置 schema/UI 元数据与热重载逻辑；`data/cmd_config.json` 的键由迁移脚本处理后移除。
8. 测试：快照缓存、命令与工具映射、cron/shell/open_api 三条非消息路径、面板权限映射、API key 不受影响、管理接口鉴权、SSO/backend uid 透传、`both` 本地分支无权限、`admins_id` 移除后的回归。

### 5.4 存量数据迁移

- service 授权：迁移脚本把 `role_permissions` 全量导入 auth；先导入再切换读取。自定义授予不会丢。
- bot 管理员：`data/cmd_config.json` 的 `admins_id` 由运维脚本按指定平台写入 `platform_accounts`，例如 `--platform qq`；默认平台取 `qq`（现网为 aiocqhttp）。脚本幂等，执行后移除配置键。
- bot cron：现存 `origin=api` 的任务没有 creator，迁移时标记 `legacy_admin=true`，保持管理员语义并在面板标注；任务被编辑时要求补 creator，标记随之清除。工具创建的任务有 `sender_id`，可按 umo 平台正常解析。
- 平台归属无法从裸 ID 推断，因此迁移脚本必须显式传平台；Discord 管理员通过面板补录。这是已知的一次性人工步骤。

## 6. 上线顺序

每步可独立部署与回滚；auth 必须先于 service/bot 切换上线。

1. **auth 加性发布**：新表、目录、接口、种子。无消费方，可先验证内部接口。
2. **数据导入**：跑 service 授权导入与 bot 管理员迁移；可重复执行。
3. **service 切换**：权限判定改走 auth；保留 `role_permissions` 表只读不动。回滚只需回退 service 版本。
4. **bot 切换**：消息侧与面板改走 auth，上线管理页；`admins_id` 代码移除，但配置键暂留一个版本以便回滚。
5. **清理发布**：service 迁移删表、删种子与仓储；bot 删配置键；文档与契约测试收尾。

回滚策略：1–2 步纯加性；3–4 步回退应用版本即可；第 5 步不可回退，需确认 3–4 步稳定后执行。

## 7. 关键取舍（本设计的默认决定）

1. **平台账号单角色**：只支持 `platform:admin` / `platform:member`，不做多角色或逐账号直授权限。出现"审核员"这类细分需求时再加 join 表。
2. **API key 不迁 auth**：API key 是 bot 自有凭据，本地 scope 即授权；scope 名映射权限点，但判定不跨服务。
3. **本地开发模式全放行**：`auth_mode=local` 且无 uid 的 dashboard 用户按本地管理员处理，仅用于开发。`auth_mode=both` 的本地密码分支没有 auth 身份，不获得权限点（403），不作为生产回退；生产用 SSO 或 `backend`。
4. **webchat 作为平台接入**：`platform=webchat`，用户名作 `platform_user_id`，与其他平台同一套管理；不做特殊路径。
5. **未注册即普通成员**：平台账号未登记时按 `platform:member` 判定，不自动建号；disabled 一律无权限。
6. **缓存 60s、进程内、无失效广播**：以简单换性能，接受改权延迟。service 不额外缓存，权限随既有 authz verdict 下发。
7. **管理面只放 bot-panel**：auth 不新增管理前端；内部接口供 bot 代理。
8. **"只限管理员访问"的解释**：面板与管理接口只对默认授予了管理权限点的 `admin:*` 角色开放；消息侧普通成员仍按被授予的 member 权限点使用。
9. **会话角色不放宽**：service 继续把 token 的 `selected_roles` 传给 auth，auth 校验子集后计算权限；bot 面板无角色切换，按全部激活角色计算。
10. **cron 权限取当前账号状态**：工具任务按 `(umo 平台, sender_id)` 实时解析，撤销或降级立即生效；`allow_admin_role=false` 仍是创建时的上限。
11. **API key 合成管理员保留**：带 `chat:admin` 的 API key 仍可在本地合成管理员事件，属于 bot 凭据的显式委派，不上 auth。
12. **内部写接口双重校验**：内部 Bearer 之上，auth 再校验 `actor_id` 持有对应管理权限点。

## 8. 验证与门禁

- auth：新增测试随 auth 代码；迁移纳入 `check_migrations.py` 双链检查。
- service：`uv run pytest`、`ty check`、`lint-imports`、`ruff check`、`check_raw_sql.py`、`check_migrations.py`；rbac 测试改写后全量跑。
- bot：`python -m pytest -n 8`（带 `PATH=.venv/bin`）；权限相关测试全量。
- 部署契约：`LKM-service/tests/deploy`，env 契约若新增变量需同步 `.env.example`、compose、k8s。
- 根仓：`scripts/check_doc_links.py`、`scripts/check_submodule_pointers.py`。
- 手工验收：管理员在面板增删平台账号；QQ/Discord 各发一条管理员命令验证即时生效与 60s 延迟；禁用账号后命令被拒；service 后台菜单按权限点显示。

## 9. 风险

- **auth 成为单点**：所有管理操作和消息鉴权依赖它。用 TTL 缓存与明确的失败策略缓解；跨仓部署顺序保证 auth 先行。service 的每次请求依赖既有 authz seam，auth 故障会同时影响认证与授权，沿用现有故障语义。
- **目录漂移**：service 保留枚举副本，靠契约测试兜底。
- **存量平台归属**：`admins_id` 迁移必须人工指定平台，无法自动推断。
- **存量 cron**：`origin=api` 且无 creator 的任务靠 `legacy_admin` 保持行为，需要管理员在面板复核并补 creator；迁移脚本要打印清单。
- **`both` 模式行为变化**：本地密码分支失去权限点，依赖该回退的部署必须切到 `backend` 或 SSO。
- **内部 token 权限过大**：写接口增加 actor 复核；内部端口不对宿主暴露。
- **service 测试基建**：现有测试直接建 auth 库并跑 auth app，改走 verdict 后需要 fake/in-process 适配，工作量集中在 conftest。
