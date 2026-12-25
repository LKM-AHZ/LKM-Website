# LKM 文档地图

本文档说明每份技术文档的读者、范围和权威边界。站点新闻、公告、隐私政策及用户条款属于产品内容，不属于工程操作文档。

## 从哪里开始

| 需求 | 首选文档 | 补充文档 |
|---|---|---|
| 桌面客户端开发 | [LKM-desktop/README.md](../../LKM-desktop/README.md) | `lib/`、`test/`、`webf/` |
| 第一次了解项目 | [根 README.md](../../README.md) | [文档索引](../README.md)、各子项目 README |
| 本地启动和开发 | [DEVELOPMENT.md](./DEVELOPMENT.md) | 各子项目 README |
| 单机生产部署 | [DEPLOYMENT.md](../deployment/DEPLOYMENT.md) | [OPS-CHEATSHEET.md](../operations/OPS-CHEATSHEET.md) |
| Kubernetes 部署 | [deploy/k8s/README.md](../../deploy/k8s/README.md) | `deploy/k8s/` 清单 |
| 后端接口和测试 | [LKM-service/README.md](../../LKM-service/README.md) | 运行时 `/docs`、`/redoc` |
| 社区机器人（LKM Bot） | [DEPLOYMENT.md](../deployment/DEPLOYMENT.md) 的「LKM Bot」一节 | [LKM-bot/README.md](../../LKM-bot/README.md)（发行版与开发入口） |
| 理解当前架构与业务差距 | [后端架构与现状.md](../architecture/后端架构与现状.md) | [社区需求与开发规划.md](../architecture/社区需求与开发规划.md) |

## 文档职责

### 部署与开发文档

- `README.md`（根仓库）：项目总览、最短启动路径和跨仓库入口。
- `docs/development/DEVELOPMENT.md`：开发环境、日常命令、测试门禁和本地排错。
- `docs/deployment/DEPLOYMENT.md`：Compose 生产架构、配置、上线、回滚、备份、恢复演练和可选组件。
- `docs/operations/OPS-CHEATSHEET.md`：已经部署后的常用命令；不是首次部署教程。
- `deploy/k8s/README.md`：Kustomize 清单、集群差异和已知限制；对应的发布/运维脚本在 `tools/k8s/`。

### 子项目文档

- 桌面客户端：`LKM-desktop/README.md` 说明 Flutter 开发；内置小程序的源码、锁文件、测试和资源均在同仓库的 `webf/` 中。
- 后端：`README.md` 讲服务边界、运行、迁移与验证；接口字段以运行时 OpenAPI 为准。
- 社区机器人：上游 AstrBot 文档在 `LKM-bot/docs/`（平台接入、provider 配置等）；**部署**以
  `docs/deployment/DEPLOYMENT.md` 为准——bot 自带的 `compose.yml`/`k8s/` 示例已删除，收编进根编排，上游文档
  里指向它们的步骤在本仓库不再适用。

### 架构、协议与规划

- 架构文档记录当前模块边界与约束；实时协议记录线上帧格式及客户端接线。
- 开发规划集中记录已有接口、桌面接入差距与验收条件，不把代码存在等同于上线。
- 已失效的评审、借鉴清单与完成里程碑不再并行维护，历史通过 Git 查询。

### 不作为操作手册的 Markdown

- `LKM-service/app/modules/content/articles/markdown-test.md` 是 Markdown 渲染测试夹具，不是面向用户或运维人员的说明文档。

## 代码导航与修改归属

目录与入口核对日期：2026-12-25。四个 `LKM-*` 应用目录均是 `.gitmodules` 声明的独立 Git 子模块。

根仓库按「声明式资产 / 可执行工具 / 文档 / 契约测试」分层：`deploy/` 只放部署清单与配置，
`tools/` 放运维与发布脚本（含 `tools/k8s/`），`scripts/` 放本地开发辅助，`docs/` 按主题分层，
`tests/` 放根级契约测试（测试根仓库资产的子模块契约位于 `LKM-service/tests/deploy/`）。

| 修改内容 | 从哪里进入 | 代码与文档归属 |
|---|---|---|
| 桌面页面、社区交互、编辑器、内置小程序 | `LKM-desktop/lib/`、`LKM-desktop/webf/` | 桌面子仓库；[README](../../LKM-desktop/README.md) |
| 业务 API、异步任务 | `LKM-service/main.py` → `boot/backend.py` → `app/`、`boot/` | 后端子仓库；[结构说明](../../LKM-service/README.md#项目结构) |
| 认证域（AUTH 服务与迁移） | `LKM-auth/auth/`、`LKM-auth/alembic/` | 认证子仓库；经 `PYTHONPATH` 由 `LKM-service` 消费 |
| Bot 消息、管理面板、社区 SSO | `LKM-bot/main.py` → `bot/core/initial_loader.py`；WebUI 在 `LKM-desktop/webf/bot-panel/` | Bot 子仓库；[开发导航](../../LKM-bot/README.md#代码结构与开发入口) |
| 统一启动、网关、容器、部署资产与工具 | `dev.sh` / `dev.ps1`、`docker-compose.yml`、`deploy/`、`tools/`、`scripts/` | 根仓库；跨项目文档在 `docs/` |

应用行为变更的测试与注释放在所属子仓库；跨服务路由、环境变量或协议变化还需同步根仓库文档和
`LKM-service/tests/deploy/` 中的相关契约。不要把 `node_modules/`、`.venv/`、构建产物或运行期数据
当作源码目录整理，也不要手改图标、词典或 API 客户端生成文件。

提交时先在子仓库提交并推送，再在根仓库单独提交相应 gitlink 指针。根仓库的 `git diff` 不展示
子仓库文件内容，应同时查看 `git -C <子仓库> diff`；根目录显示子模块有修改可能表示指针不同、
子仓库有未提交文件，或两者都有。修改前先记录各仓库状态，避免把已有变更混入本次提交。

## 更新规则

1. 命令必须可从文档注明的工作目录直接执行。
2. 环境变量只记录名称、用途和示例，不写真实密钥。
3. 新增服务、端口、worker 或部署 profile 时，同步更新根 README、对应部署文档和运维速查。
4. 修改子项目脚本或测试门禁时，同步更新对应子项目 README。
5. 架构计划与当前实现分开写，使用“当前”“计划”“已废弃”明确状态。
6. 不在多个文档复制大段易变配置；详细配置以 `.env.example` 和可执行清单为单一来源。

## 文档检查

提交前至少执行：

```sh
# 在根仓库检查工程文档的相对文件链接（不递归检查子模块）
python3 scripts/check_doc_links.py

# 核对 Compose 配置可解析
docker compose config --quiet

# 部署文档变更可能影响跨仓契约
(cd LKM-service && uv run pytest tests/deploy -q)
```

先初始化子模块再检查指向子仓库的链接。涉及命令变更时执行适用的静态检查与测试；
未在目标环境执行的部署、备份和恢复步骤，不写成已验证结果。
