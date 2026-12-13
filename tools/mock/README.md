# 前端演示 Mock

在根仓库启动：

```bash
bash tools/mock/mock.sh prism
```

另开终端运行客户端：

```bash
cd LKM-desktop
flutter run -d linux --debug \
  --dart-define=MOCK_EXTERNAL=true \
  --dart-define=MOCK_SERVER_URL=http://127.0.0.1:4010
```

需要 Node.js/npm，以及已经安装依赖的 `LKM-service/.venv`。Prism 使用 4011 端口，
前置服务在 4010 提供 GraphQL 并转发 REST。启动失败会终止，不会留下无法访问上游的代理。

`demo-data.json` 是板块、内容、评论和专栏的共同演示数据源；REST 帖子、时间线及
GraphQL 内容使用相同的 ID。可以编辑标题、正文、计数和标签，然后重启 Mock。
数据包含两个板块、五篇内容、一组评论和一个专栏；头像和封面留空，不依赖外部图片服务。
这是一组读取演示数据，写入接口不会持久化修改。

Prism 仍校验接口契约，GraphQL 仍使用后端实际 schema 校验查询。
未提供演示数据的接口继续使用契约采样，任意对象接口可能返回空对象；不代表所有功能都已具备演示数据。
已有 `recordings/` 的 REST 录制优先于默认演示数据，身份和能力检查保持固定以匹配模拟会话。

只验证 Mock 的定向检查：

```bash
node tools/mock/test_mock.mjs
# 先启动一次 prism，生成实际后端 schema 后：
LKM-service/.venv/bin/python tools/mock/check_graphql_mock.py \
  tools/mock/.cache/graphql.mock.graphql
```

第二项检查直接提取客户端的内容、专栏查询并执行，验证查询、分页、关联 ID 及代理响应头。
不需要运行数据库或整套应用测试。
