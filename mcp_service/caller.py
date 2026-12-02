"""The authenticated caller of the current MCP request (#399).

``AuthMiddleware`` verifies the ``Authorization`` header and stores the token's
payload here for the rest of the request. On the SSE transport the tools run in
the task of the ``GET /sse`` request that opened the session, so the caller is
the one who opened the session; sync tools run in worker threads, which
inherit the context.

When no caller is set, the call comes from inside the server process: the agent
orchestrator's in-process client. Those calls are trusted.

Moirai is one shared space (#438): any authenticated caller may use the tools,
and those that act on the deployment (``admin_required``) need an admin.
"""

from contextvars import ContextVar, Token
from typing import Any

_caller: ContextVar[dict[str, Any] | None] = ContextVar("mcp_caller", default=None)


def set_caller(payload: dict[str, Any] | None) -> Token:
    """Make ``payload`` (a verified token payload) the caller of this context."""
    return _caller.set(payload)


def reset_caller(token: Token) -> None:
    _caller.reset(token)


def current_caller() -> dict[str, Any] | None:
    """The verified token payload of the caller, or None inside the process."""
    return _caller.get()


def caller_is_admin() -> bool:
    caller = current_caller()
    return caller is None or caller.get("role") == "admin"
