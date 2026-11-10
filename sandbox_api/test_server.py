import asyncio
import unittest
from collections import deque

from starlette.testclient import TestClient

from server import create_app


class FakeSession:
    def __init__(self, events, files):
        self.events, self.files = events, files

    async def execute(self, command):
        return {"stdout": command, "stderr": "", "exitCode": 0}

    async def read_file(self, path):
        yield self.files[path]

    async def write_file(self, path, data):
        self.files[path] = data

    async def close(self):
        self.events.append(["session-closed"])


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
        self.events = []
        self.files = {}

    async def is_available(self):
        return True

    async def open(self, instance_id, envs, domains, commands):
        self.events.append(["open", instance_id, envs, domains, commands])
        return FakeSession(self.events, self.files), None if instance_id else "instance-1"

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
        options = {"provider": "Fake", "instanceId": None, "envs": {"A": "B"}, "allowedDomains": ["example.com"], "initCommands": ["setup"]}
        with TestClient(app) as client:
            self.assertEqual(client.get("/v1/providers").status_code, 401)
            self.assertEqual(client.get("/v1/providers", headers=headers).json(), {"providers": ["Fake"]})
            result = client.post("/v1/sessions", json=options, headers=headers)
            self.assertEqual(result.status_code, 201, result.text)
            opened = result.json()
            self.assertEqual(opened["createdInstanceId"], "instance-1")
            sid = opened["sessionId"]
            command = client.post(f"/v1/sessions/{sid}/commands", json={"command": "echo ok"}, headers=headers)
            self.assertEqual(command.json(), {"stdout": "echo ok", "stderr": "", "exitCode": 0})
            file = f"/v1/sessions/{sid}/file"
            data = bytes([0, 1, 255])
            self.assertEqual(client.put(file, params={"path": "dir/file.bin"}, content=data, headers={**headers, "Content-Type": "application/octet-stream"}).status_code, 204)
            self.assertEqual(client.get(file, params={"path": "dir/file.bin"}, headers=headers).content, data)
            self.assertEqual(client.post("/v1/instances/instance-1/commands/open-network", json={**options, "command": "setup"}, headers=headers).status_code, 200)
            with client.websocket_connect("/v1/terminals", headers=headers) as ws:
                ws.send_json({**options, "type": "open", "instanceId": "instance-1", "size": {"cols": 80, "rows": 24}})
                self.assertEqual(ws.receive_json(), {"type": "ready"})
                ws.send_json({"type": "input", "data": "hello"})
                self.assertEqual(ws.receive_bytes(), b"hello")
                ws.send_json({"type": "resize", "cols": 100, "rows": 30})
                ws.send_json({"type": "close"})
                self.assertEqual(ws.receive_json(), {"type": "closed"})
            self.assertEqual([x for x in provider.events if x[0] in {"input", "resize", "terminal-closed"}], [["input", "hello"], ["resize", {"cols": 100, "rows": 30}], ["terminal-closed"]])
            self.assertEqual(client.delete(f"/v1/sessions/{sid}", headers=headers).status_code, 204)
            self.assertEqual(client.post(f"/v1/sessions/{sid}/commands", json={"command": "x"}, headers=headers).status_code, 400)
            self.assertEqual(client.request("DELETE", "/v1/instances/instance-1", json={"provider": "Fake"}, headers=headers).status_code, 204)
            self.assertIn(["destroy", "instance-1"], provider.events)

    def test_sessions_expire_and_release_clients(self):
        provider = FakeProvider()
        now = [1000]
        with TestClient(create_app(providers=[provider], token="secret", now=lambda: now[0])) as client:
            headers = {"Authorization": "Bearer secret"}
            options = {"provider": "Fake", "instanceId": None, "envs": {}, "allowedDomains": [], "initCommands": []}
            sid = client.post("/v1/sessions", json=options, headers=headers).json()["sessionId"]
            now[0] += 3601
            self.assertEqual(client.post(f"/v1/sessions/{sid}/commands", json={"command": "x"}, headers=headers).status_code, 400)
            self.assertIn(["session-closed"], provider.events)

    def test_disconnected_terminal_is_closed(self):
        provider = FakeProvider()
        with TestClient(create_app(providers=[provider], token="secret")) as client:
            with client.websocket_connect("/v1/terminals", headers={"Authorization": "Bearer secret"}) as ws:
                ws.send_json({"type": "open", "provider": "Fake", "instanceId": "instance-1", "envs": {}, "allowedDomains": [], "size": {"cols": 80, "rows": 24}})
                self.assertEqual(ws.receive_json(), {"type": "ready"})
        self.assertIn(["terminal-closed"], provider.events)


if __name__ == "__main__":
    unittest.main()
