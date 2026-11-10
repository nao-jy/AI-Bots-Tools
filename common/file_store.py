"""Short-lived capability URLs for files returned by MCP tools."""

import os
import secrets
import time
from dataclasses import dataclass

from starlette.requests import Request
from starlette.responses import Response
import uvicorn
from mcp.server import MCPServer
from mcp.server.transport_security import TransportSecuritySettings


def run_file_server(mcp: MCPServer, port: int) -> None:
    """Run without access logs: the URL path itself is a file capability."""
    host = "0.0.0.0"
    app = mcp.streamable_http_app(
        host=host,
        streamable_http_path="/mcp",
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=[f"localhost:{port}"],
            allowed_origins=[
                os.environ.get("MCP_ALLOWED_ORIGIN", "http://localhost:8081")
            ],
        ),
    )
    uvicorn.run(app, host=host, port=port, access_log=False)


@dataclass
class StoredFile:
    content: bytes
    expires_at: float


class FileStore:
    def __init__(self, *, ttl: float = 300, max_bytes: int = 64 * 1024 * 1024):
        self.ttl = ttl
        self.max_bytes = max_bytes
        self._files: dict[str, StoredFile] = {}
        self._size = 0

    def _expire(self):
        now = time.monotonic()
        for key, item in list(self._files.items()):
            if item.expires_at <= now:
                self._size -= len(item.content)
                del self._files[key]

    def add(self, content: bytes) -> str:
        self._expire()
        if self._size + len(content) > self.max_bytes:
            raise ValueError("Temporary file storage is full. Try again later.")
        token = secrets.token_urlsafe(32)
        self._files[token] = StoredFile(content, time.monotonic() + self.ttl)
        self._size += len(content)
        return f"files/{token}"

    async def serve(self, request: Request) -> Response:
        self._expire()
        item = self._files.get(request.path_params["file_id"])
        if item is None:
            return Response(status_code=404, headers={"Cache-Control": "no-store"})
        return Response(
            item.content,
            media_type="application/octet-stream",
            headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
        )
