import asyncio
import httpx
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import server


def context(config, token=None):
    meta = {"bot_manager/context": config}
    if token:
        meta["bot_manager/oauth"] = {"accessToken": token}
    return SimpleNamespace(request_context=SimpleNamespace(meta=meta))


class RemoteFilesTest(unittest.IsolatedAsyncioTestCase):
    async def test_mcp_call_returns_file_as_structured_content(self):
        with tempfile.TemporaryDirectory() as root:
            Path(root, "hello.txt").write_bytes(b"hello")
            app = server.mcp.streamable_http_app(json_response=True)
            async with app.router.lifespan_context(app):
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app),
                    base_url="http://localhost:8002",
                    headers={"Accept": "application/json, text/event-stream"},
                ) as client:
                    init = await client.post(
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
                    await client.post(
                        "/mcp",
                        headers=headers,
                        json={"jsonrpc": "2.0", "method": "notifications/initialized"},
                    )
                    response = await client.post(
                        "/mcp",
                        headers=headers,
                        json={
                            "jsonrpc": "2.0",
                            "id": 2,
                            "method": "tools/call",
                            "params": {
                                "name": "getRemoteFileHandle",
                                "arguments": {"path": "hello.txt"},
                                "_meta": {
                                    "bot_manager/context": {
                                        "service": "fs",
                                        "configuration": [
                                            {"key": "root", "value": root}
                                        ],
                                    }
                                },
                            },
                        },
                    )
                    result = response.json()["result"]
                    self.assertFalse(result.get("isError"), result)
                    reference = result["structuredContent"]["bot_manager/file"]["url"]
                    self.assertNotIn("aGVsbG8=", response.text)
                    self.assertEqual(
                        (await client.get("/" + reference)).content, b"hello"
                    )
                    self.assertEqual(
                        (await client.get("/" + reference)).content, b"hello"
                    )

    async def test_real_opendal_filesystem_and_file_payload(self):
        with tempfile.TemporaryDirectory() as root:
            Path(root, "hello.txt").write_bytes(b"hello")
            ctx = context(
                {"service": "fs", "configuration": [{"key": "root", "value": root}]}
            )
            entries = await server.list_remote_files(ctx)
            self.assertIn("hello.txt", [entry["name"] for entry in entries["entries"]])
            self.assertTrue(
                (await server.remote_file_exists(ctx, "hello.txt"))["exists"]
            )
            self.assertEqual(
                (await server.get_remote_file_metadata(ctx, "hello.txt"))[
                    "contentLength"
                ],
                "5",
            )
            data = await server.get_remote_file_handle(ctx, "hello.txt")
            file_id = data["bot_manager/file"]["url"].split("/")[-1]
            stored = await server.file_store.serve(
                SimpleNamespace(path_params={"file_id": file_id})
            )
            self.assertEqual(stored.body, b"hello")
            self.assertEqual(data["bot_manager/file"]["filename"], "hello.txt")
            with patch.object(server, "MAX_FILE_BYTES", 3):
                self.assertIn(
                    "exceeds",
                    (await server.get_remote_file_handle(ctx, "hello.txt"))["error"],
                )

    async def test_oauth_is_per_call_and_config_is_not_leaked(self):
        with patch.object(server.opendal, "AsyncOperator") as op:
            server.operator(
                context(
                    {
                        "service": "gdrive",
                        "configuration": [{"key": "access_token", "value": "old"}],
                    },
                    "new",
                )
            )
            op.assert_called_once_with("gdrive", access_token="new")
        self.assertIn("error", await server.list_remote_files(context({"service": ""})))


if __name__ == "__main__":
    unittest.main()
