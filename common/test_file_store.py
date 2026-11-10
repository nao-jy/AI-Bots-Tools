import unittest
from types import SimpleNamespace
from unittest.mock import patch

from common.file_store import FileStore, run_file_server


class FileStoreTest(unittest.IsolatedAsyncioTestCase):
    async def test_file_server_does_not_enable_access_logs(self):
        with patch("common.file_store.uvicorn.run") as run:
            mcp = SimpleNamespace(streamable_http_app=lambda **kwargs: "asgi-app")
            run_file_server(mcp, 8002)
            run.assert_called_once_with(
                "asgi-app", host="0.0.0.0", port=8002, access_log=False
            )

    async def test_expiry_isolation_capacity_and_reuse(self):
        store = FileStore(ttl=5, max_bytes=5)
        with patch("common.file_store.time.monotonic", return_value=100):
            url = store.add(b"hello")
            token = url.removeprefix("files/")
            self.assertEqual(len(token), 43)
            request = SimpleNamespace(path_params={"file_id": token})
            result = await store.serve(request)
            self.assertEqual(result.body, b"hello")
            self.assertEqual(result.headers["cache-control"], "no-store")
            self.assertEqual((await store.serve(request)).body, b"hello")
            with self.assertRaisesRegex(ValueError, "storage is full"):
                store.add(b"x")
            self.assertEqual(
                (
                    await store.serve(
                        SimpleNamespace(path_params={"file_id": "another"})
                    )
                ).status_code,
                404,
            )
        with patch("common.file_store.time.monotonic", return_value=106):
            self.assertEqual((await store.serve(request)).status_code, 404)
            self.assertTrue(store.add(b"new").startswith("files/"))


if __name__ == "__main__":
    unittest.main()
