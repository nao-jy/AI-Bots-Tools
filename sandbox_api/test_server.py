import asyncio
import threading
import unittest

from starlette.testclient import TestClient
from server import create_app


class FakeConnection:
    def __init__(self, events, files, instance_id, envs):
        self.events, self.files, self.instance_id, self.envs = (
            events,
            files,
            instance_id,
            envs,
        )

    async def execute(self, command):
        self.events.append(["execute", self.instance_id, self.envs, command])
        return {"stdout": command, "stderr": "", "exitCode": 0}

    async def read_file(self, path):
        yield self.files[(self.instance_id, path)]

    async def write_file(self, path, data):
        self.files[(self.instance_id, path)] = data

    async def close(self):
        self.events.append(["connection-closed", self.instance_id])


class FakeTerminal:
    def __init__(self, events):
        self.events = events
        self.output = asyncio.Queue()

    async def send_input(self, data):
        self.events.append(["input", data])
        await self.output.put({"type": "data", "data": data.encode()})

    async def resize(self, cols, rows):
        self.events.append(["resize", {"cols": cols, "rows": rows}])

    async def receive(self):
        while True:
            yield await self.output.get()

    async def close(self):
        await asyncio.sleep(0.01)
        self.events.append(["terminal-closed"])


class FakeProvider:
    name = "Fake"

    def __init__(self):
        self.events, self.files = [], {}

    async def is_available(self):
        return True

    async def create(self, envs, domains, commands):
        self.events.append(["create", envs, domains, commands])
        return "instance-1"

    async def configure(self, instance_id, domains):
        self.events.append(["configure", instance_id, domains])

    async def connect(self, instance_id, envs):
        self.events.append(["connect", instance_id, envs])
        return FakeConnection(self.events, self.files, instance_id, envs)

    async def open_network_command(self, instance_id, envs, domains, command):
        self.events.append(["open-network", instance_id, envs, domains, command])
        return {"stdout": "ok", "stderr": "", "exitCode": 0}

    async def terminal(self, instance_id, envs, domains, size):
        self.events.append(["terminal-open", instance_id])
        return FakeTerminal(self.events)

    async def destroy(self, instance_id):
        self.events.append(["destroy", instance_id])


class SandboxApiTest(unittest.TestCase):
    def test_lifecycle_commands_files_and_terminal(self):
        provider = FakeProvider()
        app = create_app(providers=[provider], token="secret")
        headers = {"Authorization": "Bearer secret"}
        options = {
            "provider": "Fake",
            "envs": {"A": "B"},
            "allowedDomains": ["example.com"],
            "initCommands": ["setup"],
        }
        with TestClient(app) as client:
            self.assertEqual(client.get("/v1/providers").status_code, 401)
            self.assertEqual(
                client.get("/v1/providers", headers=headers).json(),
                {"providers": ["Fake"]},
            )
            result = client.post("/v1/instances", json=options, headers=headers)
            self.assertEqual(result.status_code, 201, result.text)
            self.assertEqual(result.json(), {"instanceId": "instance-1"})
            base = "/v1/instances/instance-1"
            self.assertEqual(
                client.post(
                    base + "/configure", json=options, headers=headers
                ).status_code,
                204,
            )
            command = client.post(
                base + "/commands",
                json={**options, "command": "echo ok"},
                headers=headers,
            )
            self.assertEqual(
                command.json(), {"stdout": "echo ok", "stderr": "", "exitCode": 0}
            )
            self.assertIn(
                ["execute", "instance-1", {"A": "B"}, "echo ok"], provider.events
            )
            file = base + "/file"
            params = {"provider": "Fake", "path": "dir/file.bin"}
            data = bytes([0, 1, 255])
            self.assertEqual(
                client.put(
                    file,
                    params=params,
                    content=data,
                    headers={**headers, "Content-Type": "application/octet-stream"},
                ).status_code,
                204,
            )
            self.assertEqual(
                client.get(file, params=params, headers=headers).content, data
            )
            self.assertEqual(
                len([e for e in provider.events if e[0] == "connection-closed"]), 3
            )
            self.assertEqual(
                client.post(
                    base + "/commands/open-network",
                    json={**options, "command": "setup"},
                    headers=headers,
                ).status_code,
                200,
            )
            with client.websocket_connect("/v1/terminals", headers=headers) as ws:
                ws.send_json(
                    {
                        **options,
                        "type": "open",
                        "instanceId": "instance-1",
                        "size": {"cols": 80, "rows": 24},
                    }
                )
                self.assertEqual(ws.receive_json(), {"type": "ready"})
                ws.send_json({"type": "input", "data": "hello"})
                self.assertEqual(ws.receive_bytes(), b"hello")
                ws.send_json({"type": "resize", "cols": 100, "rows": 30})
                ws.send_json({"type": "close"})
                self.assertEqual(ws.receive_json(), {"type": "closed"})
            self.assertEqual(
                [
                    x
                    for x in provider.events
                    if x[0] in {"input", "resize", "terminal-closed"}
                ],
                [
                    ["input", "hello"],
                    ["resize", {"cols": 100, "rows": 30}],
                    ["terminal-closed"],
                ],
            )
            self.assertEqual(
                client.request(
                    "DELETE", base, json={"provider": "Fake"}, headers=headers
                ).status_code,
                204,
            )
            self.assertIn(["destroy", "instance-1"], provider.events)

    def test_terminal_serializes_operations_on_same_instance(self):
        provider = FakeProvider()
        headers = {"Authorization": "Bearer secret"}
        opts = {"provider": "Fake", "envs": {}, "allowedDomains": []}
        with TestClient(create_app(providers=[provider], token="secret")) as client:
            with client.websocket_connect("/v1/terminals", headers=headers) as ws:
                ws.send_json(
                    {
                        **opts,
                        "type": "open",
                        "instanceId": "same",
                        "size": {"cols": 80, "rows": 24},
                    }
                )
                self.assertEqual(ws.receive_json(), {"type": "ready"})
                done = threading.Event()

                def command():
                    client.post(
                        "/v1/instances/same/commands",
                        json={**opts, "command": "x"},
                        headers=headers,
                    )
                    done.set()

                thread = threading.Thread(target=command)
                thread.start()
                self.assertFalse(done.wait(0.1))
                other = client.post(
                    "/v1/instances/other/commands",
                    json={**opts, "command": "y"},
                    headers=headers,
                )
                self.assertEqual(other.status_code, 200)
                ws.send_json({"type": "close"})
                self.assertEqual(ws.receive_json(), {"type": "closed"})
                self.assertTrue(done.wait(2))
                thread.join()
            self.assertLess(
                provider.events.index(["terminal-closed"]),
                provider.events.index(["execute", "same", {}, "x"]),
            )

    def test_disconnected_terminal_is_closed(self):
        provider = FakeProvider()
        with TestClient(create_app(providers=[provider], token="secret")) as client:
            with client.websocket_connect(
                "/v1/terminals", headers={"Authorization": "Bearer secret"}
            ) as ws:
                ws.send_json(
                    {
                        "type": "open",
                        "provider": "Fake",
                        "instanceId": "instance-1",
                        "envs": {},
                        "allowedDomains": [],
                        "size": {"cols": 80, "rows": 24},
                    }
                )
                self.assertEqual(ws.receive_json(), {"type": "ready"})
        self.assertIn(["terminal-closed"], provider.events)


if __name__ == "__main__":
    unittest.main()
