import functools
import inspect
import os
import uuid
from mcp.server.mcpserver import MCPServer

from api.userspace_ops import get_default_userspace
from mcp_service.caller import caller_is_admin, caller_may_use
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

    For the tools that act on the whole deployment rather than on a userspace:
    the users and the migration of agent configurations. Calls from inside the
    server process (no caller) are allowed.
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


def resolve_userspace(userspace: str | None) -> str:
    """Return the given userspace, or the deployment's default when it is empty.

    A UUID is returned in its canonical form (lower case, with hyphens), so the
    access check, the selectors and the stored documents all see the same
    value however the caller wrote it (#399). Anything else is returned as
    given for ``validate_userspace`` to refuse.
    """
    if not userspace:
        return get_default_userspace() or ""
    try:
        return str(uuid.UUID(userspace))
    except ValueError:
        return userspace


def validate_userspace(userspace_guid: str) -> tuple[bool, str]:
    """Check that the userspace is a UUID and that the caller may use it (#399)."""
    if not userspace_guid:
        return False, (
            "Error: 'userspace' was not given and no default is configured "
            "(set DEFAULT_USERSPACE)."
        )
    try:
        uuid.UUID(userspace_guid)
    except ValueError:
        return False, "Error: 'userspace' must be a valid GUID/UUID."
    if not caller_may_use(userspace_guid):
        return False, f"Error: the caller may not use userspace {userspace_guid}."
    return True, ""
