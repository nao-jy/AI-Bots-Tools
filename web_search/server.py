"""SearXNG-backed MCP search server."""

import os
from typing import Annotated

import httpx
from mcp.server import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import Field
from starlette.responses import JSONResponse

SEARXNG_URL = os.environ.get("SEARXNG_URL", "http://localhost:8080").rstrip("/")
ALLOWED_ORIGIN = os.environ.get("MCP_ALLOWED_ORIGIN", "http://localhost:8081")

mcp = MCPServer("web-search")


@mcp.custom_route("/context-schema", methods=["GET"])
async def context_schema(request):
    return JSONResponse(
        {"type": "object", "properties": {}, "additionalProperties": False}
    )


@mcp.tool()
async def search_web(
    query: Annotated[str, Field(min_length=1, description="Search query")],
    maxResults: Annotated[
        int, Field(ge=1, le=10, description="Maximum results to return")
    ] = 5,
) -> dict:
    """Search the web using SearXNG and return titles, URLs and snippets."""
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.get(
                f"{SEARXNG_URL}/search", params={"q": query, "format": "json"}
            )
            response.raise_for_status()
            data = response.json()
        return {
            "results": [
                {
                    "title": item.get("title", ""),
                    "url": item.get("url", ""),
                    "snippet": item.get("content") or "",
                }
                for item in data.get("results", [])[:maxResults]
            ],
        }
    except httpx.HTTPStatusError as exc:
        return {"error": f"Web search failed (HTTP {exc.response.status_code})."}
    except (httpx.RequestError, ValueError) as exc:
        return {"error": str(exc)}


if __name__ == "__main__":
    mcp.run(
        transport="streamable-http",
        host="0.0.0.0",
        port=8001,
        streamable_http_path="/mcp",
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=["localhost:8001"],
            allowed_origins=[ALLOWED_ORIGIN],
        ),
    )
