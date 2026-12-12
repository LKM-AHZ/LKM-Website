# 博客 PostgreSQL 存储与升级

博客的系列、目录、当前正文和历史版本统一由 PostgreSQL 持有。Git HTTP、裸仓库创建与
删除、push 回填、Redis 仓库锁、孤儿仓库隔离和定时清理均已移除。运行镜像不再安装 Git，
也不再读取 `LKM_BLOG_REPO_DIR`。图片和附件继续使用文件服务与对象存储。

2026-12-12 已执行自动回归并重新生成 OpenAPI 契约。尚未对存量部署执行迁移或发布。
博客迁移 `0007_blog_postgres` 已随 2026-12-12 的迁移链压平折入单条基线 `0001_initial`。
**压平后不再有自动执行列重命名的增量迁移**：新库 `alembic upgrade head` 一次到位；
存量库必须按下文「旧部署切换」人工完成列重命名与历史基线初始化，再
`alembic stamp 0001_initial`（直接重跑基线会撞 `relation already exists`）。

## 数据与接口

- `blog_series.slug` 保留旧仓库名的字符串值，作为普通系列标识。创建系列只需 `title`；
  可选指定 `slug`，省略时生成随机标识。REST 的 `repo_name` 和 GraphQL 的 `repoName`
  字段改为 `slug`，Git 路由删除。
- `blog_content` 保存每个系列路径的当前正文、指纹和版本号。
- `blog_content_revisions` 按 `(content_id, version)` 保存追加式历史、作者、修改说明与时间。
  恢复旧版本创建新版本，保留恢复前的记录。删除整个系列会级联删除正文和历史。
- 同一系列的写入、恢复、发布和删除在外层事务持有同一个 PG 行锁。当前正文与版本快照
  在同一事务提交，不依赖 Redis 或文件卷。
- `PUT /blog/series/{id}/files/{path}` 必须携带 `content`、`base_version`；创建文件使用 0，
  编辑使用读取时的版本。成功返回 `filepath/content/version/updated_at`；过期版本返回 409。
  相同内容且版本正确的普通保存不新增历史；恢复操作总是新增历史。
- 编辑器通过同路径的认证 GET 从主库取得正文和版本；GraphQL 的公开读取继续保留，
  `blogFileContent` 增加 `version`。
- 所有者通过 `GET /blog/series/{id}/revisions?filepath=...` 分页查询历史；
  `before_version` 为排他游标，默认 20 条，最多 100 条。
- `GET /blog/series/{id}/revisions/{version}?filepath=...` 返回指定版本正文；
  `POST /blog/series/{id}/restore` 接收 `filepath/version/base_version`。
- 发布也必须携带 `base_version`，避免编辑器保存后、正式发布前被其他设备修改。
  版本冲突不会覆盖草稿；旧本机草稿没有基准版本号时，必须重新打开服务器文件后再编辑。

## 旧部署切换

这是包含列重命名和接口变更的维护窗口升级，不能在旧业务进程仍运行时执行。

1. 备份业务 PG，并保存完整旧仓库目录（含对象、refs、配置）及系列与仓库名映射。
   保留只读归档，不由新版本自动删除旧目录。停止旧 Git 写入与博客编辑入口。
2. 核对 Git push 成功但 PG 回填失败的内容。只有 Git 中存在的正文必须先显式导入旧版
   PG 写接口并对账；本迁移以现有 PG 正文为准，不会用仓库 HEAD 覆盖 PG。
3. 暂停业务 Deployment 的 HPA/KEDA，再停止全部旧 backend 和业务 worker，等待实际 Pod
   退出。关闭旧 Prefect `reconcile_blog_repos` 定时部署，并处理队列中该退役任务的遗留消息。
   AUTH 与 Bot 使用的通用凭证校验接口保留。
4. 人工执行博客表结构变更，再把迁移链标记到基线。压平后 `versions/` 只有
   `0001_initial`，**没有**会自动做列重命名的增量迁移，因此存量库按顺序执行：
   `blog_series.repo_name` 重命名为 `slug`（含唯一约束改名）、建 `blog_content_revisions`
   并把当前 PG 正文与原版本号写成历史基线、删除 `blog_repo_quarantine` 台账；
   核对无误后 `alembic stamp 0001_initial`。新库直接 `upgrade head` 一次到位。
   发布器仍按 AUTH、业务、Bot 的迁移屏障顺序执行。不会触碰磁盘目录。
5. 即使现有部署使用默认 `create_all`，列重命名也必须显式执行上述 DDL。
   新代码发现 `blog_series` 缺 `slug` 列时拒绝通过加性补列绕过迁移（守卫声明在
   `required_migration_columns`）。已存在版本号不会被重置为 1，
   缺失的旧历史也不会凭空补造；旧 Git 的完整历史保留在只读归档中。
6. 发布配套客户端与后端，恢复业务副本及自动扩缩。发布器在应用滚动前检查旧业务负载已
   停止；完成切换的 Pod 模板带 `lkm.dev/blog-storage=postgres-v1`，后续发布正常滚动。
   首次建库不需要旧系统停机步骤。

新应用不挂载或读取博客仓库。现有 `/data` PVC 仍保留，供存量文件迁移和文件归档使用；
不能因为博客移除 Git 就删除整个卷。Kubernetes 的存储变更也不由本次升级原地执行。

## 备份与回退

日常备份覆盖业务 PG 和对象存储，正文与版本一起恢复。旧 Git 归档只供历史查阅和人工
恢复，不是新写入目标。数据库 downgrade 会移除新增版本表，不会重建或同步旧仓库；
新系统已产生写入后，不能通过直接启动旧版代码实现无损回滚，需先备份并恢复匹配的数据。

## 验证范围

自动回归覆盖跨连接并发保存、事务回滚、历史权限、恢复、过期发布、分页和删除级联；
两条迁移链通过双向离线 SQL 检查（`scripts/check_migrations.py`）。
**原「PG 旧列迁移 / 当前版本基线保留 / 重复升级」的自动回归已随增量迁移压平而移除**——
对应迁移文件不存在后，存量库的列重命名与历史基线初始化改为发布前人工执行并对账，
不再有自动化兜底。桌面回归覆盖版本冲突、本机草稿保留、服务器历史与恢复。

存量真实数据对账、维护窗口升级彩排及多设备人工验收仍须在发布前完成。
自动测试通过不代表已完成存量部署切换。
