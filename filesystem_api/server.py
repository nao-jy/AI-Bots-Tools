import hmac
import json
import logging
import os
import secrets
import time
from datetime import datetime, timezone
from pathlib import Path

import opendal
import uvicorn
from starlette.applications import Starlette
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

logger = logging.getLogger("filesystem_api")


class Storage:
    def __init__(self, service, config):
        self.operator = opendal.AsyncOperator(service, **config)
        self.local_root = Path(config.get("root", ".")).absolute() if service == "fs" else None

    def path(self, path, empty=False):
        if not isinstance(path, str) or (not empty and not path) or path.startswith("/") or "\\" in path or "\0" in path or any(x in (".", "..") for x in path.split("/")):
            raise ValueError("Invalid storage path")
        if self.local_root:
            current = self.local_root
            for segment in filter(None, path.split("/")):
                current = current / segment
                if current.is_symlink():
                    raise ValueError("symlinks are not allowed")
        return path

    async def read(self, path):
        path = self.path(path)
        if not await self.operator.exists(path) or not (await self.operator.stat(path)).is_file:
            return None
        return await self.operator.read(path)

    async def write(self, path, data):
        await self.operator.write(self.path(path), data)

    async def delete(self, path):
        path = self.path(path)
        if not await self.operator.exists(path):
            return False
        await self.operator.delete(path)
        return True

    async def rename(self, source, target):
        await self.operator.rename(self.path(source), self.path(target))

    async def list(self, prefix):
        prefix = self.path(prefix, empty=True)
        directory = prefix if prefix.endswith("/") else prefix.rpartition("/")[0] + "/" if "/" in prefix else ""
        entries = await self.operator.list(directory, recursive=True)
        result = []
        async for entry in entries:
            if not entry.path.startswith(prefix) or not entry.metadata.is_file:
                continue
            try:
                self.path(entry.path)
            except ValueError:
                continue
            metadata = entry.metadata
            modified = metadata.last_modified or datetime.fromtimestamp(0, timezone.utc)
            result.append({"path": entry.path, "size": metadata.content_length, "updatedAt": modified.isoformat()})
        return result


def create_app(token=None, fs_root=None, now=time.monotonic):
    if not token:
        raise ValueError("FILESYSTEM_API_TOKEN is required")
    allowed_root = Path(fs_root or os.getenv("FILESYSTEM_FS_ROOT", "/data")).resolve()
    allowed_root.mkdir(parents=True, exist_ok=True)
    # Keep in-memory operators until explicitly closed or the service stops.
    sessions = {}

    def clean_sessions():
        cutoff = now() - 3600
        for key, (_, used, service) in list(sessions.items()):
            if service != "memory" and used < cutoff:
                del sessions[key]

    def storage(request):
        clean_sessions()
        key = request.path_params["session_id"]
        if key not in sessions:
            return None
        store, _, service = sessions[key]
        sessions[key] = (store, now(), service)
        return store

    async def create_filesystem(request: Request):
        data = await request.json()
        if not isinstance(data, dict) or not isinstance(data.get("service"), str) or not data["service"] or not isinstance(data.get("config"), dict):
            raise ValueError("Invalid filesystem configuration")
        config = data["config"].copy()
        if not all(isinstance(k, str) and isinstance(v, str) for k, v in config.items()):
            raise ValueError("Invalid filesystem configuration")
        if data["service"] == "fs":
            relative = config.get("root", "")
            if relative.startswith("/") or "\\" in relative or "\0" in relative or any(p in (".", "..") for p in relative.split("/")):
                raise ValueError("Invalid filesystem root")
            root = allowed_root
            for part in filter(None, relative.split("/")):
                root = root / part
                if root.is_symlink():
                    raise ValueError("symlinks are not allowed")
            root.mkdir(parents=True, exist_ok=True)
            config["root"] = str(root)
        clean_sessions()
        key = secrets.token_urlsafe(32)
        sessions[key] = (Storage(data["service"], config), now(), data["service"])
        return JSONResponse({"sessionId": key}, status_code=201)

    def missing_session():
        return JSONResponse({"error": "Filesystem session not found"}, status_code=404, headers={"X-Filesystem-Session": "missing"})

    async def file(request: Request):
        store = storage(request)
        if store is None:
            return missing_session()
        path = request.query_params.get("path")
        if request.method == "GET":
            data = await store.read(path)
            return Response(data, media_type="application/octet-stream") if data is not None else Response(status_code=404)
        if request.method == "PUT":
            await store.write(path, await request.body())
            return Response(status_code=204)
        return JSONResponse({"deleted": await store.delete(path)})

    async def listing(request: Request):
        store = storage(request)
        if store is None:
            return missing_session()
        return JSONResponse({"entries": await store.list(request.query_params.get("prefix", ""))})

    async def rename(request: Request):
        store = storage(request)
        if store is None:
            return missing_session()
        data = await request.json()
        if not isinstance(data, dict):
            raise ValueError("Invalid request")
        await store.rename(data.get("from"), data.get("to"))
        return Response(status_code=204)

    async def close(request: Request):
        sessions.pop(request.path_params["session_id"], None)
        return Response(status_code=204)

    app = Starlette(routes=[Route("/v1/filesystems", create_filesystem, methods=["POST"]), Route("/v1/filesystems/{session_id}", close, methods=["DELETE"]), Route("/v1/filesystems/{session_id}/file", file, methods=["GET", "PUT", "DELETE"]), Route("/v1/filesystems/{session_id}/list", listing), Route("/v1/filesystems/{session_id}/rename", rename, methods=["POST"])])

    async def auth_errors(request, call_next):
        header = request.headers.get("authorization", "")
        if not header.startswith("Bearer ") or not hmac.compare_digest(header[7:].encode(), token.encode()):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        try:
            return await call_next(request)
        except (ValueError, json.JSONDecodeError):
            return JSONResponse({"error": "Invalid request"}, status_code=400)
        except Exception:
            logger.error("Filesystem API operation failed")
            return JSONResponse({"error": "Filesystem operation failed"}, status_code=500)

    app.add_middleware(BaseHTTPMiddleware, dispatch=auth_errors)
    return app


if __name__ == "__main__":
    uvicorn.run(create_app(token=os.getenv("FILESYSTEM_API_TOKEN")), host="0.0.0.0", port=8091, access_log=False)
