"""The authenticated caller of the current MCP request, and what it may use (#399).

``AuthMiddleware`` verifies the ``Authorization`` header and stores the token's
payload here for the rest of the request. On the SSE transport the tools run in
the task of the ``GET /sse`` request that opened the session, so the caller is
the one who opened the session; sync tools run in worker threads, which
inherit the context.

When no caller is set, the call comes from inside the server process: the agent
orchestrator's in-process client. Those calls are trusted, because an agent's
userspace is checked when the agent is created (``POST /api/agents``).

The rule is the REST API's (``can_access_userspace``): everyone may use the
deployment's userspace, another userspace only its owner and admins.
"""

from contextvars import ContextVar, Token
from typing import Any

from api.userspace_ops import can_access_userspace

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


def caller_may_use(userspace: str) -> bool:
    """Whether the current caller may read or change data of ``userspace``."""
    caller = current_caller()
    if caller is None:
        return True
    return can_access_userspace(userspace, caller.get("sub"), caller.get("role"))
