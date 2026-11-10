"""Read per-call context and upstream credentials at the MCP boundary.

Keep the transport-specific lookup here so individual tools do not need to know
how credentials are delivered. Never log the returned values.
"""

from typing import Any

from mcp.server.mcpserver import Context


def get_tool_context(ctx: Context) -> Any:
    return (ctx.request_context.meta or {}).get("bot_manager/context")


def get_oauth_access_token(ctx: Context) -> str | None:
    oauth = (ctx.request_context.meta or {}).get("bot_manager/oauth")
    token = oauth.get("accessToken") if isinstance(oauth, dict) else None
    return token.strip() if isinstance(token, str) and token.strip() else None


def require_oauth_access_token(ctx: Context, message: str) -> str:
    token = get_oauth_access_token(ctx)
    if token is None:
        raise ValueError(message)
    return token
