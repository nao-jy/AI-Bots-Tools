"""SearXNG-backed MCP search server."""

import os
from typing import Annotated

import httpx
from mcp.server import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import Field

SEARXNG_URL = os.environ.get("SEARXNG_URL", "http://localhost:8080").rstrip("/")
ALLOWED_ORIGIN = os.environ.get("MCP_ALLOWED_ORIGIN", "http://localhost:8080")

mcp = MCPServer("web-search")


@mcp.tool()
async def search_web(
    query: Annotated[str, Field(min_length=1, max_length=1000, description="Search query")],
    limit: Annotated[int, Field(ge=1, le=20, description="Maximum results to return")] = 10,
    language: Annotated[str, Field(max_length=20, description="SearXNG language code")] = "all",
) -> dict:
    """Search the web using SearXNG and return titles, URLs and snippets."""
    async with httpx.AsyncClient(timeout=30.0) as client:
        response = await client.get(
            f"{SEARXNG_URL}/search",
            params={"q": query, "format": "json", "language": language},
        )
        response.raise_for_status()
        data = response.json()
    return {
        "query": query,
        "results": [
            {"title": item.get("title", ""), "url": item.get("url", ""), "content": item.get("content", "")}
            for item in data.get("results", [])[:limit]
        ],
        "unresponsive_engines": data.get("unresponsive_engines", []),
    }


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
