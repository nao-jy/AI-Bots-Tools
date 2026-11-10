"""OpenSandbox adapter for the Sandbox API."""

import asyncio
import json
import logging
import os
import re
import shlex
from contextlib import asynccontextmanager
from typing import AsyncIterator
from urllib.parse import quote, urlsplit, urlunsplit

import httpx
import websockets
from opensandbox.config import ConnectionConfig
from opensandbox.models.execd import RunCommandOpts
from opensandbox.models.filesystem import WriteEntry
from opensandbox.models.sandboxes import NetworkPolicy, NetworkRule
from opensandbox.sandbox import Sandbox

logger = logging.getLogger(__name__)


def config() -> ConnectionConfig:
    return ConnectionConfig(
        domain=os.environ.get("OPEN_SANDBOX_DOMAIN"),
        api_key=os.environ.get("OPEN_SANDBOX_API_KEY"),
        use_server_proxy=True,
    )


def lifecycle_client(connection: ConnectionConfig) -> httpx.AsyncClient:
    headers = dict(connection.headers)
    if connection.get_api_key():
        headers["OPEN-SANDBOX-API-KEY"] = connection.get_api_key()
    return httpx.AsyncClient(
        base_url=connection.get_base_url().rstrip("/") + "/",
        headers=headers,
        follow_redirects=False,
        timeout=connection.request_timeout.total_seconds(),
        trust_env=False,
    )


async def get_policy(connection: ConnectionConfig, instance_id: str) -> dict:
    async with lifecycle_client(connection) as client:
        response = await client.get(
            f"sandboxes/{quote(instance_id, safe='')}/networkpolicy"
        )
        response.raise_for_status()
        policy = response.json().get("policy")
        if not isinstance(policy, dict):
            raise ValueError("Network policy response is missing policy")
        return policy


async def replace_policy(
    connection: ConnectionConfig, instance_id: str, policy: dict
) -> None:
    async with lifecycle_client(connection) as client:
        response = await client.put(
            f"sandboxes/{quote(instance_id, safe='')}/networkpolicy", json=policy
        )
        response.raise_for_status()


@asynccontextmanager
async def open_network(sandbox: Sandbox):
    connection = sandbox.connection_config
    previous = await get_policy(connection, sandbox.id)
    await replace_policy(
        connection, sandbox.id, {"defaultAction": "allow", "egress": []}
    )
    try:
        yield
    finally:
        await replace_policy(connection, sandbox.id, previous)


def command_result(result) -> dict:
    return {
        "stdout": "\n".join(item.text for item in result.logs.stdout),
        "stderr": "\n".join(item.text for item in result.logs.stderr),
        "exitCode": result.exit_code if result.exit_code is not None else 0,
    }


def endpoint_url(endpoint: str, protocol: str, suffix: str) -> str:
    base = urlsplit(f"{protocol}://{endpoint}")
    return urlunsplit(
        (base.scheme, base.netloc, base.path.rstrip("/") + suffix, "", "")
    )


def terminal_command(envs: dict[str, str]) -> str:
    assignments = []
    for key, value in envs.items():
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            raise ValueError("Invalid environment variable name")
        assignments.append(f"{key}={shlex.quote(value)}")
    return "exec env " + " ".join([*assignments, "bash", "-i"])


class OpenSandboxConnection:
    def __init__(self, sandbox: Sandbox, envs: dict[str, str]):
        self.sandbox = sandbox
        self.envs = envs

    async def execute(self, command: str) -> dict:
        return command_result(
            await self.sandbox.commands.run(
                command, opts=RunCommandOpts(envs=self.envs)
            )
        )

    async def read_file(self, path: str) -> AsyncIterator[bytes]:
        async for chunk in await self.sandbox.files.read_bytes_stream(path):
            yield chunk

    async def write_file(self, path: str, data: bytes) -> None:
        await self.sandbox.files.write_files([WriteEntry(path=path, data=data)])

    async def close(self) -> None:
        await self.sandbox.close()


class OpenSandboxTerminal:
    def __init__(
        self, sandbox: Sandbox, endpoint, session_id: str, socket, previous: dict
    ):
        self.sandbox = sandbox
        self.endpoint = endpoint
        self.session_id = session_id
        self.socket = socket
        self.previous = previous
        self.closed = False

    async def send_input(self, data: str) -> None:
        await self.socket.send(b"\x00" + data.encode())

    async def resize(self, cols: int, rows: int) -> None:
        await self.socket.send(
            json.dumps({"type": "resize", "cols": cols, "rows": rows})
        )

    async def receive(self):
        async for frame in self.socket:
            if isinstance(frame, bytes):
                if frame[:1] == b"\x01":
                    yield {"type": "data", "data": frame[1:]}
            else:
                try:
                    message = json.loads(frame)
                except (ValueError, TypeError):
                    logger.warning("Invalid OpenSandbox PTY message")
                    continue
                if message.get("type") == "exit":
                    code = message.get("exit_code")
                    text = f"\r\n[PTY exited with code {code if code is not None else 'unknown'}]\r\n"
                    yield {"type": "data", "data": text.encode()}
                    yield {"type": "exit", "exitCode": code}
                    return

    async def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        try:
            await self.socket.close()
            url = endpoint_url(
                self.endpoint.endpoint,
                self.sandbox.connection_config.protocol,
                f"/pty/{quote(self.session_id, safe='')}",
            )
            async with httpx.AsyncClient(
                follow_redirects=False, timeout=30, trust_env=False
            ) as client:
                response = await client.delete(url, headers=self.endpoint.headers)
                if response.status_code != 404:
                    response.raise_for_status()
        finally:
            try:
                await replace_policy(
                    self.sandbox.connection_config, self.sandbox.id, self.previous
                )
            finally:
                await self.sandbox.close()


class OpenSandboxProvider:
    name = "OpenSandbox"

    async def is_available(self) -> bool:
        return bool(os.environ.get("OPEN_SANDBOX_DOMAIN"))

    async def open(
        self,
        instance_id: str | None,
        envs: dict[str, str],
        allowed_domains: list[str],
        init_commands: list[str],
    ):
        connection = config()
        created = None
        if instance_id:
            sandbox = await Sandbox.connect(instance_id, connection_config=connection)
        else:
            sandbox = await Sandbox.create(
                "python:3.12",
                timeout=None,
                connection_config=connection,
                network_policy=NetworkPolicy(defaultAction="deny", egress=[]),
            )
            created = sandbox.id
        try:
            if created and init_commands:
                async with open_network(sandbox):
                    for command in init_commands:
                        result = await sandbox.commands.run(
                            command, opts=RunCommandOpts(envs=envs)
                        )
                        if result.exit_code not in (None, 0):
                            raise ValueError("Sandbox initialization command failed")
            await replace_policy(
                connection,
                sandbox.id,
                {
                    "defaultAction": "deny",
                    "egress": [
                        {"action": "allow", "target": target}
                        for target in allowed_domains
                    ],
                },
            )
        except BaseException:
            try:
                if created:
                    await sandbox.kill()
            finally:
                await sandbox.close()
            raise
        return OpenSandboxConnection(sandbox, envs), created

    async def create(
        self, envs: dict[str, str], allowed_domains: list[str], init_commands: list[str]
    ) -> str:
        connection, instance_id = await self.open(
            None, envs, allowed_domains, init_commands
        )
        try:
            await connection.close()
        except BaseException:
            try:
                await self.destroy(instance_id)
            except Exception:
                logger.error("Failed to remove sandbox after connection cleanup failed")
            raise
        return instance_id

    async def configure(self, instance_id: str, allowed_domains: list[str]) -> None:
        connection, _ = await self.open(instance_id, {}, allowed_domains, [])
        await connection.close()

    async def connect(self, instance_id: str, envs: dict[str, str]):
        sandbox = await Sandbox.connect(instance_id, connection_config=config())
        return OpenSandboxConnection(sandbox, envs)

    async def open_network_command(
        self,
        instance_id: str,
        envs: dict[str, str],
        allowed_domains: list[str],
        command: str,
    ) -> dict:
        sandbox = await Sandbox.connect(instance_id, connection_config=config())
        try:
            async with open_network(sandbox):
                return command_result(
                    await sandbox.commands.run(command, opts=RunCommandOpts(envs=envs))
                )
        finally:
            await sandbox.close()

    async def destroy(self, instance_id: str) -> None:
        sandbox = await Sandbox.connect(instance_id, connection_config=config())
        try:
            await sandbox.kill()
        finally:
            await sandbox.close()

    async def terminal(
        self,
        instance_id: str,
        envs: dict[str, str],
        allowed_domains: list[str],
        size: dict,
    ):
        sandbox = await Sandbox.connect(instance_id, connection_config=config())
        connection = sandbox.connection_config
        previous = None
        endpoint = None
        session_id = None
        socket = None
        try:
            previous = await get_policy(connection, instance_id)
            await replace_policy(
                connection, instance_id, {"defaultAction": "allow", "egress": []}
            )
            endpoint = await sandbox.get_endpoint(44772)
            url = endpoint_url(endpoint.endpoint, connection.protocol, "/pty")
            async with httpx.AsyncClient(
                follow_redirects=False, timeout=30, trust_env=False
            ) as client:
                response = await client.post(
                    url,
                    headers=endpoint.headers,
                    json={"command": terminal_command(envs)},
                )
                response.raise_for_status()
                session_id = response.json().get("session_id")
                if not isinstance(session_id, str) or not session_id:
                    raise ValueError("Invalid PTY session response")
            ws_url = endpoint_url(
                endpoint.endpoint,
                "wss" if connection.protocol == "https" else "ws",
                f"/pty/{quote(session_id, safe='')}/ws",
            )
            socket = await websockets.connect(
                ws_url, additional_headers=endpoint.headers, open_timeout=15, proxy=None
            )
            async with asyncio.timeout(15):
                async for message in socket:
                    if isinstance(message, str):
                        parsed = json.loads(message)
                        if parsed.get("type") == "connected":
                            break
                        if parsed.get("type") == "error":
                            raise ValueError("PTY connection failed")
                else:
                    raise ValueError("PTY connection closed before ready")
            terminal = OpenSandboxTerminal(
                sandbox, endpoint, session_id, socket, previous
            )
            await terminal.resize(size["cols"], size["rows"])
            return terminal
        except BaseException:
            if socket is not None:
                await socket.close()
            try:
                if session_id and endpoint:
                    url = endpoint_url(
                        endpoint.endpoint,
                        connection.protocol,
                        f"/pty/{quote(session_id, safe='')}",
                    )
                    async with httpx.AsyncClient(
                        follow_redirects=False, timeout=30, trust_env=False
                    ) as client:
                        await client.delete(url, headers=endpoint.headers)
            finally:
                try:
                    if previous is not None:
                        await replace_policy(connection, instance_id, previous)
                finally:
                    await sandbox.close()
            raise
