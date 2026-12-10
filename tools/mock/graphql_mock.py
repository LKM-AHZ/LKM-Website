#!/usr/bin/env python3
"""GraphQL mock in front of Prism for `mock.sh prism`.

Prism cannot mock `/graphql/v1`: the response depends on the query, so it
answers `null`. This front server listens on the port the desktop already
points at, answers GraphQL with the **real** backend schema (graphql-core
executes and validates the query, strict by default) and a generic field
resolver, and proxies every other request to Prism untouched.

Queries the client sends must validate against the schema — an invalid one
gets the same error the real backend would return, not a silent success.
"""

from __future__ import annotations

import argparse
import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib import error, request

from graphql import (
    build_schema,
    graphql_sync,
    is_enum_type,
    is_list_type,
    is_non_null_type,
    is_object_type,
)

MOCK_ID = "00000000-0000-4000-8000-000000000001"
MOCK_DATE = "2026-01-01T00:00:00Z"
_DATE_FIELDS = {
    "createdat",
    "publishedat",
    "updatedat",
    "reviewedat",
    "viewedat",
    "published",
}
_URL_FIELDS = {"cover", "coverurl", "coverimage", "avatar", "avatarurl"}


def _list_len(field: str) -> int:
    # `children` is recursive; stopping at 0 keeps response size finite.
    if field.lower() == "children":
        return 0
    if field.lower() == "filetree":
        return 1
    return 2


def _scalar(type_name: str, field: str, parent: str) -> object:
    f = field.lower()
    if type_name == "Boolean":
        return f == "ispublic"
    if type_name == "Int":
        return {"page": 1, "pages": 1, "total": 2}.get(f, 3)
    if type_name == "Float":
        return 2.5
    if type_name == "ID" or f == "id" or f.endswith("id"):
        return MOCK_ID
    if f in _DATE_FIELDS:
        return MOCK_DATE
    if f in _URL_FIELDS:
        return None  # nullable: a fake URL would only break Image.network
    if f == "status":
        return "active"
    if parent == "GraphFileTreeNode":
        return "mock.md" if f == "name" else "blob"
    if f in ("name", "authorname", "displayname"):
        return "mockuser"
    if f == "slug":
        return "mock-slug"
    if f == "filepath":
        return "mock.md"
    if f == "title":
        return "模拟标题"
    if "summary" in f or "excerpt" in f or "preview" in f:
        return "这是模拟数据的摘要。"
    if f == "content":
        return "# 模拟内容\n\n由 GraphQL mock 生成。"
    if "keyword" in f or f == "tag" or f == "badge":
        return "mock"
    return "mock"


def _mock_value(gtype, field: str, parent: str):
    if is_non_null_type(gtype):
        return _mock_value(gtype.of_type, field, parent)
    if is_list_type(gtype):
        return [_mock_value(gtype.of_type, field, parent) for _ in range(_list_len(field))]
    if is_enum_type(gtype):
        return next(iter(gtype.values), None)
    if is_object_type(gtype):
        return object()
    return _scalar(gtype.name, field, parent)


def _resolver(_source, info, **_args):
    return _mock_value(info.return_type, info.field_name, info.parent_type.name)


class MockFront(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    schema = None
    upstream = ""

    def do_OPTIONS(self):  # noqa: N802 — BaseHTTPRequestHandler API
        self.send_response(204)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):  # noqa: N802
        self._proxy()

    def do_POST(self):  # noqa: N802
        if self.path.split("?", 1)[0] == "/graphql/v1":
            self._graphql()
        else:
            self._proxy()

    def do_PUT(self):  # noqa: N802
        self._proxy()

    def do_PATCH(self):  # noqa: N802
        self._proxy()

    def do_DELETE(self):  # noqa: N802
        self._proxy()

    def _read_body(self) -> bytes:
        length = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(length) if length else b""

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self._cors()
        self.end_headers()
        self.wfile.write(body)

    def _cors(self) -> None:
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "*")
        self.send_header("Access-Control-Allow-Methods", "GET,POST,PUT,PATCH,DELETE,OPTIONS")

    def _graphql(self) -> None:
        try:
            body = json.loads(self._read_body() or b"{}")
            query = body["query"]
        except (ValueError, KeyError, TypeError):
            self._send(400, b'{"errors":[{"message":"invalid GraphQL request body"}]}', "application/json")
            return
        result = graphql_sync(
            self.schema,
            query,
            variable_values=body.get("variables"),
            operation_name=body.get("operationName"),
            field_resolver=_resolver,
        )
        payload: dict = {}
        if result.data is not None:
            payload["data"] = result.data
        if result.errors:
            payload["errors"] = [e.formatted for e in result.errors]
        self._send(200, json.dumps(payload).encode(), "application/json")

    def _proxy(self) -> None:
        data = None if self.command in ("GET", "HEAD") else self._read_body()
        req = request.Request(self.upstream + self.path, data=data, method=self.command)
        for key, value in self.headers.items():
            if key.lower() not in ("host", "content-length", "connection", "transfer-encoding"):
                req.add_header(key, value)
        try:
            resp = request.urlopen(req, timeout=30)
        except error.HTTPError as exc:
            resp = exc
        except error.URLError as exc:
            self._send(502, json.dumps({"error": f"upstream unavailable: {exc.reason}"}).encode(), "application/json")
            return
        with resp:
            payload = resp.read()
            self._send(resp.status, payload, resp.headers.get("Content-Type", "application/json"))

    def log_message(self, fmt, *args):  # noqa: A003 — keep output one line
        sys.stderr.write("[mock-front] %s %s\n" % (self.command, self.path))


def _self_test(schema_path: str) -> None:
    schema = build_schema(open(schema_path, encoding="utf-8").read())
    queries = {
        "ContentItems": "query ContentItems($page: Int!, $pageSize: Int!) { contentItems(page: $page, pageSize: $pageSize) { items { id contentType title excerpt content tags authorName viewCount likeCount createdAt publishedAt } total page pages } }",
        "ContentItem": "query ContentItem($id: ID!) { contentItem(id: $id) { id title content tags createdAt } }",
        "Comments": "query ContentComments($itemId: ID!, $page: Int!, $pageSize: Int!) { contentComments(itemId: $itemId, page: $page, pageSize: $pageSize) { items { id authorName content floorNumber createdAt } total page pages } }",
        "ViewerState": "query ContentViewerState($contentId: ID!) { contentViewerState(contentId: $contentId) { liked favorited likeCount bookmarkCount } }",
        "Boards": "query Boards { boards { id slug title status isPublic } }",
        "ColumnPosts": "query ColumnPosts($columnId: ID!, $page: Int!, $pageSize: Int!) { columnPosts(columnId: $columnId, page: $page, pageSize: $pageSize) { items { id title summary content publishedAt } total page pages } }",
        "BlogDetail": "query BlogSeriesDetail($id: ID!) { blogSeriesDetail(seriesId: $id) { id title ownerId fileTree { name type } } }",
    }
    for name, query in queries.items():
        result = graphql_sync(schema, query, variable_values={"id": MOCK_ID, "itemId": MOCK_ID, "contentId": MOCK_ID, "columnId": MOCK_ID, "page": 1, "pageSize": 20}, field_resolver=_resolver)
        assert not result.errors, f"{name}: {[e.message for e in result.errors]}"
        assert result.data, f"{name}: empty data"
    bad = graphql_sync(schema, "query Bad { nope }", field_resolver=_resolver)
    assert bad.errors and "Cannot query field" in bad.errors[0].message
    print("graphql_mock self-test ok")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=4010)
    parser.add_argument("--upstream", default="http://127.0.0.1:4011")
    parser.add_argument("--schema", required=True)
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()
    if args.self_test:
        _self_test(args.schema)
        return
    MockFront.schema = build_schema(open(args.schema, encoding="utf-8").read())
    MockFront.upstream = args.upstream.rstrip("/")
    server = ThreadingHTTPServer(("127.0.0.1", args.port), MockFront)
    server.daemon_threads = True
    print(f"GraphQL mock: http://127.0.0.1:{args.port}/graphql/v1 (REST -> {MockFront.upstream})")
    server.serve_forever()


if __name__ == "__main__":
    main()
