# 权限中心下沉 LKM-auth 实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 把 bot 与 service 的权限判定统一收口到 LKM-auth，并让 Discord/QQ 平台账号成为 auth 中可被管理员管理的独立 principal。

**Architecture:** auth 新增权限点目录、`role_permissions` 与 `platform_accounts`；现有 `/auth/internal/authz` 裁决增加 `permissions` 字段供 service 直接消费；bot 通过新的内部接口解析平台账号并缓存 60s；管理写入经 bot-panel → bot backend → auth internal，auth 复核 actor 权限。

**Tech Stack:** Python 3.12 / FastAPI / SQLAlchemy async / Alembic / Pydantic；bot 侧 httpx；bot-panel 为 Vue 3 + Vuetify。

**Spec:** `docs/superpowers/specs/2026-12-10-bot-auth-permission-design.md`

## Global Constraints

- **不自动提交 git。** 每个任务以测试或门禁通过结束，停下报告改动；提交由用户执行。
- 三仓分别修改，跨仓只走 HTTP，不跨仓 import 业务代码。
- auth 没有独立 tests 目录；auth 行为测试放在 `LKM-service/tests`，用现有 `auth_db` / `auth_app_client` fixture。
- service：4 空格缩进、88 列；只跑 `ruff check`，不跑 `ruff format`（会重排全仓）。
- bot：4 空格、`ruff format` + `ruff check`；注释、日志、docstring 用英文；公共函数用 Google 风格 docstring。
- bot-panel：沿用现有 Vue/Vuetify 页面与 API 模块写法，不引入新依赖。
- 测试命令统一带 `PATH=.venv/bin`，避免裸 `uv run` 改写 `uv.lock`。
- 权限点字符串必须与 spec §4.3 完全一致，不得改名或加前缀。
- 不保留旧 `admins_id`、service `role_permissions` 查询等兼容路径；切换任务里直接删除。
- 平台角色不加入 `KNOWN_ROLES`；`role_closure` 会过滤未知角色，平台角色单独求值。
- 数据库测试需要本地 PostgreSQL；启动 docker 前先征询用户，测完即停。

## Review Focus

- 用户切换会话角色后，判定必须仍只按所选子集生效，不能放宽为全部角色。
- auth 不可用时，service 的管理判定必须 fail-closed，不得放行。
- 未注册平台账号按 `platform:member`，`disabled` 账号必须无任何权限；两者都不能被误判为管理员。
- `auth_mode=both` 的本地密码登录没有 uid，必须不获得任何权限点。
- cron、shell、open_api、API key 合成事件不能绕过平台账号判定继续凭 `admins_id` 提权。

---

### Task 1: auth 权限目录与默认授予

**Files:**
- Create: `LKM-auth/auth/permissions.py`
- Test: `LKM-service/tests/test_permission_catalog.py`

**Interfaces:**
- Produces: `Permission`（StrEnum）、`DEFAULT_GRANTS: dict[str, tuple[str, ...]]`、`PLATFORM_ROLES: frozenset[str]`、`ALL_PERMISSIONS: frozenset[str]`。
- Produces: `Permission.bot_dashboard_*`、`bot_command_member/admin`、`bot_tool_member/admin`、`platform_account_read/manage`、`auth_permission_read/grant`。

- [ ] **Step 1: 写失败测试**

断言：
- `{p.value for p in service.Permission} <= {p.value for p in auth_permissions.Permission}`
- `DEFAULT_GRANTS["platform:member"] == {"bot.command.member", "bot.tool.member"}`
- `"platform:admin"` 含四个 bot 消息权限点，且不含 `bot.dashboard.*`
- 每个 `role.startswith("admin:")` 的默认授予包含 `platform.account.read`、`platform.account.manage` 与全部 `bot.dashboard.*`
- `"admin:super_admin"` 的默认授予等于 `ALL_PERMISSIONS`
- `PLATFORM_ROLES == {"platform:member", "platform:admin"}`

- [ ] **Step 2: 跑测试确认失败**

Run: `cd LKM-service && PATH=.venv/bin .venv/bin/pytest tests/test_permission_catalog.py -q`
Expected: FAIL，`ModuleNotFoundError: auth.permissions`。

- [ ] **Step 3: 实现目录**

从 `LKM-service/app/modules/rbac/permissions.py` 原样复制 43 个枚举值与 `DEFAULT_GRANTS` 的服务侧授予；新增：

```
bot.dashboard.bot/provider/persona/im/config/chat/data/file/plugin/mcp/skill/system/tool/kb
bot.dashboard.chat.admin
bot.dashboard.config.edit_admin
bot.command.member / bot.command.admin
bot.tool.member / bot.tool.admin
platform.account.read / platform.account.manage
auth.permission.read / auth.permission.grant
```

`DEFAULT_GRANTS` 追加 spec §4.4 的平台角色与 admin 角色授予。

- [ ] **Step 4: 跑测试确认通过**

Run: `cd LKM-service && PATH=.venv/bin .venv/bin/pytest tests/test_permission_catalog.py -q`
Expected: PASS。

---

### Task 2: auth 表模型与迁移

**Files:**
- Modify: `LKM-auth/auth/models.py`（文件末尾追加）
- Create: `LKM-auth/alembic/versions/0004_auth_permission_center.py`
- Test: `LKM-service/tests/test_auth_permission_models.py`

**Interfaces:**
- Produces: `PlatformAccount`（`platform_accounts`）、`RolePermission`（`role_permissions`），均继承 `AuthBase`。
- `PlatformAccount` 字段：`id` UUID PK、`platform`、`platform_user_id`、`display_name`、`role_name`、`status`、`bound_user_id`、`created_by`、`created_at`、`updated_at`；唯一约束 `(platform, platform_user_id)`。
- `RolePermission` 字段：`id` UUID PK、`role_name`、`permission`、`enabled`、`created_at`；唯一约束 `(role_name, permission)`。

- [ ] **Step 1: 写失败测试**

- 插入一条 `platform=discord` 账号并读回；
- 重复插入同一 `(platform, platform_user_id)` 抛 `IntegrityError`；
- 同一 `(role_name, permission)` 重复插入抛 `IntegrityError`。

- [ ] **Step 2: 跑测试确认失败**

Run: `cd LKM-service && PATH=.venv/bin .venv/bin/pytest tests/test_auth_permission_models.py -q`
Expected: FAIL，模型/表不存在。

- [ ] **Step 3: 实现模型与迁移**

模型沿用现有 `UUIDPrimaryKeyMixin`、`UTCDateTime`、`now_iso`。迁移用 `IF NOT EXISTS` 裸 SQL（与 0002/0003 一致，离线 `--sql` 体检不连库）：

```python
revision = "0004_auth_permission_center"
down_revision = "0003_auth_oauth_client_picture"

def upgrade():
    op.execute("""
        CREATE TABLE IF NOT EXISTS platform_accounts (
            id UUID PRIMARY KEY,
            platform VARCHAR(16) NOT NULL,
            platform_user_id VARCHAR(128) NOT NULL,
            display_name VARCHAR(128),
            role_name VARCHAR(40) NOT NULL DEFAULT 'platform:member',
            status VARCHAR(16) NOT NULL DEFAULT 'active',
            bound_user_id UUID REFERENCES users(id) ON DELETE SET NULL,
            created_by UUID,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT uq_platform_accounts_platform_user
                UNIQUE (platform, platform_user_id)
        )
    """)
    op.execute("""
        CREATE INDEX IF NOT EXISTS ix_platform_accounts_bound_user_id
        ON platform_accounts (bound_user_id)
    """)
    op.execute("""
        CREATE TABLE IF NOT EXISTS role_permissions (
            id UUID PRIMARY KEY,
            role_name VARCHAR(40) NOT NULL,
            permission VARCHAR(80) NOT NULL,
            enabled BOOLEAN NOT NULL DEFAULT true,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT uq_role_permissions_role_permission
                UNIQUE (role_name, permission)
        )
    """)

def downgrade():
    op.execute("DROP TABLE IF EXISTS role_permissions")
    op.execute("DROP TABLE IF EXISTS platform_accounts")
```

- [ ] **Step 4: 跑测试与迁移门禁**

Run: `cd LKM-service && PATH=.venv/bin .venv/bin/pytest tests/test_auth_permission_models.py -q && uv run python scripts/check_migrations.py`
Expected: PASS。

---

### Task 3: auth 授权求值服务

**Files:**
- Create: `LKM-auth/auth/service_permissions.py`
- Test: `LKM-service/tests/test_auth_permission_service.py`

**Interfaces:**
- Produces:
  - `async def permissions_of_roles(db, roles: Sequence[str]) -> tuple[str, ...]`
  - `async def resolve_user_permissions(db, *, user_id: UUID, selected_roles: tuple[str, ...] | None) -> dict[str, object]`
  - `async def resolve_platform_account(db, *, platform: str, platform_user_id: str) -> dict[str, object]`
  - `async def check_role_permission(db, *, role: str, permission: str) -> bool`
  - `async def set_role_permission(db, *, role: str, permission: str, enabled: bool) -> bool`
  - `async def import_role_permissions(db, rows: Sequence[tuple[str, str, bool]]) -> int`
- 返回快照形状：`{"registered", "status", "roles", "permissions", "account_level"}`。

- [ ] **Step 1: 写失败测试**

覆盖：
- `platform:member` 只得到两个 member 权限点；`platform:admin` 得到四个 bot 消息点；
- `status="disabled"` 返回空 `permissions`；
- 未注册平台账号返回 `registered=False`、`roles=["platform:member"]`、member 权限；
- 人类用户传 `selected_roles=("normal:member",)` 时只得到该角色权限，传 `("admin:super_admin",)` 不得生效（不属于其 authorized 子集）；
- `check_role_permission` 对不存在的角色返回 `False`；
- `set_role_permission` 二次调用不重复插入。

- [ ] **Step 2: 跑测试确认失败**

Run: `cd LKM-service && PATH=.venv/bin .venv/bin/pytest tests/test_auth_permission_service.py -q`
Expected: FAIL，`ModuleNotFoundError: auth.service_permissions`。

- [ ] **Step 3: 实现**

- 人类用户：`UserRepository.get_with_profile` → 检查 `lock_is_active` / `admission_is_active` → `authorized_roles` → `activated_roles(..., selected_roles)` → `[r for r in role_closure(active) if r.startswith(f"{account_level}:")]` → `permissions_of_roles`。
- 平台账号：按唯一键查；`status != "active"` 返回空权限；否则 `roles=(role_name,)`，直接用 `permissions_of_roles`，**不调用 `role_closure`**。
- 未注册：角色 `platform:member`，权限取其授予，`registered=False`。
- `permissions_of_roles` 查 `enabled=True` 的 `role_permissions`，一次 `IN` 查询。
- `import_role_permissions` 用 `ON CONFLICT DO NOTHING`，返回实际插入行数。

- [ ] **Step 4: 跑测试确认通过**

Run: `cd LKM-service && PATH=.venv/bin .venv/bin/pytest tests/test_auth_permission_service.py -q`
Expected: PASS。

---

### Task 4: verdict 增加 permissions

**Files:**
- Modify: `LKM-auth/auth/service_authz.py:145-177`
- Test: `LKM-service/tests/test_auth_internal_seams.py`（追加用例）

**Interfaces:**
- Consumes: Task 3 的 `permissions_of_roles`。
- Produces: `/auth/internal/authz` verdict 新增 `"permissions": list[str]`。

- [ ] **Step 1: 写失败测试**

- 对 `normal:member` 用户调用 `/api/v1/auth/internal/authz`，verdict 含 `permissions`；
- 同一用户用 `selected_roles=("normal:member",)` 时，`permissions` 不含 columnist 权限；
- 失败 verdict（not_found/not_admin 等）不需要 `permissions` 字段。

- [ ] **Step 2: 跑测试确认失败**

Run: `cd LKM-service && PATH=.venv/bin .venv/bin/pytest tests/test_auth_internal_seams.py -q`
Expected: FAIL，缺少 `permissions`。

- [ ] **Step 3: 实现**

在 `authorize_user` 计算 `active` 之后：

```python
valid_roles = tuple(
    r for r in role_closure(active) if r.startswith(f"{account_level}:")
)
permissions = await permissions_of_roles(db, valid_roles)
```

把 `"permissions": list(permissions)` 加入成功返回。

- [ ] **Step 4: 跑测试确认通过**

Run: `cd LKM-service && PATH=.venv/bin .venv/bin/pytest tests/test_auth_internal_seams.py -q`
Expected: PASS。

---

### Task 5: 内部权限接口

**Files:**
- Create: `LKM-auth/auth/router_permission_admin.py`
- Modify: `LKM-auth/auth/main.py:107-132`（加入 `_AUTH_ROUTERS`）
- Test: `LKM-service/tests/test_auth_permission_api.py`

**Interfaces:**
- Consumes: Task 3 的求值函数、`_require_internal_token`。
- Produces 端点（均挂 `/api/v1/auth/internal`）：
  - `POST /authz/resolve`
  - `POST /authz/check-role`
  - `GET /permissions`
  - `GET /role-permissions?role=`
  - `PUT /role-permissions`
  - `POST /role-permissions/import`

入参：

```
resolve: {principal_type, user_id?, platform?, platform_user_id?, selected_roles?}
check-role: {role, permission}
put: {actor_id, role, permission, enabled}
import: {rows: [{role_name, permission, enabled}]}
```

- [ ] **Step 1: 写失败测试**

- 无 Bearer 401；
- `resolve` 用户/平台/未注册/disabled 四种结果；
- `PUT` 的 actor 无 `auth.permission.grant` 时 403，有则生效且幂等；
- `import` 重复调用返回 `imported=0`；
- `GET /permissions` 按命名空间分组。

- [ ] **Step 2: 跑测试确认失败**

Run: `cd LKM-service && PATH=.venv/bin .venv/bin/pytest tests/test_auth_permission_api.py -q`
Expected: FAIL，404。

- [ ] **Step 3: 实现**

- actor 复核：加载 `User`，检查未锁定/准入有效，按全部激活角色算权限，必须含所需点；否则 403。
- `import` 是运维通道，只校验内部 Bearer，不要求 actor，文档注明。
- `GET /permissions` 从 `ALL_PERMISSIONS` 按第一个 `.` 前缀分组。

- [ ] **Step 4: 跑测试确认通过**

Run: `cd LKM-service && PATH=.venv/bin .venv/bin/pytest tests/test_auth_permission_api.py -q`
Expected: PASS。

---

### Task 6: 平台账号管理接口

**Files:**
- Create: `LKM-auth/auth/router_platform_accounts.py`
- Modify: `LKM-auth/auth/main.py:107-132`
- Test: `LKM-service/tests/test_auth_platform_accounts.py`

**Interfaces:**
- 端点：
  - `GET /platform-accounts?platform=&role=&q=&status=&page=&page_size=`
  - `POST /platform-accounts`
  - `PATCH /platform-accounts/{id}`
  - `DELETE /platform-accounts/{id}?actor_id=`
- 读接口只校验内部 Bearer（供 bot 服务端读取，如保留用户名）；写接口要求 `actor_id` 持有 `platform.account.manage`。面板的读权限由 bot backend 自己把关。
- 唯一冲突返回 409；不存在返回 404。

- [ ] **Step 1: 写失败测试**

- 创建 Discord 账号并出现在列表；
- 同平台同 ID 重复创建 409；
- PATCH 改 `role_name`、`status` 生效；
- DELETE 后列表消失；
- 写操作的 actor 无管理权限 403；
- 读列表不需要 actor，只带内部 Bearer 即可；
- 写操作产生审计记录（`audit_logs` 行数增加）。

- [ ] **Step 2: 跑测试确认失败**

Run: `cd LKM-service && PATH=.venv/bin .venv/bin/pytest tests/test_auth_platform_accounts.py -q`
Expected: FAIL，404。

- [ ] **Step 3: 实现**

- 复用 Task 5 的 actor 复核辅助函数（提到共享模块，避免两处重复）。
- `role_name` 只接受 `PLATFORM_ROLES`，否则 422。
- `bound_user_id` 可为空；写入前校验目标 user 存在，不存在 422。
- 写操作用 `auth.service_auth.log_audit`，action 用 `platform_account.create/update/delete`。

- [ ] **Step 4: 跑测试确认通过**

Run: `cd LKM-service && PATH=.venv/bin .venv/bin/pytest tests/test_auth_platform_accounts.py -q`
Expected: PASS。

---

### Task 7: 默认授予种子与 SSO 票据用户名

**Files:**
- Create: `LKM-auth/auth/seed_permissions.py`
- Modify: `LKM-auth/auth/main.py`（lifespan，紧跟现有 bloom seed 之后）
- Modify: `LKM-auth/auth/bot_sso.py`（票据增加 `username`）
- Test: `LKM-service/tests/test_auth_permission_seed.py`、`LKM-service/tests/test_bot_sso.py`

**Interfaces:**
- Produces: `async def seed_permission_grants() -> int`，幂等，返回新增行数。
- bot ticket claims 增加 `username: str`。

- [ ] **Step 1: 写失败测试**

- 连续调用两次 `seed_permission_grants`，第二次返回 0，表行数不变；
- `/auth/internal/bot-ticket` 返回的票据解出 `username` 与 `sub`；
- 种子后 `admin:super_admin` 拥有全部权限点。

- [ ] **Step 2: 跑测试确认失败**

Run: `cd LKM-service && PATH=.venv/bin .venv/bin/pytest tests/test_auth_permission_seed.py tests/test_bot_sso.py -q`
Expected: FAIL。

- [ ] **Step 3: 实现**

- 用自持 session factory 查重后批量插入；`ON CONFLICT DO NOTHING`。
- 在 auth lifespan 中、schema 就绪后同步执行；失败直接抛出，不静默。
- `bot_sso` 铸票处加入 `"username": user.username`。

- [ ] **Step 4: 跑测试确认通过**

Run: `cd LKM-service && PATH=.venv/bin .venv/bin/pytest tests/test_auth_permission_seed.py tests/test_bot_sso.py -q`
Expected: PASS。

---

### Task 8: service 消费 verdict 权限

**Files:**
- Modify: `LKM-service/app/contracts/__init__.py:99-110`（`CurrentUser` 增加 `permissions`）
- Modify: `LKM-service/app/ports_http/claims.py:75-117`
- Test: `LKM-service/tests/test_auth_internal_seams.py` 或新建 `test_current_user_permissions.py`

**Interfaces:**
- `CurrentUser.permissions: tuple[str, ...] = ()`
- `build_current_user` 解析 verdict `permissions`，非法形状抛 `BizError(AuthErr.TOKEN_INVALID)`。

- [ ] **Step 1: 写失败测试**

- verdict 含 `permissions=["admin.dashboard"]` 时 `CurrentUser.permissions` 等于该元组；
- `permissions` 含非字符串、不是 list/tuple、或字段缺失时抛 token invalid（fail-closed，不做旧响应兼容）。

- [ ] **Step 2: 跑测试确认失败**

Run: `cd LKM-service && PATH=.venv/bin .venv/bin/pytest tests/test_current_user_permissions.py -q`
Expected: FAIL。

- [ ] **Step 3: 实现**

在 `build_current_user` 的 active_roles 校验之后加入同样的类型校验，再传入 `CurrentUser`。

- [ ] **Step 4: 跑测试确认通过**

Run: `cd LKM-service && PATH=.venv/bin .venv/bin/pytest tests/test_current_user_permissions.py -q`
Expected: PASS。

---

### Task 9: rbac 服务改读 Cur.permissions

**Files:**
- Modify: `LKM-service/app/modules/rbac/service.py:18-59`
- Create: `LKM-service/app/ports_http/permission_http.py`
- Test: `LKM-service/tests/test_rbac_service.py`（改写）

**Interfaces:**
- `user_has_permission(db, cur, permission) -> bool`：`permission.value in cur.permissions`
- `user_permissions(db, cur) -> tuple[str, ...]`：返回 `cur.permissions`
- `role_has_permission(db, role_name, permission) -> bool`：调 auth `POST /authz/check-role`
- 客户端：`async def check_role(role: str, permission: str) -> bool`，失败返回 `False` 并记日志，按 `(role, permission)` 缓存 60s。

- [ ] **Step 1: 写失败测试**

- `CurrentUser(permissions=("x",))` 对 `Permission.x` 返回 True，对其它 False；
- `user_permissions` 原样返回；
- `role_has_permission` 客户端收到预期 JSON，缓存命中后不再发请求；
- auth 不可用时返回 False。

- [ ] **Step 2: 跑测试确认失败**

Run: `cd LKM-service && PATH=.venv/bin .venv/bin/pytest tests/test_rbac_service.py -q`
Expected: FAIL。

- [ ] **Step 3: 实现**

服务函数不再 import `RolePermissionRepository`。客户端使用 `settings.auth_http_url/token` 与 httpx，超时 5s，失败 fail-closed。

- [ ] **Step 4: 跑测试确认通过**

Run: `cd LKM-service && PATH=.venv/bin .venv/bin/pytest tests/test_rbac_service.py -q`
Expected: PASS。

---

### Task 10: `/admin/auth/me` 与删除 service 侧授权读写

**Files:**
- Modify: `LKM-service/app/modules/admin/auth_router.py:26-48`
- Delete: `LKM-service/app/modules/rbac/seed.py`
- Modify: `LKM-service/app/modules/rbac/repository.py`（只保留 `ResourceRepository`）
- Modify: `LKM-service/app/modules/rbac/service.py`（删 `set_role_permission`）
- Modify: `LKM-service/app/bootstrap.py:887-889`（移除 seed 注册）
- Test: `LKM-service/tests/test_admin_auth_process.py`、`test_rbac_admin.py`、`test_rbac_model.py`

**Interfaces:**
- `/admin/auth/me` 的 `permissions` 直接来自 `cur.permissions`，响应字段不变。

- [ ] **Step 1: 写失败测试/改现有断言**

- `/admin/auth/me` 返回当前会话权限并集；
- 全仓 grep 不到 `seed_rbac`、`RolePermissionRepository`、`set_role_permission`；
- 无未使用的 import。

- [ ] **Step 2: 跑测试确认失败**

Run: `cd LKM-service && PATH=.venv/bin .venv/bin/pytest tests/test_admin_auth_process.py tests/test_rbac_admin.py tests/test_rbac_model.py -q`
Expected: FAIL。

- [ ] **Step 3: 实现**

删除旧的 role_permissions 读写与种子；保留 `check_owner*` 与 `ResourceRepository`。清理测试中直接写表的用例。

- [ ] **Step 4: 跑测试与静态检查**

Run: `cd LKM-service && PATH=.venv/bin .venv/bin/pytest tests/test_admin_auth_process.py tests/test_rbac_admin.py tests/test_rbac_model.py -q && uv run ty check --extra-search-path ../LKM-auth app boot scripts ../LKM-auth/auth`
Expected: PASS。

---

### Task 11: service 授权数据迁移脚本

**Files:**
- Create: `LKM-service/scripts/migrate_rbac_to_auth.py`
- Test: `LKM-service/tests/test_migrate_rbac_to_auth.py`

**Interfaces:**
- CLI 参数：`--from-db-url`、`--auth-url`、`--auth-token`。
- 行为：读 service 库 `role_permissions` 全量行，POST `/api/v1/auth/internal/role-permissions/import`；幂等；打印导入行数。
- `async def collect_rows(conn) -> list[dict]`、`async def import_rows(...) -> int` 可单测。

- [ ] **Step 1: 写失败测试**

- `collect_rows` 把 `(role_name, permission, enabled)` 映射成 import 请求体；
- import 响应 `{"imported": 0}` 时脚本成功退出；
- auth 返回 5xx 时退出码非 0。

- [ ] **Step 2: 跑测试确认失败**

Run: `cd LKM-service && PATH=.venv/bin .venv/bin/pytest tests/test_migrate_rbac_to_auth.py -q`
Expected: FAIL。

- [ ] **Step 3: 实现**

用 SQLAlchemy `Table` 反射/最小定义读表；httpx 单次 POST；不处理业务逻辑。

- [ ] **Step 4: 跑测试确认通过**

Run: `cd LKM-service && PATH=.venv/bin .venv/bin/pytest tests/test_migrate_rbac_to_auth.py -q`
Expected: PASS。

---

### Task 12: bot authz 客户端与缓存

**Files:**
- Create: `LKM-bot/bot/lkm/authz.py`
- Test: `LKM-bot/tests/unit/test_authz_client.py`

**Interfaces:**
- `class AuthzUnavailable(Exception)`
- `def platform_key(raw: str) -> str`：`aiocqhttp|qq -> qq`，`discord -> discord`，`webchat -> webchat`，其它原样。
- `async def resolve_platform(platform: str, platform_user_id: str) -> dict`
- `async def resolve_user(user_id: str) -> dict`
- `async def check_platform(platform: str, platform_user_id: str, permission: str) -> bool`
- `async def platform_admin_names(platform: str) -> tuple[str, ...]`：返回该平台 `status=active`、`role_name=platform:admin` 的 `platform_user_id` 列表。
- `def clear_cache() -> None`

返回快照至少含 `registered/status/roles/permissions`。缓存 TTL 60s、上限 4096 项；过期刷新失败即拒绝，不延长旧权限有效期。未配置 `LKM_AUTH_BASE_URL`/`LKM_AUTH_INTERNAL_TOKEN` 抛 `AuthzUnavailable`。

- [ ] **Step 1: 写失败测试**

- 首次调用发请求，第二次同键命中缓存；
- 未注册账号原样返回 `registered=False`；
- 4096 上限触发淘汰最旧项；
- 未配置抛 `AuthzUnavailable`；缓存超过 60s 后，5xx 必须拒绝，不继续复用旧权限；
- `platform_key` 映射。

- [ ] **Step 2: 跑测试确认失败**

Run: `cd LKM-bot && PATH=.venv/bin .venv/bin/pytest tests/unit/test_authz_client.py -q`
Expected: FAIL，模块不存在。

- [ ] **Step 3: 实现**

复用 `bot/lkm/account_auth.py` 的 env 读取与超时风格；进程内 dict + 单调时钟；加 `# ponytail: 进程内 60s TTL，改权最多延迟 60s` 注释。

- [ ] **Step 4: 跑测试确认通过**

Run: `cd LKM-bot && PATH=.venv/bin .venv/bin/pytest tests/unit/test_authz_client.py -q`
Expected: PASS。

---

### Task 13: 消息侧改为平台账号判定

**Files:**
- Modify: `LKM-bot/bot/core/pipeline/waking_check/stage.py:98-117`
- Modify: `LKM-bot/bot/core/star/filter/permission.py:33-53`
- Modify: `LKM-bot/bot/core/agent/runtime.py:64-94`（如需要）
- Test: `LKM-bot/tests/unit/test_waking_check_api_key_admin.py`、`LKM-bot/tests/test_command_permissions.py`

**Interfaces:**
- 事件 extra：`_platform_permissions: list[str]`。
- `event.role = "admin"` 当且仅当快照含 `bot.tool.admin`；否则 `"member"`。
- 命令过滤：有 `_platform_permissions` 时按权限点判定；没有时（cron/background 等 `_role_resolved` 合成事件）回退到 `event.role`，admin 视为同时持有 admin/member 点。
- ADMIN 需 `bot.command.admin`；MEMBER 需 `bot.command.member` 或 admin；GROUP_ADMIN/SHARED 保留群结构判定并要求对应权限。

- [ ] **Step 1: 写失败测试**

- 平台管理员账号发管理员命令通过；
- 未注册账号可用 member 命令、不可用 admin 命令；
- `disabled` 账号两者都被拒；
- `_role_resolved` 事件不触发平台查询，命令过滤按 `event.role` 回退；
- `_api_key_allow_admin_role=False` 时即使是 admin 账号也降为 member；
- 群管理员过滤仍要求群上下文。

- [ ] **Step 2: 跑测试确认失败**

Run: `cd LKM-bot && PATH=.venv/bin .venv/bin/pytest tests/unit/test_waking_check_api_key_admin.py tests/test_command_permissions.py -q`
Expected: FAIL。

- [ ] **Step 3: 实现**

删除 `admins_id` 循环。解析失败（`AuthzUnavailable`）时：有快照用缓存；无缓存按 member，管理员命令拒绝。把快照权限写入 extra，过滤与工具从 extra 读取。

- [ ] **Step 4: 跑测试确认通过**

Run: `cd LKM-bot && PATH=.venv/bin .venv/bin/pytest tests/unit/test_waking_check_api_key_admin.py tests/test_command_permissions.py -q`
Expected: PASS。

---

### Task 14: cron、shell、open_api 与 API key 合成事件

**Files:**
- Modify: `LKM-bot/bot/core/cron/manager.py:445-492`
- Modify: `LKM-bot/bot/dashboard/services/cron_service.py:88-95`
- Modify: `LKM-bot/bot/dashboard/api/cron.py:77+`
- Modify: `LKM-bot/bot/core/bot_agent_runtime/tools/computer_tools/shell.py:121-157`
- Modify: `LKM-bot/bot/dashboard/services/open_api_service.py:157-168`
- Test: `LKM-bot/tests/unit/test_cron_manager.py`、`test_computer_tool_permissions.py`、`test_api_key_open_api.py`

**Interfaces:**
- dashboard 创建的 cron payload 增加 `creator_user_id`；已有 `origin=api` 且无 creator 的任务用 `legacy_admin=true` 保持管理员。
- cron 角色：`allow_admin_role is False` → member；`legacy_admin` → admin；否则按 creator uid 或 `(umo 平台, sender_id)` 解析。
- shell 复核：`permission_check` 使用执行前重新解析的 `creator_is_admin_now`（走 60s 缓存），不再读 `admins_id`。
- open_api 保留用户名：`platform_admin_names("webchat")`。

- [ ] **Step 1: 写失败测试**

- 工具创建的 cron 由平台账号角色决定；
- disabled 账号的 cron 降为 member；
- `legacy_admin` 任务仍为 admin；
- dashboard 新任务记录 `creator_user_id`；
- shell 对已撤权账号拒绝；
- open_api 拒绝冒用 webchat 管理员用户名；
- 带 `chat:admin` 的 API key 合成管理员仍生效。

- [ ] **Step 2: 跑测试确认失败**

Run: `cd LKM-bot && PATH=.venv/bin .venv/bin/pytest tests/unit/test_cron_manager.py tests/test_computer_tool_permissions.py tests/test_api_key_open_api.py -q`
Expected: FAIL。

- [ ] **Step 3: 实现**

实现上述四条路径；`umo` 平台用 `message_session` 的 `platform_id` 解析。API key 合成路径保持本地判断。

- [ ] **Step 4: 跑测试确认通过**

Run: `cd LKM-bot && PATH=.venv/bin .venv/bin/pytest tests/unit/test_cron_manager.py tests/test_computer_tool_permissions.py tests/test_api_key_open_api.py -q`
Expected: PASS。

---

### Task 15: 面板 uid 透传与 scope→权限点

**Files:**
- Modify: `LKM-bot/bot/dashboard/services/auth_service.py:167,282,413,488-498`
- Modify: `LKM-bot/bot/lkm/sso.py:189-221`
- Modify: `LKM-bot/bot/dashboard/api/auth.py:36-131,169-201`
- Modify: `LKM-bot/bot/lkm/account_auth.py:70-133`（返回体已含 user_id）
- Test: `LKM-bot/tests/test_dashboard.py`、`LKM-bot/tests/test_bot_sso.py`、`LKM-bot/tests/test_api_key_open_api.py`

**Interfaces:**
- `generate_jwt(username, *, user_id: str | None = None, auth_source="password")` 在 payload 写 `uid`。
- `AuthContext` 增加 `user_id: str | None = None`。
- `scope_to_permission(scope: str) -> str`：`"bot.dashboard." + scope.replace(":", ".")`。
- `require_scope`：API key 路径不变；JWT 有 `uid` 时调 `resolve_user` 判权限；无 `uid` 且 `auth_mode=local` **且未配置 SSO 公钥**时全放行（纯开发态）；无 `uid` 的其它情况 403。

- [ ] **Step 1: 写失败测试**

- SSO 票据的 `sub`/`username` 进入面板 JWT；
- `backend` 登录写 `uid`；
- 有 uid 的用户按权限点放行/拒绝；
- `both` 本地密码分支无 uid → 403；
- `local` 且未配 SSO 公钥、无 uid → 放行；配了 SSO 公钥时无 uid → 403；
- API key 仍只按本地 scope。

- [ ] **Step 2: 跑测试确认失败**

Run: `cd LKM-bot && PATH=.venv/bin .venv/bin/pytest tests/test_dashboard.py tests/test_bot_sso.py tests/test_api_key_open_api.py -q`
Expected: FAIL。

- [ ] **Step 3: 实现**

- SSO 交换：`payload["sub"]` 作为 user_id，`payload["username"]` 作为显示名。
- 登录分支：`verify_community_account` 返回的 `user_id` 传入 `generate_jwt`。
- `require_scope` 的权限判定结果按 uid 缓存 60s；`resolve_user` 网络/5xx 故障 → 503，AUTH 业务拒绝保留对应 4xx；缓存过期后不复用旧权限。
- 新增 `GET /api/v1/auth/permissions` 返回 `{"permissions": [...]}` 供面板隐藏菜单。

- [ ] **Step 4: 跑测试确认通过**

Run: `cd LKM-bot && PATH=.venv/bin .venv/bin/pytest tests/test_dashboard.py tests/test_bot_sso.py tests/test_api_key_open_api.py -q`
Expected: PASS。

---

### Task 16: bot 平台账号管理接口

**Files:**
- Create: `LKM-bot/bot/dashboard/api/platform_accounts.py`
- Modify: `LKM-bot/bot/dashboard/api/router.py:7-34,41-69`
- Test: `LKM-bot/tests/test_platform_accounts_api.py`

**Interfaces:**
- `require_platform_permission(permission: str)`：拒绝 API key；解 JWT 取 uid；调 auth 判定，失败 403/503。
- 路由：`GET/POST /api/v1/platform-accounts`、`PATCH/DELETE /api/v1/platform-accounts/{id}`。
- 代理到 auth 内部接口，body 带 `actor_id`。

- [ ] **Step 1: 写失败测试**

- 无 uid 401；
- 无 `platform.account.read` 403；
- 有权限时列表透传 auth 响应；
- 创建请求把 actor_id 传给 auth；
- API key 调用返回 403。

- [ ] **Step 2: 跑测试确认失败**

Run: `cd LKM-bot && PATH=.venv/bin .venv/bin/pytest tests/test_platform_accounts_api.py -q`
Expected: FAIL，404。

- [ ] **Step 3: 实现**

新增 router 并入 `child_routers`；代理使用 `authz` 同一套 base URL/token；错误映射保留 AUTH 的 400/401/403/404/409/422；网络/5xx 故障映射为 503。

- [ ] **Step 4: 跑测试确认通过**

Run: `cd LKM-bot && PATH=.venv/bin .venv/bin/pytest tests/test_platform_accounts_api.py -q`
Expected: PASS。

---

### Task 17: bot-panel 平台账号页面

**Files:**
- Create: `LKM-desktop/webf/bot-panel/src/api/platformAccounts.ts`
- Create: `LKM-desktop/webf/bot-panel/src/views/platform-accounts/PlatformAccountsView.vue`
- Modify: `LKM-desktop/webf/bot-panel/src/router/MainRoutes.ts`
- Modify: `LKM-desktop/webf/bot-panel/src/layouts/full/vertical-sidebar/sidebarItem.ts`
- Modify: i18n 文件（沿用现有键组织方式）

**Interfaces:**
- API 模块导出 `listPlatformAccounts(query)`、`createPlatformAccount(body)`、`updatePlatformAccount(id, body)`、`deletePlatformAccount(id)`。
- 页面含列表、搜索、平台/状态过滤、新建/编辑对话框、禁用/删除操作。

- [ ] **Step 1: 实现页面骨架**

按现有 `src/views` 表格页模板实现，字段：平台、平台 ID、显示名、角色、状态、绑定 UID、更新时间；写操作按钮按 `/api/v1/auth/permissions` 返回的 `platform.account.manage` 显示。

- [ ] **Step 2: 路由与菜单**

在 `MainRoutes.ts` 增加路由，菜单项放入管理分组；i18n 键补齐中英文。

- [ ] **Step 3: 类型检查与构建**

Run: `cd LKM-desktop/webf/bot-panel && pnpm typecheck && pnpm build`
Expected: PASS。构建产物若生成 `dist/`，确认已被 `.gitignore` 覆盖，不提交。

---

### Task 18: 删除 admins_id 与 bot 管理员迁移脚本

**Files:**
- Modify: `LKM-bot/bot/core/config/default.py:240,3353-3363,4657-4663`
- Modify: `LKM-bot/data/cmd_config.json:206`（迁移脚本执行后移除）
- Create: `LKM-bot/scripts/migrate_platform_accounts.py`
- Test: `LKM-bot/tests/unit/test_migrate_platform_accounts.py`
- Modify: `LKM-bot/docs/openspec/**`（引用 `admins_id` 的说明）

**Interfaces:**
- CLI：`--config data/cmd_config.json --platform qq --auth-url --auth-token`。
- 读取 `admins_id` 列表，逐个 POST auth 内部平台账号接口；已存在视为成功；成功后从配置删除 `admins_id`。
- 幂等。

- [ ] **Step 1: 写失败测试**

- 解析配置并生成请求体（平台显式传入）；
- 重复运行不重复创建；
- 成功后配置文件不含 `admins_id`；
- 非零退出码在 auth 5xx 时返回。

- [ ] **Step 2: 跑测试确认失败**

Run: `cd LKM-bot && PATH=.venv/bin .venv/bin/pytest tests/unit/test_migrate_platform_accounts.py -q`
Expected: FAIL。

- [ ] **Step 3: 实现并清理**

- 删除 `admins_id` 默认值、schema、UI 元数据、热重载读取。
- 更新文档与所有测试中对 `admins_id` 的断言。

- [ ] **Step 4: 跑全量 bot 测试与 lint**

Run: `cd LKM-bot && PATH=.venv/bin .venv/bin/pytest -n 8 -q && PATH=.venv/bin .venv/bin/ruff format . && PATH=.venv/bin .venv/bin/ruff check .`
Expected: PASS。

---

### Task 19: 清理 service 授权表与部署文档

**Files:**
- Create: `LKM-service/alembic/versions/0005_drop_role_permissions.py`
- Modify: `docs/DEVELOPMENT.md`、`docs/DEPLOYMENT.md`
- Modify: `LKM-service/tests/deploy/**`（如有契约受影响）
- Test: 全量门禁

**Interfaces:**
- `0005` 只在第 5 阶段执行；`down_revision = "0004_chat_message_pins"`；`upgrade` 删除 `role_permissions` 表与 index，`downgrade` 不恢复数据（注释说明不可逆）。

- [ ] **Step 1: 确认前四阶段稳定**

- service/bot 切换后至少跑通一次完整验收：面板增删账号、QQ/Discord 管理员命令、禁用后拒绝、service 菜单按权限显示。

- [ ] **Step 2: 写迁移与文档**

- `0005` 删除表。
- 文档记录：auth 为唯一授权源、平台账号管理入口、`admins_id` 迁移步骤、`both` 模式限制、回滚边界。

- [ ] **Step 3: 跑完整门禁**

Run:
```
cd LKM-service && PATH=.venv/bin .venv/bin/pytest -n 8 -q
cd LKM-service && uv run ty check --extra-search-path ../LKM-auth app boot scripts ../LKM-auth/auth
cd LKM-service && PYTHONPATH=../LKM-auth uv run lint-imports
cd LKM-service && uv run ruff check --config pyproject.toml app boot scripts ../LKM-auth/auth
cd LKM-service && uv run python scripts/check_raw_sql.py && uv run python scripts/check_migrations.py
cd LKM-service && uv run pytest tests/deploy -q
cd LKM-bot && PATH=.venv/bin .venv/bin/pytest -n 8 -q
cd /home/alma/projects/LKM-Website && python3 scripts/check_doc_links.py
```
Expected: 全部 PASS；新增失败项必须定位到本计划引入或既有基线，报告时不隐瞒。`check_submodule_pointers.py` 在用户提交各仓指针后再跑。

---

## 交付顺序

1. Task 1–7：auth 加性发布，可独立部署。
2. Task 11：跑 service 授权导入（在 service 切换前）。
3. Task 8–10：service 切换，回滚只需回退应用版本。
4. Task 12–17：bot 切换，`admins_id` 代码移除但配置键保留一个版本。
5. Task 18：bot 数据迁移与配置清理。
6. Task 19：删表与文档收尾，不可回退。

每完成一个阶段，停下让用户审阅与提交；跨仓提交按 `LKM-auth`/`LKM-service`/`LKM-bot`/`LKM-desktop` 分别进行，根仓最后更新 submodule 指针。
