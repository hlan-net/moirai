"""Who may use the MCP tools (#399, #438).

Moirai is one shared space: no tool takes a userspace, any authenticated
caller may use the tools, and those that act on the deployment (the users)
need an admin. Calls from inside the server process (agents) have no caller
and are not restricted.
"""

from __future__ import annotations

import asyncio
import os
import socket
import threading
import time
from contextlib import contextmanager
from typing import Any
from unittest.mock import patch

os.environ.setdefault("ADMIN_PASSWORD", "test-password")

import pytest  # noqa: E402

from mcp_service.caller import (  # noqa: E402
    current_caller,
    reset_caller,
    set_caller,
)

USER = {"sub": "user-1", "role": "user"}
ADMIN = {"sub": "admin-1", "role": "admin"}


@contextmanager
def caller(payload: dict | None):
    token = set_caller(payload)
    try:
        yield
    finally:
        reset_caller(token)


@contextmanager
def no_backend_calls():
    """Record every HTTP request and Redis command instead of sending it."""
    calls: list[str] = []

    def http(_adapter, request, *args, **kwargs):
        calls.append(f"HTTP {request.method} {request.url}")
        raise ConnectionError("no backend in this test")

    def redis_cmd(_client, *args, **kwargs):
        calls.append(f"Redis {args[:1]}")
        raise ConnectionError("no backend in this test")

    with (
        patch("requests.adapters.HTTPAdapter.send", http),
        patch("redis.Redis.execute_command", redis_cmd),
    ):
        yield calls


# --- Every tool -------------------------------------------------------------


def test_no_tool_takes_a_userspace():
    from mcp_service import main  # noqa: F401  (imports the tool modules)
    from mcp_service.tools import feeds

    tools = asyncio.run(feeds.mcp.list_tools())
    assert len(tools) > 20
    with_userspace = [
        t.name for t in tools if "userspace" in t.input_schema.get("properties", {})
    ]
    assert with_userspace == []


def test_a_userspace_sent_by_an_older_client_is_ignored():
    """The SDK drops an argument a tool does not take: no error, no effect."""
    from mcp_service.local_client import InProcessMCPClient
    from mcp_service.tools import feeds

    client = InProcessMCPClient(feeds.mcp)
    with (
        caller(USER),
        patch("mcp_service.tools.issues._get_issue", return_value=None),
    ):
        result = client.call_tool(
            "read_issue",
            issue_id="i1",
            userspace="33333333-3333-4333-8333-333333333333",
        )

    assert result["error_code"] == "ISSUE_NOT_FOUND", result


@pytest.mark.parametrize(
    "name, args",
    [
        ("list_users", {}),
        ("add_user", {"email": "a@b.c", "password": "x" * 12, "role": "admin"}),
        ("delete_user", {"user_id": "u"}),
        ("update_user_role", {"user_id": "u", "role": "admin"}),
    ],
)
def test_deployment_wide_tools_need_an_admin(name, args):
    from mcp_service.local_client import InProcessMCPClient
    from mcp_service.tools import feeds

    client = InProcessMCPClient(feeds.mcp)
    with no_backend_calls() as calls, caller(USER):
        refused = client.call_tool(name, **args)
    assert refused["status"] == "error"
    assert refused["error_code"] == "PERMISSION_DENIED"
    assert calls == []

    with no_backend_calls(), caller(ADMIN):
        allowed = client.call_tool(name, **args)
    assert "PERMISSION_DENIED" not in str(allowed)


# --- The caller reaches the tool over SSE -------------------------------------


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_the_caller_of_the_sse_session_reaches_a_sync_tool():
    """AuthMiddleware -> SDK SSE transport -> worker thread of a sync tool."""
    import uvicorn
    from mcp import ClientSession
    from mcp.client.sse import sse_client
    from mcp.server.mcpserver import MCPServer

    import jwt

    from api.auth_utils import JWT_ALGORITHM, JWT_SECRET_KEY
    from mcp_service.main import AuthMiddleware

    server = MCPServer("probe")

    @server.tool()
    def whoami() -> dict:
        return dict(current_caller() or {"sub": None})

    app = server.sse_app()
    app.add_middleware(AuthMiddleware)
    port = _free_port()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    web = uvicorn.Server(config)
    thread = threading.Thread(target=web.run, daemon=True)
    thread.start()
    try:
        deadline = time.time() + 10
        while not web.started and time.time() < deadline:
            time.sleep(0.05)
        assert web.started

        token = jwt.encode(
            {"sub": "user-1", "role": "user", "exp": int(time.time()) + 60},
            JWT_SECRET_KEY,
            algorithm=JWT_ALGORITHM,
        )

        async def call() -> Any:
            headers = {"Host": f"localhost:{port}", "Authorization": f"Bearer {token}"}
            async with sse_client(f"http://127.0.0.1:{port}/sse", headers=headers) as (
                read,
                write,
            ):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    return await session.call_tool("whoami", {})

        result = asyncio.run(call())
    finally:
        web.should_exit = True
        thread.join(timeout=10)

    text = result.content[0].text
    assert '"sub":"user-1"' in text.replace(" ", "")
