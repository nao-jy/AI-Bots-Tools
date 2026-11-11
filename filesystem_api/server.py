import hmac
import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated

import opendal
import uvicorn
from pydantic import BaseModel, ConfigDict, Field, field_validator
from starlette.applications import Starlette
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.datastructures import UploadFile
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

logger = logging.getLogger("filesystem_api")


class Storage:
    def __init__(self, service, config):
        self.operator = opendal.AsyncOperator(service, **config)
        self.local_root = (
            Path(config.get("root", ".")).absolute() if service == "fs" else None
        )

    def path(self, path, empty=False):
        if (
            not isinstance(path, str)
            or (not empty and not path)
            or path.startswith("/")
            or "\\" in path
            or "\0" in path
            or any(x in (".", "..") for x in path.split("/"))
        ):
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
        if (
            not await self.operator.exists(path)
            or not (await self.operator.stat(path)).is_file
        ):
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
        directory = (
            prefix
            if prefix.endswith("/")
            else prefix.rpartition("/")[0] + "/" if "/" in prefix else ""
        )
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
            result.append(
                {
                    "path": entry.path,
                    "size": metadata.content_length,
                    "updatedAt": modified.isoformat(),
                }
            )
        return result

    async def list_directory(self, path):
        path = self.path(path, empty=True)
        if path and not path.endswith("/"):
            raise ValueError("Invalid directory path")
        entries = await self.operator.list(path, recursive=False)
        result = []
        async for entry in entries:
            try:
                self.path(entry.path)
            except ValueError:
                continue
            if not entry.path.startswith(path):
                continue
            relative = entry.path[len(path):].rstrip("/")
            if not relative or "/" in relative:
                continue
            metadata = entry.metadata
            if not metadata.is_file and not metadata.is_dir:
                continue
            modified = metadata.last_modified
            result.append({
                "path": entry.path,
                "type": "file" if metadata.is_file else "directory",
                "size": metadata.content_length if metadata.is_file else None,
                "updatedAt": modified.isoformat() if modified else None,
            })
        return result


class FilesystemContext(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    service: str = Field(
        min_length=1,
        title="OpenDAL service",
        json_schema_extra={"not": {"const": "memory"}},
    )
    config: dict[str, Annotated[str, Field(json_schema_extra={"writeOnly": True})]] = (
        Field(title="OpenDAL configuration")
    )

    @field_validator("service")
    @classmethod
    def reject_memory_backend(cls, service: str) -> str:
        # Each operation creates a new operator, so memory writes would be lost.
        if service == "memory":
            raise ValueError(
                "The memory backend cannot be used with stateless operations"
            )
        return service


def create_app(token=None, fs_root=None):
    if not token:
        raise ValueError("FILESYSTEM_API_TOKEN is required")
    allowed_root = Path(fs_root or os.getenv("FILESYSTEM_FS_ROOT", "/data")).resolve()
    allowed_root.mkdir(parents=True, exist_ok=True)

    def storage(context):
        validated = FilesystemContext.model_validate(context)
        service = validated.service
        config = validated.config.copy()
        if service == "fs":
            relative = config.get("root", "")
            if (
                relative.startswith("/")
                or "\\" in relative
                or "\0" in relative
                or any(p in (".", "..") for p in relative.split("/"))
            ):
                raise ValueError("Invalid filesystem root")
            root = allowed_root
            for part in filter(None, relative.split("/")):
                root = root / part
                if root.is_symlink():
                    raise ValueError("symlinks are not allowed")
            root.mkdir(parents=True, exist_ok=True)
            config["root"] = str(root)
        return Storage(service, config)

    async def context_schema(request):
        return JSONResponse(FilesystemContext.model_json_schema())

    async def body(request):
        data = await request.json()
        if not isinstance(data, dict):
            raise ValueError("Invalid request")
        return data

    async def read(request: Request):
        data = await body(request)
        result = await storage(data.get("context")).read(data.get("path"))
        return (
            Response(result, media_type="application/octet-stream")
            if result is not None
            else Response(status_code=404)
        )

    async def write(request: Request):
        async with request.form(
            max_files=1, max_fields=2, max_part_size=1024 * 1024
        ) as form:
            context = json.loads(form.get("context", ""))
            path = form.get("path")
            file = form.get("file")
            if not isinstance(file, UploadFile):
                raise ValueError("Invalid file")
            await storage(context).write(path, await file.read())
        return Response(status_code=204)

    async def delete(request: Request):
        data = await body(request)
        return JSONResponse(
            {"deleted": await storage(data.get("context")).delete(data.get("path"))}
        )

    async def listing(request: Request):
        data = await body(request)
        mode = data.get("mode", "recursive")
        backend = storage(data.get("context"))
        if mode == "recursive":
            entries = await backend.list(data.get("prefix", ""))
        elif mode == "directory":
            entries = await backend.list_directory(data.get("prefix", ""))
        else:
            raise ValueError("Invalid listing mode")
        return JSONResponse({"entries": entries})

    async def rename(request: Request):
        data = await body(request)
        await storage(data.get("context")).rename(data.get("from"), data.get("to"))
        return Response(status_code=204)

    app = Starlette(
        routes=[
            Route("/context-schema", context_schema),
            Route("/v1/read", read, methods=["POST"]),
            Route("/v1/write", write, methods=["POST"]),
            Route("/v1/delete", delete, methods=["POST"]),
            Route("/v1/list", listing, methods=["POST"]),
            Route("/v1/rename", rename, methods=["POST"]),
        ]
    )

    async def auth_errors(request, call_next):
        header = request.headers.get("authorization", "")
        if not header.startswith("Bearer ") or not hmac.compare_digest(
            header[7:].encode(), token.encode()
        ):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        try:
            return await call_next(request)
        except (ValueError, json.JSONDecodeError):
            return JSONResponse(
                {"error": "Invalid request or filesystem context"}, status_code=400
            )
        except Exception:
            logger.error("Filesystem API operation failed")
            return JSONResponse(
                {"error": "Filesystem operation failed"}, status_code=500
            )

    app.add_middleware(BaseHTTPMiddleware, dispatch=auth_errors)
    return app


if __name__ == "__main__":
    uvicorn.run(
        create_app(token=os.getenv("FILESYSTEM_API_TOKEN")),
        host="0.0.0.0",
        port=8091,
        access_log=False,
    )
