import os
import tempfile
import unittest
from pathlib import Path

from starlette.testclient import TestClient
from server import create_app


class FilesystemApiTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.clock = [0]
        self.client = TestClient(create_app(token="secret", fs_root=self.root, now=lambda: self.clock[0]))
        self.headers = {"Authorization": "Bearer secret"}

    def tearDown(self):
        self.client.close()
        self.tmp.cleanup()

    def open(self, service="fs", config=None):
        result = self.client.post("/v1/filesystems", json={"service": service, "config": config or {}}, headers=self.headers)
        self.assertEqual(result.status_code, 201, result.text)
        return "/v1/filesystems/" + result.json()["sessionId"]

    def test_binary_operations_and_independent_configurations(self):
        c, h = self.client, self.headers
        self.assertEqual(c.post("/v1/filesystems", json={"service": "fs", "config": {}}).status_code, 401)
        a, b = self.open(config={"root": "a"}), self.open(config={"root": "b"})
        path = {"path": "dir/file.bin"}
        self.assertEqual(c.get(a + "/file", params=path, headers=h).status_code, 404)
        self.assertEqual(c.put(a + "/file", params=path, content=b"\x00\xff", headers=h).status_code, 204)
        self.assertEqual(c.get(a + "/file", params=path, headers=h).content, b"\x00\xff")
        self.assertEqual(c.get(b + "/file", params=path, headers=h).status_code, 404)
        entries = c.get(a + "/list", params={"prefix": "dir/f"}, headers=h).json()["entries"]
        self.assertEqual([(e["path"], e["size"]) for e in entries], [("dir/file.bin", 2)])
        self.assertEqual(c.post(a + "/rename", json={"from": path["path"], "to": "dir/renamed"}, headers=h).status_code, 204)
        path["path"] = "dir/renamed"
        self.assertTrue(c.delete(a + "/file", params=path, headers=h).json()["deleted"])
        self.assertFalse(c.delete(a + "/file", params=path, headers=h).json()["deleted"])
        self.assertEqual(c.delete(a, headers=h).status_code, 204)
        self.assertEqual(c.get(a + "/file", params=path, headers=h).headers["x-filesystem-session"], "missing")

    def test_rejects_escape_and_symlinks(self):
        h, c = self.headers, self.client
        outside = self.root.parent / (self.root.name + "-outside")
        outside.mkdir()
        self.addCleanup(outside.rmdir)
        os.symlink(outside, self.root / "linkroot")
        for root in ("../outside", "/tmp", "linkroot/sub", "a/../b", "a\\b"):
            self.assertEqual(c.post("/v1/filesystems", json={"service": "fs", "config": {"root": root}}, headers=h).status_code, 400, root)
        a = self.open(config={"root": "a"})
        (outside / "secret").write_text("secret")
        self.addCleanup((outside / "secret").unlink)
        os.symlink(outside / "secret", self.root / "a/link")
        os.symlink(outside, self.root / "a/linkdir")
        for path in ("../outside", "/outside", "link", "linkdir/secret", "a/../outside", "a\\b"):
            self.assertEqual(c.get(a + "/file", params={"path": path}, headers=h).status_code, 400, path)
            self.assertEqual(c.put(a + "/file", params={"path": path}, content=b"bad", headers=h).status_code, 400, path)
        self.assertEqual((outside / "secret").read_text(), "secret")
        self.assertEqual(c.get(a + "/list", headers=h).json()["entries"], [])

    def test_session_expiration_and_memory_backend(self):
        c, h = self.client, self.headers
        fs, memory = self.open(), self.open("memory")
        self.assertEqual(c.put(memory + "/file", params={"path": "a"}, content=b"data", headers=h).status_code, 204)
        self.clock[0] += 3601
        self.assertEqual(c.get(fs + "/file", params={"path": "a"}, headers=h).headers["x-filesystem-session"], "missing")
        self.assertEqual(c.get(memory + "/file", params={"path": "a"}, headers=h).content, b"data")


if __name__ == "__main__":
    unittest.main()
