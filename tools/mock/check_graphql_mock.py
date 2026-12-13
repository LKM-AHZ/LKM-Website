"""Validate real desktop read queries and demo data against the backend schema.

Usage: LKM-service/.venv/bin/python tools/mock/check_graphql_mock.py <schema.graphql>
"""

import re
import sys
import unittest
from email.message import Message
from pathlib import Path
from unittest.mock import patch

import graphql_mock as mock
from graphql import build_schema, graphql_sync

SCHEMA = build_schema(Path(sys.argv.pop(1)).read_text())
ROOT = Path(__file__).resolve().parents[2]


def dart_queries(filename):
    text = (ROOT / "LKM-desktop/lib/core/api" / filename).read_text()
    constants = {}
    for name, body in re.findall(r"const String (\w+)\s*=\s*(.*?);", text, re.DOTALL):
        value = "".join(re.findall(r"'([^']*)'", body)).replace(r"\$", "$")
        for key, replacement in constants.items():
            value = value.replace(f"${key}", replacement)
        constants[name] = value
    return {
        name: value for name, value in constants.items() if value.startswith("query ")
    }


class DemoReadTests(unittest.TestCase):
    def execute(self, query, variables=None):
        result = graphql_sync(
            SCHEMA, query, variable_values=variables, field_resolver=mock._resolver
        )
        self.assertFalse(result.errors, result.errors)
        return result.data

    def test_actual_desktop_queries_return_renderable_content(self):
        first = mock.DEMO["content"][0]
        variables = {
            "id": first["id"],
            "itemId": first["id"],
            "contentId": first["id"],
            "columnId": mock.DEMO["columns"][0]["id"],
            "page": 1,
            "pageSize": 20,
        }
        for filename in ("content_api.dart", "columns_api.dart"):
            for name, query in dart_queries(filename).items():
                with self.subTest(query=name):
                    self.assertTrue(self.execute(query, variables))
        columns = self.execute(
            dart_queries("columns_api.dart")["_columnsQuery"], variables
        )
        self.assertEqual(columns["columns"]["items"][0]["title"], "开发手记")
        self.assertEqual(first["boardId"], mock.DEMO["boards"][0]["id"])

    def test_paging_filters_and_detail_keep_identity(self):
        query = dart_queries("content_api.dart")["_itemsQuery"]
        pages = [
            self.execute(query, {"page": page, "pageSize": 2})["contentItems"]
            for page in (1, 2, 4)
        ]
        self.assertFalse(
            {r["id"] for r in pages[0]["items"]} & {r["id"] for r in pages[1]["items"]}
        )
        self.assertEqual(pages[2]["items"], [])
        filtered = self.execute(
            query, {"page": 1, "pageSize": 20, "contentType": "discussion"}
        )["contentItems"]
        self.assertEqual(filtered["total"], 2)
        detail = self.execute(
            dart_queries("content_api.dart")["_itemQuery"],
            {"id": filtered["items"][1]["id"]},
        )
        self.assertEqual(detail["contentItem"]["title"], filtered["items"][1]["title"])
        self.assertEqual(
            self.execute('{ contentItem(id: "missing") { id } }')["contentItem"], None
        )
        bad = graphql_sync(SCHEMA, "{ unknownField }", field_resolver=mock._resolver)
        self.assertTrue(bad.errors)  # Demo data must not bypass schema validation.

    def test_proxy_preserves_pagination_headers_for_native_and_web(self):
        handler = object.__new__(mock.MockFront)
        handler.command, handler.path, handler.upstream = (
            "GET",
            "/api/v1/sphere/posts",
            "http://prism",
        )
        handler.headers = Message()
        received = []
        handler._send = lambda *args: received.append(args)

        class Response:
            status = 200

            def __init__(self):
                self.headers = {"Content-Type": "application/json", "X-Total": "5"}

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                pass

            def read(self):
                return b"[]"

        with patch.object(mock.request, "urlopen", return_value=Response()):
            handler._proxy()
        self.assertEqual(received[0][3]["X-Total"], "5")
        headers = []
        handler.send_header = lambda *args: headers.append(args)
        handler._cors()
        self.assertIn(
            ("Access-Control-Expose-Headers", "X-Total, X-Request-ID"), headers
        )


if __name__ == "__main__":
    unittest.main()
