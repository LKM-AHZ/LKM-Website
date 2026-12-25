# LKM 项目编排

LKM（理科迷）的本地开发与部署编排仓库，包含 Flutter 桌面客户端、FastAPI 后端和社区机器人。根目录负责容器编排、开发启动脚本和跨项目文档。

> 文档核对：2026-12-25。功能状态以固定的子模块提交及目标环境验收为准。

## 项目组成

| 目录                    | 技术栈                                           |                       默认端口 | 用途                                        |
| ----------------------- | ------------------------------------------------ | -----------------------------: | ------------------------------------------- |
| `LKM-desktop/` | Flutter、Dart、Vue/WebF | — | 桌面客户端与内置小程序 |
| `LKM-service/`          | FastAPI、SQLAlchemy、PostgreSQL、Pulsar/RabbitMQ |                         `8000` | 业务 API 与后台 worker                      |
| `LKM-auth/`             | FastAPI、SQLAlchemy、Alembic                     |                         `8001` | 认证域（AUTH 服务与迁移链）                 |
| `LKM-bot/`              | Python、AstrBot fork                             | `6185`（仅经网关 `/bot/`） | 社区机器人面板，可选组件（`--profile bot`） |

四个 `LKM-*` 目录是独立 Git 子模块；根仓库只管理编排、部署资产、运维工具和跨项目文档。提交前请在实际修改的仓库中分别检查 `git status`。

### 根仓库结构

根锚点：`docker-compose.yml`（Compose 编排）、`dev.sh` / `dev.ps1`（一键本地启动）、`.env.example`（环境变量单一来源）。

| 目录 | 职责 |
|---|---|
| `deploy/` | **声明式部署资产**：Compose 各服务配置、Kustomize 清单（`deploy/k8s/`）、systemd 单元 |
| `tools/` | **可执行运维与发布工具**：`backup.py` / `diagnose.py` / `preflight.py`、`tools/k8s/` 下的 K8s 发布与运维脚本、`tools/mock/` |
| `scripts/` | **本地开发辅助**：`dev.sh` / `dev.ps1` 调用的网关、数据库、密钥准备与契约检查脚本 |
| `docs/` | **跨项目文档**：按 `architecture/`、`development/`、`deployment/`、`operations/` 分层，索引见 [docs/README.md](./docs/README.md) |
| `tests/` | **根级编排契约测试**：按 `compose/`、`k8s/`、`dev/` 分层；测试根仓库资产的子模块契约位于 `LKM-service/tests/deploy/` |

`deploy/k8s/` 只放清单与配置，发布/密钥/备份等脚本统一在 `tools/k8s/`，Kustomize 通过相对路径引用同一份脚本，不留副本。

首次检出或切换根仓库版本后，在没有未保存子仓库改动的前提下初始化对应版本：

```sh
git submodule update --init --recursive
git submodule status
```

代码入口、修改归属和子模块提交流程见 [文档地图的代码导航](./docs/development/DOCUMENTATION.md#代码导航与修改归属)。

## 文档导航

| 入口                                                           | 用途                                             |
| -------------------------------------------------------------- | ------------------------------------------------ |
| [docs/README.md](./docs/README.md)                             | 跨项目文档索引、阅读路径与维护约定               |
| [docs/architecture/后端架构与现状.md](./docs/architecture/后端架构与现状.md)             | 后端服务拓扑、数据模型、认证、消息链路与模块边界 |
| [docs/architecture/Bot平台架构与现状.md](./docs/architecture/Bot平台架构与现状.md)       | Bot 核心、消息流水线、插件生态与管理面板         |
| [docs/architecture/社区需求与开发规划.md](./docs/architecture/社区需求与开发规划.md)     | 一期业务现状、差距、优先级与验收口径             |
| [实时协议](./docs/architecture/实时协议.md) | 上传/通知 WebSocket 与 Centrifugo 聊天接入 |
| [运维速查](./docs/operations/OPS-CHEATSHEET.md) | 已部署环境的更新、排障与备份 |
| [Kubernetes 部署](./deploy/k8s/README.md) | Kustomize 清单、验证流程与生产限制 |
| [DEVELOPMENT.md](./docs/development/DEVELOPMENT.md)                             | 本地开发、环境变量与常用命令                     |
| [DEPLOYMENT.md](./docs/deployment/DEPLOYMENT.md)                               | Compose/Kubernetes 部署、网关、证书与运维        |

## 快速开始

### 环境要求

- Flutter/Dart（版本与命令见 `LKM-desktop/README.md`）；Node.js 24+ 与 pnpm（Bot 面板与桌面端内置小程序）
- Python `>=3.13`、[uv](https://docs.astral.sh/uv/)
- PostgreSQL（业务库 `lkm` 与认证库 `lkm_auth`；本地准备方式见开发手册）
- Git
- Docker Engine + Docker Compose（运行完整基础设施时需要）

### 本地开发

```sh
# Linux / macOS：安装依赖并启动 AUTH(:8001) + 后端(:8000) + 桌面端(flutter run)
./dev.sh
./dev.sh back       # 只启动后端服务
./dev.sh desktop    # 只启动桌面端
./dev.sh --no-run   # 仅安装依赖

# 首次缺少 Linux 平台构建依赖时（安装系统包并 flutter pub get）
cd LKM-desktop && ./buildtools/setup-dev.sh --install
```

Windows 使用 `.\dev.ps1`，安装了 pwsh 的 Linux/macOS 使用 `pwsh ./dev.ps1`，
参数与 `dev.sh` 一致。脚本会为后端补齐缺少的开发密钥，并在启动桌面端前安装、构建
webf 小程序资源（`assets/webf/` 不进 git）。脚本同时起本地网关 `:8002`
（`/api/v1/auth/*` → AUTH `:8001`，其余 → 后端），桌面端与浏览器开发把服务地址指向它。桌面端设备默认按当前平台选择，可用
`DESKTOP_DEVICE` 覆盖。桌面端以非交互方式运行，需要热重载时请单独在
`LKM-desktop` 下执行 `flutter run --dart-define=LKM_SERVER_URL=http://127.0.0.1:8002`
（先运行 `pnpm --dir webf build`）。仅启动 desktop 模式时也需自行配置可用服务地址。

后端 API 地址为 `http://127.0.0.1:8000`，Swagger UI 为 `http://127.0.0.1:8000/docs`。
桌面客户端在设置中配置服务地址。

完整步骤、环境变量和排错见 [DEVELOPMENT.md](./docs/development/DEVELOPMENT.md)。

### 完整容器栈

```sh
cp .env.example .env
# 按模板生成并填写所有必填密钥、密码、Centrifugo 聊天密钥和站点身份
sh deploy/jwt/gen-keys.sh
docker compose config
docker compose up -d --build
docker compose ps
```

不要把 `.env`、私钥、数据库备份或访问令牌提交到 Git。生产部署前必须阅读 [DEPLOYMENT.md](./docs/deployment/DEPLOYMENT.md)。

## 常用验证

```sh
# 桌面客户端
cd LKM-desktop
flutter analyze && flutter test

# 后端（LKM-auth 位于同级目录 ../LKM-auth）
cd ../LKM-service
uv run pytest
uv run ty check --extra-search-path ../LKM-auth app boot scripts ../LKM-auth/auth
PYTHONPATH=../LKM-auth uv run lint-imports
uv run ruff check --config pyproject.toml app boot scripts ../LKM-auth/auth
uv run python scripts/check_raw_sql.py
uv run python scripts/check_migrations.py

# 根仓库编排契约与文档链接
cd ..
LKM-service/.venv/bin/python -m pytest tests/ -q
python3 scripts/check_doc_links.py

# 社区机器人面板（可选组件，默认不随主栈起）
cd ../LKM-bot
python -m pytest
```

## 文档与实现的优先级

发生冲突时，按以下顺序判断当前行为：

1. 可执行配置与源码（`package.json`、`pyproject.toml`、`docker-compose.yml`、Kustomize 清单）；
2. 对应子项目 README；
3. 根级开发、部署与运维文档；
4. 规划和路线图中的历史记录。

发现文档过期时，应在同一个改动中修正文档，并给出可执行的验证命令。

聊天由业务 PG 与 Centrifugo 承载；旧 Tinode 链路及其部署资产已移除。
