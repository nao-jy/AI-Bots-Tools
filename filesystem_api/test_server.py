import json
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
        self.client = TestClient(create_app(token="secret", fs_root=self.root))
        self.headers = {"Authorization": "Bearer secret"}

    def tearDown(self):
        self.client.close()
        self.tmp.cleanup()

    def call(self, op, context, **kwargs):
        return self.client.post(
            "/v1/" + op, json={"context": context, **kwargs}, headers=self.headers
        )

    def write(self, context, path, content):
        return self.client.post(
            "/v1/write",
            data={"context": json.dumps(context), "path": path},
            files={"file": ("file", content, "application/octet-stream")},
            headers=self.headers,
        )

    def test_schema_auth_and_binary_operations(self):
        c, h = self.client, self.headers
        self.assertEqual(c.get("/context-schema").status_code, 401)
        schema = c.get("/context-schema", headers=h).json()
        self.assertEqual(schema["required"], ["service", "config"])
        self.assertEqual(
            schema["properties"]["config"]["additionalProperties"]["type"], "string"
        )
        self.assertTrue(
            schema["properties"]["config"]["additionalProperties"]["writeOnly"]
        )
        self.assertEqual(schema["properties"]["service"]["not"], {"const": "memory"})
        a, b = {"service": "fs", "config": {"root": "a"}}, {
            "service": "fs",
            "config": {"root": "b"},
        }
        self.assertEqual(self.call("read", a, path="dir/file.bin").status_code, 404)
        self.assertEqual(self.write(a, "dir/file.bin", b"\x00\xff").status_code, 204)
        self.assertEqual(self.call("read", a, path="dir/file.bin").content, b"\x00\xff")
        self.assertEqual(self.call("read", b, path="dir/file.bin").status_code, 404)
        entries = self.call("list", a, prefix="dir/f").json()["entries"]
        self.assertEqual(
            [(e["path"], e["size"]) for e in entries], [("dir/file.bin", 2)]
        )
        self.assertEqual(
            self.call(
                "rename", a, **{"from": "dir/file.bin", "to": "dir/new"}
            ).status_code,
            204,
        )
        self.assertTrue(self.call("delete", a, path="dir/new").json()["deleted"])
        self.assertFalse(self.call("delete", a, path="dir/new").json()["deleted"])
        self.assertEqual(
            c.post("/v1/read", json={"path": "dir/file.bin"}, headers=h).status_code,
            400,
        )
        self.assertEqual(
            self.call(
                "read", {"service": "memory", "config": {}}, path="x"
            ).status_code,
            400,
        )
        self.assertEqual(
            self.call(
                "read", {"service": "fs", "config": {"root": 1}}, path="x"
            ).status_code,
            400,
        )
        self.assertEqual(
            self.call(
                "read", {"service": "fs", "config": {}, "extra": True}, path="x"
            ).status_code,
            400,
        )

    def test_directory_lists_immediate_entries_including_empty_folders(self):
        context = {"service": "fs", "config": {"root": "a"}}
        self.assertEqual(self.write(context, "parent/inner/file.txt", b"hello").status_code, 204)
        self.assertEqual(self.write(context, "parent/file.bin", b"x").status_code, 204)
        (self.root / "a" / "parent" / "empty").mkdir()
        recursive = self.call("list", context, prefix="parent/")
        self.assertEqual(recursive.status_code, 200, recursive.text)
        self.assertEqual(
            {entry["path"] for entry in recursive.json()["entries"]},
            {"parent/file.bin", "parent/inner/file.txt"},
        )
        self.assertTrue(all(set(entry) == {"path", "size", "updatedAt"} for entry in recursive.json()["entries"]))
        self.assertEqual(
            self.call("list", context, prefix="parent/", mode="recursive").json(),
            recursive.json(),
        )
        root_listing = self.call("list", context, prefix="", mode="directory")
        self.assertEqual(root_listing.status_code, 200, root_listing.text)
        self.assertIn(("parent/", "directory"), {(e["path"], e["type"]) for e in root_listing.json()["entries"]})
        listing = self.call("list", context, prefix="parent/", mode="directory")
        self.assertEqual(listing.status_code, 200, listing.text)
        self.assertEqual({(e["path"], e["type"]) for e in listing.json()["entries"]}, {
            ("parent/empty/", "directory"), ("parent/inner/", "directory"), ("parent/file.bin", "file")
        })
        self.assertEqual(self.call("list", context, prefix="parent", mode="directory").status_code, 400)
        self.assertEqual(self.call("list", context, prefix="../", mode="directory").status_code, 400)
        self.assertEqual(self.call("list", context, mode="invalid").status_code, 400)

    def test_rejects_escape_and_symlinks_on_each_request(self):
        outside = self.root.parent / (self.root.name + "-outside")
        outside.mkdir()
        self.addCleanup(outside.rmdir)
        os.symlink(outside, self.root / "linkroot")
        for root in ("../outside", "/tmp", "linkroot/sub", "a/../b", "a\\b"):
            self.assertEqual(
                self.call(
                    "read", {"service": "fs", "config": {"root": root}}, path="x"
                ).status_code,
                400,
                root,
            )
        a = {"service": "fs", "config": {"root": "a"}}
        self.assertEqual(self.write(a, "safe", b"safe").status_code, 204)
        (outside / "secret").write_text("secret")
        self.addCleanup((outside / "secret").unlink)
        os.symlink(outside / "secret", self.root / "a/link")
        os.symlink(outside, self.root / "a/linkdir")
        for path in (
            "../outside",
            "/outside",
            "link",
            "linkdir/secret",
            "a/../outside",
            "a\\b",
        ):
            self.assertEqual(self.call("read", a, path=path).status_code, 400, path)
            self.assertEqual(self.write(a, path, b"bad").status_code, 400, path)
        self.assertEqual((outside / "secret").read_text(), "secret")
        self.assertEqual(self.call("list", a, prefix="linkdir/", mode="directory").status_code, 400)
        self.assertEqual(
            [e["path"] for e in self.call("list", a, prefix="", mode="directory").json()["entries"]], ["safe"]
        )
        self.assertEqual(
            [e["path"] for e in self.call("list", a).json()["entries"]], ["safe"]
        )


if __name__ == "__main__":
    unittest.main()
