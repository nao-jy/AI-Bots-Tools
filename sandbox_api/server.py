"""Versioned Sandbox API. The provider implementation runs in this service."""

import asyncio
import hmac
import json
import logging
import os
from contextlib import asynccontextmanager
from typing import Any

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route, WebSocketRoute
from starlette.websockets import WebSocket, WebSocketDisconnect

from opensandbox_provider import OpenSandboxProvider

logger = logging.getLogger(__name__)
MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_JSON_BYTES = 1024 * 1024


def create_app(*, providers=None, token: str | None = None) -> Starlette:
    if not token:
        raise ValueError("SANDBOX_API_TOKEN is required")
    available = providers if providers is not None else [OpenSandboxProvider()]
    terminals: set[asyncio.Task] = set()
    terminal_cleanups: set[asyncio.Task] = set()
    locks: dict[tuple[str, str], tuple[asyncio.Lock, int]] = {}

    @asynccontextmanager
    async def instance_guard(provider_name: str, instance_id: str):
        key = (provider_name, instance_id)
        lock, count = locks.get(key, (asyncio.Lock(), 0))
        locks[key] = (lock, count + 1)
        try:
            async with lock:
                yield
        finally:
            _, count = locks[key]
            if count == 1:
                del locks[key]
            else:
                locks[key] = (lock, count - 1)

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
        if not isinstance(envs, dict) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in envs.items()
        ):
            raise ValueError("Invalid sandbox options")
        if not isinstance(domains, list) or not all(
            isinstance(x, str) for x in domains
        ):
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

    async def list_providers(request: Request) -> Response:
        return JSONResponse(
            {"providers": [p.name for p in available if await p.is_available()]}
        )

    async def create_instance(request: Request) -> Response:
        data = await json_body(request)
        check_options(data)
        commands = data.get("initCommands")
        if not isinstance(commands, list) or not all(
            isinstance(x, str) for x in commands
        ):
            raise ValueError("Invalid initialization commands")
        backend = await provider(data["provider"])
        instance_id = await backend.create(
            data["envs"], data["allowedDomains"], commands
        )
        if await request.is_disconnected():
            await backend.destroy(instance_id)
            return Response(status_code=499)
        return JSONResponse({"instanceId": instance_id}, status_code=201)

    async def configure_instance(request: Request) -> Response:
        data = await json_body(request)
        check_options(data)
        backend = await provider(data["provider"])
        async with instance_guard(data["provider"], request.path_params["instance_id"]):
            await backend.configure(
                request.path_params["instance_id"], data["allowedDomains"]
            )
        return Response(status_code=204)

    async def run_command(request: Request) -> Response:
        data = await json_body(request)
        check_options(data)
        if not isinstance(data.get("command"), str):
            raise ValueError("Invalid command")
        backend = await provider(data["provider"])
        async with instance_guard(data["provider"], request.path_params["instance_id"]):
            connection = await backend.connect(
                request.path_params["instance_id"], data["envs"]
            )
            try:
                return JSONResponse(await connection.execute(data["command"]))
            finally:
                await connection.close()

    async def get_file(request: Request) -> Response:
        path = request.query_params.get("path")
        provider_name = request.query_params.get("provider")
        if not path or not provider_name:
            raise ValueError("Invalid file")
        backend = await provider(provider_name)
        instance_id = request.path_params["instance_id"]

        async def stream():
            async with instance_guard(provider_name, instance_id):
                connection = await backend.connect(instance_id, {})
                try:
                    async for chunk in connection.read_file(path):
                        yield chunk
                finally:
                    await connection.close()

        return StreamingResponse(stream(), media_type="application/octet-stream")

    async def put_file(request: Request) -> Response:
        path = request.query_params.get("path")
        provider_name = request.query_params.get("provider")
        if (
            not path
            or not provider_name
            or request.headers.get("content-type", "").split(";")[0].lower()
            != "application/octet-stream"
        ):
            raise ValueError("Invalid file")
        data = await body_bytes(request, MAX_FILE_BYTES)
        backend = await provider(provider_name)
        async with instance_guard(provider_name, request.path_params["instance_id"]):
            connection = await backend.connect(request.path_params["instance_id"], {})
            try:
                await connection.write_file(path, data)
            finally:
                await connection.close()
        return Response(status_code=204)

    async def run_open_network(request: Request) -> Response:
        data = await json_body(request)
        check_options(data)
        if not isinstance(data.get("command"), str):
            raise ValueError("Invalid command")
        backend = await provider(data["provider"])
        async with instance_guard(data["provider"], request.path_params["instance_id"]):
            return JSONResponse(
                await backend.open_network_command(
                    request.path_params["instance_id"],
                    data["envs"],
                    data["allowedDomains"],
                    data["command"],
                )
            )

    async def destroy_instance(request: Request) -> Response:
        data = await json_body(request)
        if not isinstance(data.get("provider"), str):
            raise ValueError("Invalid provider")
        async with instance_guard(data["provider"], request.path_params["instance_id"]):
            await (await provider(data["provider"])).destroy(
                request.path_params["instance_id"]
            )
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
        guard = None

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
                        await websocket.send_json(
                            {"type": "exit", "exitCode": event.get("exitCode")}
                        )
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
            if (
                not isinstance(data.get("instanceId"), str)
                or not isinstance(size, dict)
                or not all(
                    type(size.get(key)) is int and 1 <= size[key] <= 1000
                    for key in ("cols", "rows")
                )
            ):
                raise ValueError("Invalid terminal options")
            backend = await provider(data["provider"])
            pending_guard = instance_guard(data["provider"], data["instanceId"])
            await pending_guard.__aenter__()
            guard = pending_guard
            terminal = await backend.terminal(
                data["instanceId"], data["envs"], data["allowedDomains"], size
            )
            await websocket.send_json({"type": "ready"})
            output_task = asyncio.create_task(send_output())
            while True:
                data = await websocket.receive_json()
                if not isinstance(data, dict):
                    raise ValueError("Invalid terminal message")
                if data.get("type") == "input" and isinstance(data.get("data"), str):
                    await terminal.send_input(data["data"])
                elif data.get("type") == "resize" and all(
                    type(data.get(key)) is int and 1 <= data[key] <= 1000
                    for key in ("cols", "rows")
                ):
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
                await websocket.send_json(
                    {"type": "error", "message": "Terminal operation failed"}
                )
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
                    logger.error(
                        "Failed to close sandbox terminal and restore its network policy"
                    )
                finally:
                    if guard:
                        await guard.__aexit__(None, None, None)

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

    routes = [
        Route("/v1/providers", list_providers, methods=["GET"]),
        Route("/v1/instances", create_instance, methods=["POST"]),
        Route(
            "/v1/instances/{instance_id}/configure",
            configure_instance,
            methods=["POST"],
        ),
        Route("/v1/instances/{instance_id}/commands", run_command, methods=["POST"]),
        Route("/v1/instances/{instance_id}/file", get_file, methods=["GET"]),
        Route("/v1/instances/{instance_id}/file", put_file, methods=["PUT"]),
        Route(
            "/v1/instances/{instance_id}/commands/open-network",
            run_open_network,
            methods=["POST"],
        ),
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
            return JSONResponse(
                {"error": "Sandbox API operation failed"}, status_code=413
            )
        except Exception:
            logger.warning("Sandbox API operation failed")
            return JSONResponse(
                {"error": "Sandbox API operation failed"}, status_code=400
            )

    app.add_middleware(BaseHTTPMiddleware, dispatch=auth_and_errors)
    return app


if __name__ == "__main__":
    uvicorn.run(
        create_app(token=os.environ.get("SANDBOX_API_TOKEN")),
        host="0.0.0.0",
        port=int(os.environ.get("SANDBOX_API_PORT", "8090")),
        timeout_graceful_shutdown=40,
        ws_max_size=MAX_JSON_BYTES,
        access_log=False,
    )
