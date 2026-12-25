# LKM 项目文档

> 本目录存放跨项目、需要长期维护的设计与需求文档。临时验收记录、个人笔记和一次性排查日志
> 不放在这里。文档中的代码事实以对应子仓库的源码、迁移、测试和部署配置为准。

## 目录分层

- `architecture/`：架构现状、协议与开发规划
- `development/`：本地开发手册与文档地图
- `deployment/`：Compose / Kubernetes 部署手册
- `operations/`：日常运维速查与 HA 演练手册

## 文档索引

| 文档                                              | 适合谁                       | 内容                                                                                        |
| ------------------------------------------------- | ---------------------------- | ------------------------------------------------------------------------------------------- |
| [后端架构与现状](./architecture/后端架构与现状.md)             | 后端开发、运维、架构维护者   | LKM-service 的服务拓扑、数据模型、AUTH、Pulsar、GraphQL、可观测性与模块边界 |
| [Bot平台架构与现状](./architecture/Bot平台架构与现状.md)       | Bot 开发、插件作者、运维     | LKMBot 的启动拓扑、消息流水线、平台/Provider/插件、Dashboard 和 LKM SSO 定制                |
| [社区需求与开发规划](./architecture/社区需求与开发规划.md)     | 产品、桌面端、后端、项目协调者 | 一期各业务域的实现现状、差距、优先级与验收口径                                              |
| [实时协议](./architecture/实时协议.md) | 桌面端、Bot、后端 | `/api/v1/ws/events` 的鉴权、真实帧格式、重连补偿及 Centrifugo 聊天接入 |
| [DEPLOYMENT.md](./deployment/DEPLOYMENT.md) | 部署执行者、运维 | Compose 生产架构、配置、上线与回滚、备份与恢复演练、可选组件与告警投递 |
| [OPS-CHEATSHEET.md](./operations/OPS-CHEATSHEET.md) | 已部署环境的日常运维 | 常用命令速查；不是首次部署教程 |
| [HA_DRILL_RUNBOOK.md](./operations/HA_DRILL_RUNBOOK.md) | 运维、发布执行者 | ≥3 节点 HA/迁移/发布演练清单与本机执行记录 |
| [BOT_HA.md](./operations/BOT_HA.md) | Bot 开发、运维 | Bot 高可用代码覆盖与切换验收记录 |
| [DEVELOPMENT.md](./development/DEVELOPMENT.md) | 开发者 | 本地环境、日常命令、测试门禁与排错 |
| [DOCUMENTATION.md](./development/DOCUMENTATION.md) | 所有人 | 文档地图、职责边界与权威来源 |

> 索引更新：2026-12-25。已移除的历史评审与借鉴清单可从 Git 历史查阅；当前差距统一维护在开发规划中。

## 推荐阅读路径

- **第一次参与开发**：先按 [DEVELOPMENT.md](./development/DEVELOPMENT.md) 启动本地环境，再读对应架构文档和子仓库说明。
- **准备部署或排障**：先读根仓库 [DEPLOYMENT.md](./deployment/DEPLOYMENT.md)，再按《后端架构与现状》的“工程实践”章节核对可观测性、事件契约与探针。
- **规划一期功能**：先读《社区需求与开发规划》第 2 节状态总览，再进入对应业务域查看优先级与验收条件。
- **桌面/Bot 开发**：先读对应子仓库 README 与 AGENTS，Bot 架构见《Bot平台架构与现状》。
- **查找代码或决定改哪个仓库**：先读 [代码导航与修改归属](./development/DOCUMENTATION.md#代码导航与修改归属)，再读对应子仓库的结构说明。
- **跨项目改动**：同时检查根仓库 [AGENTS.md](../AGENTS.md)、
  [LKM-bot/AGENTS.md](../LKM-bot/AGENTS.md) 与各子项目 README。

## 维护约定

1. **代码优先**：实现与文档冲突时，先以代码、迁移、测试和部署配置为准，再更新文档。
2. **写状态而不是口号**：用“已实现 / 部分完成 / 未实现”描述现状，并给出可验证的验收口径。
3. **不复制操作手册**：环境变量、启动命令和部署步骤以 `DEVELOPMENT.md`、`DEPLOYMENT.md` 和
   各子项目 README 为单一来源，本文档只链接，不重复维护。
4. **控制文档层级**：一个主题只保留一个主文档；历史规划与路线图在合并进现状文档后不再并行维护。
5. **提交前更新日期**：涉及架构事实或需求状态的改动，应同步更新文档开头的核对日期。
