"""Google Drive read-only MCP tools."""

import logging
import mimetypes
import os
from typing import Annotated, Any
from urllib.parse import quote

import httpx
from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from pydantic import Field
from starlette.responses import JSONResponse
from common.file_store import FileStore, run_file_server
from common.credentials import require_oauth_access_token

mcp = MCPServer("gdrive")
file_store = FileStore()
mcp.custom_route("/files/{file_id}", methods=["GET"])(file_store.serve)
logging.getLogger("httpx").setLevel(logging.WARNING)
BASE = "https://www.googleapis.com/drive/v3"
FIELDS = "id,name,mimeType,size,modifiedTime,createdTime,md5Checksum,webViewLink,description,parents,trashed"
FOLDER = "application/vnd.google-apps.folder"
MAX_FILE_BYTES = 10 * 1024 * 1024
Limit = Annotated[int, Field(ge=1, le=1000)]
NonEmpty = Annotated[str, Field(min_length=1)]


@mcp.custom_route("/context-schema", methods=["GET"])
async def context_schema(request):
    return JSONResponse(
        {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
            "x-bot-manager-oauth": "upstream",
        }
    )


def token(ctx: Context) -> str:
    return require_oauth_access_token(
        ctx, "Google Drive OAuth authentication is required."
    )


def client(ctx: Context):
    return httpx.AsyncClient(
        headers={"Authorization": f"Bearer {token(ctx)}", "Accept": "application/json"},
        timeout=30.0,
    )


def encode(value: str) -> str:
    return quote(value, safe="")


def serialize(file: dict) -> dict:
    mime = file.get("mimeType")
    return {
        "id": file.get("id"),
        "name": file.get("name"),
        "mimeType": mime,
        "isDirectory": mime == FOLDER,
        "isFile": bool(mime and mime != FOLDER),
        "contentLength": file.get("size"),
        "lastModified": file.get("modifiedTime"),
        "createdTime": file.get("createdTime"),
        "md5Checksum": file.get("md5Checksum"),
        "webViewLink": file.get("webViewLink"),
        "description": file.get("description"),
        "parents": file.get("parents") or [],
        "trashed": file.get("trashed", False),
    }


async def get_json(c: httpx.AsyncClient, path: str, params: dict | None = None) -> Any:
    response = await c.get(BASE + path, params=params)
    response.raise_for_status()
    return response.json()


def error(exc: Exception) -> dict:
    if isinstance(exc, ValueError):
        return {"error": str(exc)}
    if isinstance(exc, httpx.HTTPStatusError):
        return {
            "error": f"Google Drive request failed (HTTP {exc.response.status_code})."
        }
    return {"error": "Google Drive request failed."}


def escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace("'", "\\'")


def list_params(q: str, page_size: int = 1000, page_token: str | None = None):
    return {
        "q": q,
        "pageSize": page_size,
        "pageToken": page_token,
        "fields": f"nextPageToken,files({FIELDS})",
        "includeItemsFromAllDrives": "true",
        "supportsAllDrives": "true",
    }


@mcp.tool(name="listGdrive")
async def list_gdrive(
    ctx: Context,
    folderId: NonEmpty,
    recursive: bool = False,
    limit: Limit = 100,
    startAfter: str | None = None,
) -> dict:
    """Google Driveフォルダのファイルを一覧します。"""
    try:
        files, pending, visited = [], [(folderId, "")], set()
        async with client(ctx) as c:
            while pending:
                folder_id, prefix = pending.pop(0)
                if folder_id in visited:
                    continue
                visited.add(folder_id)
                page = None
                while True:
                    response = await get_json(
                        c,
                        "/files",
                        list_params(
                            f"'{escape(folder_id)}' in parents and trashed = false",
                            page_token=page,
                        ),
                    )
                    for f in response.get("files", []):
                        if not f.get("id") or not f.get("name"):
                            continue
                        path = f"{prefix}/{f['name']}" if prefix else f["name"]
                        files.append({"path": path, **serialize(f)})
                        if recursive and f.get("mimeType") == FOLDER:
                            pending.append((f["id"], path))
                    page = response.get("nextPageToken")
                    if not page:
                        break
        files.sort(key=lambda f: f["path"])
        return {
            "files": [f for f in files if not startAfter or f["path"] > startAfter][
                :limit
            ]
        }
    except (ValueError, httpx.HTTPError) as exc:
        return error(exc)


@mcp.tool(name="listSharedGdrive")
async def list_shared_gdrive(
    ctx: Context, limit: Limit = 100, startAfter: str | None = None
) -> dict:
    """自分に共有されたGoogle Driveファイルを一覧します。"""
    try:
        files, page = [], None
        async with client(ctx) as c:
            while True:
                response = await get_json(
                    c,
                    "/files",
                    {
                        **list_params(
                            "sharedWithMe = true and trashed = false", page_token=page
                        ),
                        "orderBy": "name",
                    },
                )
                files.extend(
                    {"path": f["name"], **serialize(f)}
                    for f in response.get("files", [])
                    if f.get("id")
                    and f.get("name")
                    and (not startAfter or f["name"] > startAfter)
                )
                page = response.get("nextPageToken")
                if not page or len(files) >= limit:
                    break
        return {"files": sorted(files, key=lambda f: f["path"])[:limit]}
    except (ValueError, httpx.HTTPError) as exc:
        return error(exc)


@mcp.tool(name="searchGdrive")
async def search_gdrive(
    ctx: Context, q: NonEmpty, limit: Limit = 100, pageToken: str | None = None
) -> dict:
    """Google Driveの検索式でファイルを検索します。"""
    try:
        async with client(ctx) as c:
            result = await get_json(
                c,
                "/files",
                {**list_params(q, limit, pageToken), "corpora": "allDrives"},
            )
        return {
            "files": [
                {"path": f["name"], **serialize(f)}
                for f in result.get("files", [])
                if f.get("id") and f.get("name")
            ],
            "nextPageToken": result.get("nextPageToken"),
        }
    except (ValueError, httpx.HTTPError) as exc:
        return error(exc)


async def get_metadata(c: httpx.AsyncClient, file_id: str):
    return await get_json(
        c, f"/files/{encode(file_id)}", {"fields": FIELDS, "supportsAllDrives": "true"}
    )


@mcp.tool(name="getGdriveFileMetadata")
async def get_gdrive_file_metadata(ctx: Context, fileOrFolderId: NonEmpty) -> dict:
    """Google Driveファイルのメタデータを取得します。"""
    try:
        async with client(ctx) as c:
            return serialize(await get_metadata(c, fileOrFolderId))
    except (ValueError, httpx.HTTPError) as exc:
        return error(exc)


@mcp.tool(name="gdriveFileExists")
async def gdrive_file_exists(ctx: Context, fileOrFolderId: NonEmpty) -> dict:
    """Google Driveファイルの存在を確認します。"""
    try:
        async with client(ctx) as c:
            await get_metadata(c, fileOrFolderId)
        return {"fileOrFolderId": fileOrFolderId, "exists": True}
    except httpx.HTTPStatusError as exc:
        return (
            {"fileOrFolderId": fileOrFolderId, "exists": False}
            if exc.response.status_code == 404
            else error(exc)
        )
    except (ValueError, httpx.HTTPError) as exc:
        return error(exc)


def export_priority(mime: str) -> int:
    if mime == "text/markdown":
        return 0
    if mime.startswith(
        (
            "application/vnd.openxmlformats-officedocument.",
            "application/vnd.ms-",
            "application/vnd.oasis.opendocument.",
        )
    ) or mime in ("application/msword", "application/rtf"):
        return 1
    if mime.startswith("text/"):
        return 2
    if mime.startswith("image/"):
        return 3
    if mime == "application/pdf":
        return 4
    return 5


@mcp.tool(name="getGdriveFileHandle", structured_output=True)
async def get_gdrive_file_handle(ctx: Context, fileId: NonEmpty) -> dict[str, Any]:
    """ファイルを取得し、解析やチャット添付に使えるハンドルを作ります。最大10 MiB。"""
    try:
        async with client(ctx) as c:
            meta = await get_metadata(c, fileId)
            mime = meta.get("mimeType")
            if not mime or mime == FOLDER:
                return {"error": "The selected item is not a file."}
            name = meta.get("name") or fileId
            if mime.startswith(
                ("application/vnd.google-apps.", "application/vnd.google-gemini.")
            ):
                formats = (
                    (await get_json(c, "/about", {"fields": "exportFormats"}))
                    .get("exportFormats", {})
                    .get(mime, [])
                )
                if not formats:
                    return {
                        "error": "No export format is available for this Google Workspace file."
                    }
                mime = min(formats, key=export_priority)
                ext = mimetypes.guess_extension(mime) or {
                    "text/markdown": ".md",
                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
                }.get(mime, "")
                name = os.path.splitext(name)[0] + ext
                path, params = f"/files/{encode(fileId)}/export", {"mimeType": mime}
            else:
                path, params = f"/files/{encode(fileId)}", {
                    "alt": "media",
                    "supportsAllDrives": "true",
                }
            chunks, size = [], 0
            async with c.stream("GET", BASE + path, params=params) as response:
                response.raise_for_status()
                async for chunk in response.aiter_bytes():
                    size += len(chunk)
                    if size > MAX_FILE_BYTES:
                        return {"error": "File exceeds 10 MiB."}
                    chunks.append(chunk)
        return {
            **serialize(meta),
            "bot_manager/file": {
                "filename": name,
                "mimeType": mime,
                "url": file_store.add(b"".join(chunks)),
            },
        }
    except (ValueError, httpx.HTTPError) as exc:
        return error(exc)


if __name__ == "__main__":
    run_file_server(mcp, 8004)
