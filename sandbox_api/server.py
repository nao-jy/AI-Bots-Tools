"""Versioned Sandbox API. The provider implementation runs in this service."""
import asyncio
import hmac
import json
import logging
import os
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route, WebSocketRoute
from starlette.websockets import WebSocket, WebSocketDisconnect

from opensandbox_provider import OpenSandboxProvider

logger = logging.getLogger(__name__)
SESSION_TTL = 60 * 60
MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_JSON_BYTES = 1024 * 1024


@dataclass
class Session:
    sandbox: Any
    last_used: float


def create_app(*, providers=None, token: str | None = None, now=time.monotonic) -> Starlette:
    if not token:
        raise ValueError("SANDBOX_API_TOKEN is required")
    available = providers if providers is not None else [OpenSandboxProvider()]
    sessions: dict[str, Session] = {}
    terminals: set[asyncio.Task] = set()
    terminal_cleanups: set[asyncio.Task] = set()

    def authorized(header: str | None) -> bool:
        if not header or not header.startswith("Bearer "):
            return False
        return hmac.compare_digest(header[7:].encode(), token.encode())

    async def provider(name: str):
        for item in available:
            if item.name == name and await item.is_available():
                return item
        raise ValueError("Unsupported sandbox provider")

    def check_options(body: Any) -> None:
        if not isinstance(body, dict) or not isinstance(body.get("provider"), str):
            raise ValueError("Invalid sandbox options")
        envs, domains = body.get("envs"), body.get("allowedDomains")
        if not isinstance(envs, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in envs.items()):
            raise ValueError("Invalid sandbox options")
        if not isinstance(domains, list) or not all(isinstance(x, str) for x in domains):
            raise ValueError("Invalid sandbox options")

    async def body_bytes(request: Request, limit: int) -> bytes:
        chunks, total = [], 0
        async for chunk in request.stream():
            total += len(chunk)
            if total > limit:
                raise OverflowError("Request body too large")
            chunks.append(chunk)
        return b"".join(chunks)

    async def json_body(request: Request) -> dict:
        value = json.loads(await body_bytes(request, MAX_JSON_BYTES))
        if not isinstance(value, dict):
            raise ValueError("Expected object")
        return value

    async def expire_sessions() -> None:
        cutoff = now() - SESSION_TTL
        expired = [key for key, session in sessions.items() if session.last_used < cutoff]
        for key in expired:
            item = sessions.pop(key, None)
            if item:
                await item.sandbox.close()

    async def session_for(id_: str) -> Session:
        await expire_sessions()
        item = sessions.get(id_)
        if item is None:
            raise ValueError("Sandbox session not found or expired")
        item.last_used = now()
        return item

    async def list_providers(request: Request) -> Response:
        return JSONResponse({"providers": [p.name for p in available if await p.is_available()]})

    async def open_session(request: Request) -> Response:
        data = await json_body(request)
        check_options(data)
        instance_id, commands = data.get("instanceId"), data.get("initCommands")
        if (instance_id is not None and not isinstance(instance_id, str)) or not isinstance(commands, list) or not all(isinstance(x, str) for x in commands):
            raise ValueError("Invalid sandbox session")
        backend = await provider(data["provider"])
        sandbox, created = await backend.open(instance_id, data["envs"], data["allowedDomains"], commands)
        if await request.is_disconnected():
            try:
                if created:
                    await backend.destroy(created)
            finally:
                await sandbox.close()
            return Response(status_code=499)
        try:
            await expire_sessions()
            session_id = str(uuid4())
            sessions[session_id] = Session(sandbox, now())
            return JSONResponse({"sessionId": session_id, "createdInstanceId": created}, status_code=201)
        except BaseException:
            try:
                if created:
                    await backend.destroy(created)
            finally:
                await sandbox.close()
            raise

    async def release_session(request: Request) -> Response:
        item = sessions.pop(request.path_params["session_id"], None)
        if item:
            await item.sandbox.close()
        return Response(status_code=204)

    async def run_command(request: Request) -> Response:
        data = await json_body(request)
        if not isinstance(data.get("command"), str):
            raise ValueError("Invalid command")
        item = await session_for(request.path_params["session_id"])
        return JSONResponse(await item.sandbox.execute(data["command"]))

    async def get_file(request: Request) -> Response:
        path = request.query_params.get("path")
        if not path:
            raise ValueError("Invalid path")
        item = await session_for(request.path_params["session_id"])
        return StreamingResponse(item.sandbox.read_file(path), media_type="application/octet-stream")

    async def put_file(request: Request) -> Response:
        path = request.query_params.get("path")
        if not path or request.headers.get("content-type", "").split(";")[0].lower() != "application/octet-stream":
            raise ValueError("Invalid file")
        data = await body_bytes(request, MAX_FILE_BYTES)
        item = await session_for(request.path_params["session_id"])
        await item.sandbox.write_file(path, data)
        return Response(status_code=204)

    async def run_open_network(request: Request) -> Response:
        data = await json_body(request)
        check_options(data)
        if not isinstance(data.get("command"), str):
            raise ValueError("Invalid command")
        backend = await provider(data["provider"])
        return JSONResponse(await backend.open_network_command(request.path_params["instance_id"], data["envs"], data["allowedDomains"], data["command"]))

    async def destroy_instance(request: Request) -> Response:
        data = await json_body(request)
        if not isinstance(data.get("provider"), str):
            raise ValueError("Invalid provider")
        await (await provider(data["provider"])).destroy(request.path_params["instance_id"])
        return Response(status_code=204)

    async def terminal_socket(websocket: WebSocket) -> None:
        if not authorized(websocket.headers.get("authorization")):
            await websocket.close(code=1008)
            return
        task = asyncio.current_task()
        if task:
            terminals.add(task)
        terminal = None
        output_task = None
        close_task = None

        async def close_terminal() -> None:
            nonlocal close_task
            if terminal is not None:
                if close_task is None:
                    close_task = asyncio.create_task(terminal.close())
                    terminal_cleanups.add(close_task)
                    close_task.add_done_callback(terminal_cleanups.discard)
                await asyncio.shield(close_task)

        async def send_output() -> None:
            try:
                async for event in terminal.receive():
                    if event["type"] == "data":
                        await websocket.send_bytes(event["data"])
                    elif event["type"] == "exit":
                        await websocket.send_json({"type": "exit", "exitCode": event.get("exitCode")})
                        await websocket.close()
                        return
                await websocket.send_json({"type": "exit", "exitCode": None})
                await websocket.close()
            except (WebSocketDisconnect, RuntimeError):
                return
            except Exception:
                logger.warning("Sandbox terminal output failed")
                try:
                    await websocket.close(code=1011)
                except RuntimeError:
                    pass

        try:
            await websocket.accept()
            data = await asyncio.wait_for(websocket.receive_json(), timeout=15)
            if not isinstance(data, dict) or data.get("type") != "open":
                raise ValueError("Invalid terminal initialization")
            check_options(data)
            size = data.get("size")
            if not isinstance(data.get("instanceId"), str) or not isinstance(size, dict) or not all(type(size.get(key)) is int and 1 <= size[key] <= 1000 for key in ("cols", "rows")):
                raise ValueError("Invalid terminal options")
            backend = await provider(data["provider"])
            terminal = await backend.terminal(data["instanceId"], data["envs"], data["allowedDomains"], size)
            await websocket.send_json({"type": "ready"})
            output_task = asyncio.create_task(send_output())
            while True:
                data = await websocket.receive_json()
                if not isinstance(data, dict):
                    raise ValueError("Invalid terminal message")
                if data.get("type") == "input" and isinstance(data.get("data"), str):
                    await terminal.send_input(data["data"])
                elif data.get("type") == "resize" and all(type(data.get(key)) is int and 1 <= data[key] <= 1000 for key in ("cols", "rows")):
                    await terminal.resize(data["cols"], data["rows"])
                elif data.get("type") == "close":
                    if output_task:
                        output_task.cancel()
                        await asyncio.gather(output_task, return_exceptions=True)
                        output_task = None
                    await close_terminal()
                    await websocket.send_json({"type": "closed"})
                    await websocket.close()
                    return
                else:
                    raise ValueError("Invalid terminal message")
        except WebSocketDisconnect:
            pass
        except Exception:
            try:
                await websocket.send_json({"type": "error", "message": "Terminal operation failed"})
                await websocket.close(code=1011)
            except (RuntimeError, WebSocketDisconnect):
                pass
        finally:
            async def finish() -> None:
                if output_task:
                    output_task.cancel()
                    await asyncio.gather(output_task, return_exceptions=True)
                try:
                    await close_terminal()
                except Exception:
                    logger.error("Failed to close sandbox terminal and restore its network policy")

            cleanup = asyncio.create_task(finish())
            terminal_cleanups.add(cleanup)
            cleanup.add_done_callback(terminal_cleanups.discard)
            try:
                await asyncio.shield(cleanup)
            finally:
                if task:
                    terminals.discard(task)

    @asynccontextmanager
    async def lifespan(app):
        yield
        # Uvicorn closes active websockets before ASGI shutdown. Wait for their
        # cleanup and close SDK clients without terminating persistent instances.
        if terminals:
            await asyncio.gather(*list(terminals), return_exceptions=True)
        if terminal_cleanups:
            await asyncio.gather(*list(terminal_cleanups), return_exceptions=True)
        for item in list(sessions.values()):
            await item.sandbox.close()
        sessions.clear()

    routes = [
        Route("/v1/providers", list_providers, methods=["GET"]),
        Route("/v1/sessions", open_session, methods=["POST"]),
        Route("/v1/sessions/{session_id}", release_session, methods=["DELETE"]),
        Route("/v1/sessions/{session_id}/commands", run_command, methods=["POST"]),
        Route("/v1/sessions/{session_id}/file", get_file, methods=["GET"]),
        Route("/v1/sessions/{session_id}/file", put_file, methods=["PUT"]),
        Route("/v1/instances/{instance_id}/commands/open-network", run_open_network, methods=["POST"]),
        Route("/v1/instances/{instance_id}", destroy_instance, methods=["DELETE"]),
        WebSocketRoute("/v1/terminals", terminal_socket),
    ]
    app = Starlette(routes=routes, lifespan=lifespan)

    async def auth_and_errors(request, call_next):
        if not authorized(request.headers.get("authorization")):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        try:
            return await call_next(request)
        except OverflowError:
            return JSONResponse({"error": "Sandbox API operation failed"}, status_code=413)
        except Exception:
            logger.warning("Sandbox API operation failed")
            return JSONResponse({"error": "Sandbox API operation failed"}, status_code=400)

    app.add_middleware(BaseHTTPMiddleware, dispatch=auth_and_errors)
    return app


if __name__ == "__main__":
    uvicorn.run(create_app(token=os.environ.get("SANDBOX_API_TOKEN")), host="0.0.0.0", port=int(os.environ.get("SANDBOX_API_PORT", "8090")), timeout_graceful_shutdown=40, ws_max_size=MAX_JSON_BYTES, access_log=False)
