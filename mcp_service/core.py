import functools
import inspect
import os
from mcp.server.mcpserver import MCPServer

from mcp_service.caller import caller_is_admin
from mcp_service.responses import MCPErrorCode, NextAction, error

# Initialize the MCP server (mcp 2.x renamed FastMCP to MCPServer)
mcp = MCPServer("Moirai MCP Server", dependencies=["requests", "feedparser"])

# Auth Configuration
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD")
if not ADMIN_PASSWORD:
    raise RuntimeError("ADMIN_PASSWORD environment variable must be set for MCP server")


# Said first in the description of a tool outside the stable 1.0 interface
# (#425), so a client and the model reading the tool list both see it.
EXPERIMENTAL_NOTE = (
    "Experimental: not part of the stable 1.0 interface; it may change or be "
    "removed in any release."
)


def experimental_tool(name: str | None = None, description: str | None = None):
    """Register an MCP tool whose description starts with EXPERIMENTAL_NOTE."""

    def decorator(func):
        text = description or inspect.getdoc(func) or ""
        return mcp.tool(name=name, description=f"{EXPERIMENTAL_NOTE}\n\n{text}")(func)

    return decorator


def admin_required(func):
    """Refuse a tool to an MCP caller who is not an admin (#399).

    For the tools that act on the whole deployment: the users. Calls from
    inside the server process (no caller) are allowed.
    """

    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        if not caller_is_admin():
            return error(
                MCPErrorCode.PERMISSION_DENIED,
                "Admin privilege required",
                next_action=NextAction.ESCALATE,
            ).to_dict()
        return func(*args, **kwargs)

    return wrapper
