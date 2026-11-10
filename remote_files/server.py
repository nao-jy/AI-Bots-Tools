"""Read-only OpenDAL MCP server."""

import mimetypes
import os
from typing import Annotated, Any
from urllib.parse import quote

import httpx
import opendal
from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.responses import JSONResponse
from common.file_store import FileStore, run_file_server
from common.credentials import (
    get_oauth_access_token,
    get_tool_context,
    require_oauth_access_token,
)

mcp = MCPServer("remote-files")
file_store = FileStore()
mcp.custom_route("/files/{file_id}", methods=["GET"])(file_store.serve)
MAX_FILE_BYTES = 10 * 1024 * 1024


class ConfigEntry(BaseModel):
    key: str = Field(min_length=1)
    value: str = Field(json_schema_extra={"writeOnly": True})


class ToolContext(BaseModel):
    model_config = ConfigDict(extra="forbid")
    service: str = Field(min_length=1, title="OpenDAL service")
    configuration: list[ConfigEntry] = Field(
        default_factory=list, title="Service configuration"
    )


@mcp.custom_route("/context-schema", methods=["GET"])
async def context_schema(request):
    schema = ToolContext.model_json_schema()
    schema["x-bot-manager-oauth"] = "upstream"
    return JSONResponse(schema)


def operator(ctx: Context):
    try:
        context = ToolContext.model_validate(get_tool_context(ctx))
    except ValidationError:
        raise ValueError("Valid OpenDAL context is required.") from None
    config = {item.key: item.value for item in context.configuration}
    token = get_oauth_access_token(ctx)
    if token is not None:
        config["access_token"] = token
    return opendal.AsyncOperator(context.service, **config)


def metadata(m):
    return {
        "isDirectory": m.is_dir,
        "isFile": m.is_file,
        "contentLength": (
            str(m.content_length) if m.content_length is not None else None
        ),
        "contentType": m.content_type,
        "lastModified": m.last_modified.isoformat() if m.last_modified else None,
        "etag": m.etag,
        "contentEncoding": m.content_encoding,
        "cacheControl": None,
    }


async def export_google_file(ctx: Context, path: str, mime: str, filename: str):
    token = require_oauth_access_token(
        ctx, "Google Drive OAuth authentication is required for Workspace files."
    )
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(headers=headers, timeout=30.0) as c:
        response = await c.get(
            "https://www.googleapis.com/drive/v3/about",
            params={"fields": "exportFormats"},
        )
        response.raise_for_status()
        formats = response.json().get("exportFormats", {}).get(mime, [])
        if not formats:
            raise ValueError(
                "No export format is available for this Google Workspace file."
            )

        def priority(value):
            if value == "text/markdown":
                return 0
            if value.startswith(
                (
                    "application/vnd.openxmlformats-officedocument.",
                    "application/vnd.ms-",
                    "application/vnd.oasis.opendocument.",
                )
            ) or value in ("application/msword", "application/rtf"):
                return 1
            if value.startswith("text/"):
                return 2
            if value.startswith("image/"):
                return 3
            return 4 if value == "application/pdf" else 5

        output_mime = min(formats, key=priority)
        chunks, size = [], 0
        async with c.stream(
            "GET",
            f"https://www.googleapis.com/drive/v3/files/{quote(path, safe='')}/export",
            params={"mimeType": output_mime},
        ) as response:
            response.raise_for_status()
            async for chunk in response.aiter_bytes():
                size += len(chunk)
                if size > MAX_FILE_BYTES:
                    raise ValueError("File exceeds 10 MiB.")
                chunks.append(chunk)
    ext = mimetypes.guess_extension(output_mime) or {"text/markdown": ".md"}.get(
        output_mime, ""
    )
    return os.path.splitext(filename)[0] + ext, output_mime, b"".join(chunks)


@mcp.tool(name="listRemoteFiles")
async def list_remote_files(
    ctx: Context,
    path: str = "",
    recursive: bool = False,
    limit: Annotated[int, Field(ge=1, le=1000)] = 100,
    startAfter: str | None = None,
) -> dict:
    """リモートストレージのファイルを一覧します。"""
    try:
        entries = await operator(ctx).list(
            path, recursive=recursive, limit=limit, start_after=startAfter
        )
        return {
            "entries": [
                {"path": e.path, "name": e.name, **metadata(e.metadata)}
                async for e in entries
            ]
        }
    except Exception:
        return {
            "error": "Could not list remote files. Check the storage configuration and path."
        }


@mcp.tool(name="getRemoteFileMetadata")
async def get_remote_file_metadata(
    ctx: Context, path: Annotated[str, Field(min_length=1)]
) -> dict:
    """リモートファイルのメタデータを取得します。"""
    try:
        return {"path": path, **metadata(await operator(ctx).stat(path))}
    except Exception:
        return {"error": "Could not get remote file metadata."}


@mcp.tool(name="remoteFileExists")
async def remote_file_exists(
    ctx: Context, path: Annotated[str, Field(min_length=1)]
) -> dict:
    """リモートパスの存在を確認します。"""
    try:
        return {"path": path, "exists": await operator(ctx).exists(path)}
    except Exception:
        return {"error": "Could not check remote file existence."}


@mcp.tool(name="getRemoteFileHandle", structured_output=True)
async def get_remote_file_handle(
    ctx: Context, path: Annotated[str, Field(min_length=1)]
) -> dict[str, Any]:
    """リモートファイルを取得し、解析やチャット添付に使えるハンドルを作ります。最大10 MiB。"""
    try:
        op = operator(ctx)
        meta = await op.stat(path)
        if not meta.is_file:
            return {"error": "The specified path is not a file."}
        filename = path.rstrip("/").split("/")[-1]
        if meta.content_type and meta.content_type.startswith(
            ("application/vnd.google-apps.", "application/vnd.google-gemini.")
        ):
            filename, mime, data = await export_google_file(
                ctx, path, meta.content_type, filename
            )
            return {
                **metadata(meta),
                "bot_manager/file": {
                    "filename": filename,
                    "mimeType": mime,
                    "url": file_store.add(data),
                },
            }
        f = await op.open(path, "rb")
        try:
            chunks, size = [], 0
            while True:
                chunk = await f.read(min(65536, MAX_FILE_BYTES + 1 - size))
                if not chunk:
                    break
                size += len(chunk)
                if size > MAX_FILE_BYTES:
                    return {"error": "File exceeds 10 MiB."}
                chunks.append(chunk)
        finally:
            await f.close()
        return {
            **metadata(meta),
            "bot_manager/file": {
                "filename": filename,
                "mimeType": meta.content_type
                or mimetypes.guess_type(filename)[0]
                or "application/octet-stream",
                "url": file_store.add(b"".join(chunks)),
            },
        }
    except ValueError as exc:
        return {"error": str(exc)}
    except Exception:
        return {"error": "Could not read remote file."}


if __name__ == "__main__":
    run_file_server(mcp, 8002)
