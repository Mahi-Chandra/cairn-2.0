"""MCP server package exposing memory tools over Streamable HTTP with Bearer auth."""

from app.mcp_server.auth import (
    MCPBearerAuthMiddleware,
    authenticate_mcp_headers,
    mcp_tool_session,
    resolve_authorization_header,
)
from app.mcp_server.server import (
    MEMORY_DATA_HEADER,
    create_mcp_http_app,
    create_mcp_server,
    format_add_memory_result,
    format_profile_result,
    format_search_results,
)

__all__ = [
    "MEMORY_DATA_HEADER",
    "MCPBearerAuthMiddleware",
    "authenticate_mcp_headers",
    "create_mcp_http_app",
    "create_mcp_server",
    "format_add_memory_result",
    "format_profile_result",
    "format_search_results",
    "mcp_tool_session",
    "resolve_authorization_header",
]
