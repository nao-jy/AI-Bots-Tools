import unittest
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import server


def context(token=None):
    meta = {"bot_manager/context": {}}
    if token:
        meta["bot_manager/oauth"] = {"accessToken": token}
    return SimpleNamespace(request_context=SimpleNamespace(meta=meta))


class GDriveTest(unittest.IsolatedAsyncioTestCase):
    async def test_mcp_uses_per_call_oauth_and_returns_structured_file(self):
        seen = []

        def respond(request):
            seen.append(request.headers.get("authorization"))
            if request.url.params.get("alt") == "media":
                return httpx.Response(200, content=b"abc")
            return httpx.Response(
                200, json={"id": "id", "name": "test.txt", "mimeType": "text/plain"}
            )

        real_client = httpx.AsyncClient

        def fake(ctx):
            return real_client(
                transport=httpx.MockTransport(respond),
                headers={"Authorization": f"Bearer {server.token(ctx)}"},
            )

        app = server.mcp.streamable_http_app(json_response=True)
        async with app.router.lifespan_context(app):
            async with real_client(
                transport=httpx.ASGITransport(app=app),
                base_url="http://localhost:8004",
                headers={"Accept": "application/json, text/event-stream"},
            ) as c:
                init = await c.post(
                    "/mcp",
                    json={
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "initialize",
                        "params": {
                            "protocolVersion": "2025-03-26",
                            "capabilities": {},
                            "clientInfo": {"name": "test", "version": "1"},
                        },
                    },
                )
                headers = {"mcp-session-id": init.headers["mcp-session-id"]}
                await c.post(
                    "/mcp",
                    headers=headers,
                    json={"jsonrpc": "2.0", "method": "notifications/initialized"},
                )
                with patch.object(server, "client", side_effect=fake):
                    response = await c.post(
                        "/mcp",
                        headers=headers,
                        json={
                            "jsonrpc": "2.0",
                            "id": 2,
                            "method": "tools/call",
                            "params": {
                                "name": "getGdriveFileHandle",
                                "arguments": {"fileId": "id"},
                                "_meta": {
                                    "bot_manager/context": {},
                                    "bot_manager/oauth": {"accessToken": "secret"},
                                },
                            },
                        },
                    )
                result = response.json()["result"]
                self.assertFalse(result.get("isError"), result)
                reference = result["structuredContent"]["bot_manager/file"]["url"]
                self.assertNotIn("YWJj", response.text)
                self.assertEqual((await c.get("/" + reference)).content, b"abc")
                self.assertNotIn("secret", response.text)
                self.assertEqual(seen, ["Bearer secret", "Bearer secret"])

    async def test_search_get_and_google_document_export(self):
        seen = []

        def respond(request):
            seen.append(
                (
                    request.url.path,
                    request.headers.get("authorization"),
                    dict(request.url.params),
                )
            )
            if request.url.path.endswith("/about"):
                return httpx.Response(
                    200,
                    json={
                        "exportFormats": {
                            "application/vnd.google-apps.document": [
                                "application/pdf",
                                "text/markdown",
                            ]
                        }
                    },
                )
            if request.url.path.endswith("/export"):
                return httpx.Response(200, content=b"# text")
            if request.url.path.endswith("/files/id"):
                return httpx.Response(
                    200,
                    json={
                        "id": "id",
                        "name": "Doc",
                        "mimeType": "application/vnd.google-apps.document",
                    },
                )
            if request.url.path.endswith("/files/missing"):
                return httpx.Response(404, json={"error": "not found"})
            return httpx.Response(
                200,
                json={
                    "files": [{"id": "id", "name": "Doc", "mimeType": "text/plain"}],
                    "nextPageToken": "next",
                },
            )

        real_client = httpx.AsyncClient

        def fake(ctx):
            return real_client(
                transport=httpx.MockTransport(respond),
                headers={"Authorization": f"Bearer {server.token(ctx)}"},
            )

        with patch.object(server, "client", side_effect=fake):
            search = await server.search_gdrive(
                context("one"), "name contains 'Doc'", limit=2
            )
            self.assertEqual(search["nextPageToken"], "next")
            self.assertEqual(search["files"][0]["id"], "id")
            result = await server.get_gdrive_file_handle(context("two"), "id")
            file = result["bot_manager/file"]
            self.assertEqual(file["filename"], "Doc.md")
            self.assertEqual(file["mimeType"], "text/markdown")
            stored = await server.file_store.serve(
                SimpleNamespace(path_params={"file_id": file["url"].split("/")[-1]})
            )
            self.assertEqual(stored.body, b"# text")
            with patch.object(server, "MAX_FILE_BYTES", 3):
                self.assertIn(
                    "exceeds",
                    (await server.get_gdrive_file_handle(context("two"), "id"))[
                        "error"
                    ],
                )
            self.assertFalse(
                (await server.gdrive_file_exists(context("two"), "missing"))["exists"]
            )
            self.assertIn(
                "error", await server.search_gdrive(context(), "name contains 'Doc'")
            )
        self.assertEqual(seen[0][1], "Bearer one")
        self.assertEqual(seen[1][1], "Bearer two")
        self.assertEqual(seen[3][2]["mimeType"], "text/markdown")


if __name__ == "__main__":
    unittest.main()
