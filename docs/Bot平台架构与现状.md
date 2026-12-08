# LKM Bot 平台架构与代码实况

> **文档定位**：说明 `LKM-bot/` 的进程拓扑、消息处理流水线、插件/平台/模型抽象、管理面板
> 以及 LKM 定制层。本文以该子仓库源码与配置为准。
>
> **结构与入口核对日期**：2026-11-28。内部 Python 包名为 `bot`，面向用户的产品名和命令为
> `LKMBot` / `lkmbot`。

## 1. 定位

LKMBot 是 LKM 维护的 AstrBot 发行版，面向多 IM 平台的 LLM 聊天机器人与插件运行框架。它同时包含：

- **Bot Core**：平台接入、消息事件流水线、模型提供商、插件（Stars）、工具、知识库、定时任务。
- **Dashboard**：基于 Vue 3 + Vuetify 的管理面板，由 Python 后端以静态站点 + API 提供。
- **LKM 定制层**：`bot/lkm/` 中与社区站配套的 SSO、子路径部署等逻辑。

## 2. 进程拓扑

```text
main.py
  ├─ runtime_bootstrap / 路径与运行环境初始化
  └─ InitialLoader
       ├─ BotCoreLifecycle
       │    ├─ 平台适配器、消息流水线、插件、Provider、定时任务
       │    └─ SQLite / 配置 / 日志 / 更新器
       └─ BotDashboard
            ├─ FastAPI ASGI API
            ├─ Hypercorn
            └─ 可选外部静态面板（--webui-dir / data/dist 显式挂载）
```

- 默认 HTTP 服务端口为 `6185`（`bot/core/config/default.py` 的 `dashboard.port`）。
- 管理面板前端位于桌面端 `LKM-desktop/webf/bot-panel/` 并随客户端打包；bot 本身只提供
  API。若需浏览器访问面板，可用 `--webui-dir` / `data/dist` 显式挂载独立构建的静态产物。
- 启动命令为 `uv run main.py`；容器镜像暴露 `6185`，入口同为 `python main.py`。

## 3. 消息处理流水线

阶段顺序定义在 `bot/core/pipeline/stage_order.py`：

前置 Life 阶段为 `LifeIngestStage`、`LifeReactionStage`、`LifeAcpStage`、`LifeTurnStage`，
分别处理归档、关键词回应、外部 ACP Agent 与环境回合；具体启用行为由配置决定。之后是：

1. `WakingCheckStage`：检查是否需要唤醒 Bot。
2. `WhitelistCheckStage`：检查群聊/私聊白名单。
3. `SessionStatusCheckStage`：检查会话是否启用。
4. `RateLimitStage`：会话级频率限制。
5. `ContentSafetyCheckStage`：内容安全。
6. `PreProcessStage`：消息预处理。
7. `ProcessStage`：交给 Stars/插件或 LLM Agent 处理。
8. `ResultDecorateStage`：回复前缀、T2I、语音等结果装饰。
9. `RespondStage`：发送最终消息。

Pipeline 的上下文、调度器和阶段基类位于 `bot/core/pipeline/`；平台事件先归一为
`BotMessageEvent`，再进入统一流水线。

## 4. 核心模块

| 目录                           | 职责                                                         |
| ------------------------------ | ------------------------------------------------------------ |
| `bot/core/platform/`       | 平台抽象、消息事件、会话与平台管理器                         |
| `bot/core/provider/`       | LLM/Embedding/TTS/STT/Rerank 等 Provider 抽象与注册          |
| `bot/core/agent/`          | Agent Runner、工具调用、上下文压缩、MCP 客户端、工具图片缓存 |
| `bot/core/star/`           | 插件（Star）生命周期、命令注册、配置、会话级插件状态         |
| `bot/core/tools/`          | 内置工具：cron、知识库、消息、Web 搜索等                     |
| `bot/core/knowledge_base/` | 知识库管理与检索                                             |
| `bot/core/cron/`           | 定时任务管理器与事件                                         |
| `bot/core/db/`             | SQLite 持久化、ORM 模型与 Repository                         |
| `bot/core/computer/`       | 本地文件/终端/沙箱访问与权限控制                             |
| `bot/core/config/`         | 配置模型、默认值、配置 profile 与迁移                        |
| `bot/builtin_stars/`       | 内置命令与群聊上下文插件                                     |
| `bot/api/`                 | 对插件暴露的 API（logger、BotConfig、ToolSet、事件/消息组件、后端服务客户端 `get_backend_client`）；旧 `astrbot.api.all` / `star` / `platform` / `provider` 导入路径已移除 |

## 5. 平台、Provider 与插件

- **平台**：QQ、Telegram、Discord、Slack、飞书/Lark、微信、企业微信、KOOK、Mattermost 等
  适配器通过统一平台接口接入；部分平台同时支持 Webhook/WebSocket/长连接模式。
- **Provider**：OpenAI 兼容、Anthropic、Gemini、DashScope、Xinference 等模型源通过 Provider
  注册表注册，支持文本、视觉、Embedding、Rerank、TTS/STT 等能力。
- **插件（Stars）**：插件可以注册命令、事件处理器、工具、配置项和 Dashboard 自定义页面。
  插件依赖可在运行期安装；生产镜像因此保留编译工具链与 `git`/`ripgrep`。
- **MCP/Skills**：`bot/core/agent/mcp_client.py` 与 `bot/core/skills/` 支持 MCP Server
  和技能包；工具调用统一经 `ToolExecutor` 与权限层。

## 6. 管理面板

### 6.1 后端

- `bot/dashboard/api/` 提供认证、平台、Provider、插件、配置、会话、聊天、知识库、备份、
  统计、日志、Cron、文件、OpenAPI、Skills 等路由。
- `bot/dashboard/services/` 承接业务逻辑，API 层保持薄。
- 配置服务分别位于 `config_profile_service.py`（配置档/系统设置）、
  `config_routing_service.py`（会话路由）、`config_display_service.py`（配置元数据）、
  `config_file_service.py`（配置附件）、`bot_config_service.py`（平台）、
  `provider_config_service.py`（模型源）；共享验证与保存逻辑在 `config_service.py`，
  装配入口是 `bot/dashboard/api/app.py`。路由直接依赖具体服务。
- `bot/dashboard/server.py` 负责 Hypercorn、静态资源、上传大小限制、限流、TOTP、CORS/安全头
  和 Dashboard base path。
- `bot/dashboard/api/open_api.py` 对外提供 OpenAPI 能力，供社区站或其他服务调用。

### 6.2 前端

管理员面板是基于 Vuetify 的 Vue 3 SPA，源码在桌面端 `LKM-desktop/webf/bot-panel/`，随客户端打包；路由组：

| 路由组         | 功能                                    |
| -------------- | --------------------------------------- |
| `/auth/*`      | 登录、首次初始化密码                    |
| `/welcome`     | 欢迎页与运行状态                        |
| `/platforms`   | 消息平台配置                            |
| `/providers`   | 模型 Provider 与模型源                  |
| `/extension/*` | 已安装插件、MCP、Skills、组件 |
| `/config`      | AstrBot 核心配置与配置 profile          |
| `/persona`     | 人设、能力与绑定                        |
| `/data/*`      | 统计、会话、控制台、Trace               |
| `/chat`        | 独立聊天与调试面板                      |

面板作为桌面端小程序随客户端打包（内嵌构建用相对 base）；独立部署时可用
`VITE_BASE_PATH` 决定挂在根路径还是子路径（LKM 默认 `/bot/`）。API/WS/EventSource/iframe
路径由 `src/api/base.ts` 与拦截器统一补前缀。

> bot 镜像是 API-only，网关剥前缀后把 `/bot/api/*` 送给 lkmbot:6185；桌面端通过小程序
> 宿主加载同一份面板产物。

## 7. LKM 定制层

`bot/lkm/` 只放本 fork 相对上游新增的社区集成代码：

- **Dashboard 子路径**：`base_path.py` 规范化 `BOT_DASHBOARD_BASE_PATH`，用于 cookie Path
  和 302 Location；默认空 = 根路径。
- **面板 SSO**：`sso.py` 用社区后台签发的一次性 RS256 票据换取面板会话：
  - 校验 `iss` / `aud=lkm:bot` / `type=bot_sso` / `account_level=admin`；
  - 校验 `jti` 一次性，失败统一拒绝（集成部署下没有可用的密码登录页）；
  - 公钥只读，票据 60 秒过期，响应带 `no-store` / `no-referrer`；
  - 设为 `LKM_BOT_SSO_PUBLIC_KEY(_FILE)` 即进入「后端接管」模式：密码登录、首启初始化与
    桌面会话入口关闭，只有后台校验过 `admin.bot_panel` 的票据能建立面板会话；
  - 当前 `jti` 表在进程内存，**默认假设面板单副本**；扩多副本前必须改为共享存储。
- **后端服务通道**：`backend_client.py` 是 bot → LKM-service 的唯一出口（`LKM_SERVICE_BASE_URL`
  + `LKM_INTERNAL_TOKEN`），负责媒体上传/重签/删除与文件库只读；`bot/core/media_storage.py`
  决定每条媒体是走后端还是回落本地 token 服务（开关是面板配置 `media_storage_mode`），调用点只有一处
  （`components.py` 的 `register_to_file_service` 与 `result_decorate/stage.py` 的 TTS/T2I）。
- **账号统一**：`account_auth.py` 在**独立面板部署**（未配置 SSO 公钥）且
  `dashboard.auth_mode` 为 `both`/`backend` 时，把面板登录的账号密码转给 AUTH 内部端点校验
  （`/api/v1/auth/internal/verify-password`），只接受 `account_level=admin`。接入社区 SSO 后
  该路径整体关闭，面板会话只由后台票据建立。

### 7.1 媒体与文件的双向链路

| 方向 | bot 侧 | 后端侧 | 关键约束 |
| --- | --- | --- | --- |
| 写（bot 产出媒体） | `backend_client.upload_media()` | `POST /api/v1/internal/files` → 内容寻址入 `storage`，登记 `bot_media_objects` | 内部面fail-closed；同内容按 SHA3-256 去重并计引用数 |
| 读（发给 IM 平台） | 直接把返回的 `url` 塞进消息组件 | `GET /api/v1/media/{id}?exp=&sig=` | 无鉴权但带过期 HMAC 签名；签名密钥由内部令牌派生，令牌轮换即失效 |
| 读（社区文件库） | `backend_client.list_library_files()` / `get_library_file_content()` | `GET /api/v1/internal/files/library*` | 只返回 `status=approved` 的条目，待审/拒绝内容不外泄 |

为什么不复用后端的 `library_files`：那张表的核心语义是「社区文件库条目」（人类上传者、版本链、
审阅状态机、公开可见性），bot 媒体四者皆无。独立表让两套清理策略互不污染，仅共享底层
`storage` 后端。

## 8. 外部依赖边界

以下列出主要外联入口；实际网络行为还取决于所启用的平台、模型、插件、MCP 与工具配置，不能把此表当作完整网络白名单：

| 场景 | 是否外联 | 目标 |
| --- | --- | --- |
| 使用统计 | **否** | 指标只写入本机 SQLite（`Metric.upload` 不再上报；上游的 `tickstats.soulter.top` 已移除） |
| 检查更新 | 用户点击时 | `api.github.com/repos/Alma1314/LKM-bot/releases`（GitHub REST，自带 User-Agent） |
| 下载更新包 | 用户点击时 | 该 release 的 `zipball_url`（GitHub）；旧的托管包 registry 已移除 |
| `/help` 公告 | **否** | 不再拉取上游公告 |
| 模型提供商 / IM 平台 / 搜索 / TTS | 用户配置后 | 对应厂商 API（业务必需） |
| 沙箱镜像 | 启用 boxlite 时 | 必须显式配置 `BOT_BOXLITE_IMAGE`；未配置直接报错，无内置镜像 |

面板侧的资源同样自托管：字体（`src/assets/fonts`，随产物打包）、提供商图标（`@lobehub/icons-static-svg` 构建期打包）、语音检测运行时（构建期从 `node_modules` 复制到 `public/vendor/vad`）。构建产物中不再出现 `cdn.jsdelivr.net` / `fonts.googleapis.com` 的实际请求。

## 9. 数据与配置

- 运行期数据目录默认由 `bot/core/utils/bot_path.py` 解析，包含：
  - `data_v4.db`：主 SQLite 数据库；
  - `cmd_config.json`：核心配置；
  - `knowledge_base/kb.db`：知识库数据库；
  - `mcp_server.json`、`skills.json`、附件与临时文件。
- 生产环境应使用持久卷挂载数据目录；容器镜像内的 `data/` 仅用于开发/样例。
- 配置可通过 Dashboard、`data/cmd_config.json` 或环境变量覆盖；敏感值不应提交到仓库。

## 10. 开发与验证

```bash
# Core
uv sync
uv run main.py

# Bot 面板（桌面端 webf 小程序）
cd LKM-desktop/webf/bot-panel
pnpm install
pnpm dev          # 默认 3000，/api 代理到 127.0.0.1:6185
cd .. && node build.mjs   # 产出 assets/webf/bot-panel/

# 质量门禁
uv run ruff check .
uv run ty check .
uv run pytest
```

目录归属和生成产物规则见 [Bot 开发入口](../LKM-bot/README.md#代码结构与开发入口)。
API 路由在 `bot/dashboard/api/` 装配，前端客户端由 `openspec/openapi-v1.yaml` 经
`@hey-api/openapi-ts` 生成到 `LKM-desktop/webf/bot-panel/src/api/generated/`。当前
package.json 没有 `generate:api` 脚本；API 变化时按现有生成配置与工具同步产物。

## 11. 维护边界

- `bot/` 大部分是上游 AstrBot 代码，LKM 定制集中在 `bot/lkm/`；合并上游时优先减少
  对上游文件的本地修改。
- 插件 API、Dashboard API 和 OpenAPI schema 变更时，必须同步更新 Dashboard client 与测试。
- 面板部署在子路径时，所有浏览器可见的绝对路径必须经过 base path 工具，不得直接拼 `/api`。
- SSO 是显式票据换取，不允许降级为“信任社区 Cookie”；配置了公钥后不允许回落到面板密码登录
  （公钥不可读时面板不可用，属 fail-closed）。
