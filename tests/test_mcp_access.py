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


def test_add_user_records_created_at_in_utc():
    """Like the other writers of a user document, not in naive local time."""
    from datetime import datetime, timedelta
    from unittest.mock import MagicMock

    from mcp_service.tools import users

    found_none = MagicMock(status_code=200)
    found_none.json.return_value = dict(docs=[])
    with (
        caller(ADMIN),
        patch.object(users, "db_request", return_value=found_none),
        patch.object(users, "store_doc", return_value="u1") as store,
    ):
        result = users.add_user("new@example.com", "x" * 12)

    assert result["status"] == "success"
    created_at = datetime.fromisoformat(store.call_args.args[1]["created_at"])
    assert created_at.utcoffset() == timedelta(0)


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


# --- Agent configurations: the owner, as /api/agents --------------------------


def _configs():
    mine = {"_id": "mine", "_rev": "1-a", "owner_user_id": "user-1", "name": "Mine"}
    theirs = {"_id": "theirs", "_rev": "1-a", "owner_user_id": "user-2", "name": "No"}
    return {"mine": mine, "theirs": theirs}


@pytest.fixture
def configs():
    from mcp_service.tools import agent_configs

    docs = _configs()
    with (
        patch.object(
            agent_configs, "fetch_from_couchdb", side_effect=lambda db, i: docs.get(i)
        ),
        patch.object(agent_configs, "query_couchdb", return_value=[]) as query,
        patch.object(agent_configs, "update_couchdb_doc", return_value=True),
        patch.object(agent_configs, "delete_from_couchdb", return_value=True),
    ):
        yield agent_configs, query


@pytest.mark.parametrize("tool", ["get_agent_config", "delete_agent_config"])
def test_a_user_reaches_only_their_own_agent_config(configs, tool):
    agent_configs, _ = configs
    with caller(USER):
        assert getattr(agent_configs, tool)("mine")["status"] == "success"
        assert getattr(agent_configs, tool)("theirs")["status"] == "error"
    with caller(ADMIN):
        assert getattr(agent_configs, tool)("theirs")["status"] == "success"


def test_a_user_lists_only_their_own_agent_configs(configs):
    agent_configs, query = configs
    with caller(USER):
        agent_configs.list_agent_configs()
        assert query.call_args.kwargs["selector"] == {"owner_user_id": "user-1"}
        refused = agent_configs.list_agent_configs(owner_user_id="user-2")
    assert refused["error_code"] == "PERMISSION_DENIED"
    with caller(ADMIN):
        agent_configs.list_agent_configs()
    assert query.call_args.kwargs["selector"] == {"_id": {"$gt": None}}


def test_a_user_cannot_make_or_give_an_agent_config_to_another(configs):
    agent_configs, _ = configs
    args = {
        "name": "A",
        "trigger_type": "on_new_article",
        "target_db": "articles",
        "logic_module": "tasks.agent_logic.create_event_from_articles",
    }
    other = "22222222-2222-4222-8222-222222222222"
    with caller(USER):
        made = agent_configs.add_agent_config(owner_user_id=other, **args)
        moved = agent_configs.update_agent_config("mine", owner_user_id=other)
        updated_theirs = agent_configs.update_agent_config("theirs", name="B")
    assert made["error_code"] == "PERMISSION_DENIED"
    assert moved["error_code"] == "PERMISSION_DENIED"
    assert updated_theirs["status"] == "error"


# --- add_feed: a failed duplicate check is not "no feed" -----------------------


def test_add_feed_does_not_register_when_the_check_fails():
    from unittest.mock import MagicMock

    from mcp_service.tools import feeds

    with (
        patch.object(feeds, "get_doc", return_value=None),
        patch.object(feeds, "db_request", return_value=MagicMock(status_code=503)),
        patch.object(feeds, "store_doc") as store,
    ):
        result = feeds.add_feed("https://x.example/rss", "X")

    assert result["retryable"] is True, result
    store.assert_not_called()


def test_a_user_that_is_not_there_is_not_found_not_an_internal_error():
    from unittest.mock import patch

    from mcp_service.tools import users

    missing = (False, users.DOCUMENT_NOT_FOUND)
    with (
        patch("mcp_service.tools.users.delete_doc", return_value=missing),
        patch("mcp_service.tools.users.update_doc", return_value=(None, missing[1])),
    ):
        deleted = users.delete_user("nobody")
        updated = users.update_user_role("nobody", "admin")

    for answer in (deleted, updated):
        assert answer["status"] == "error"
        assert answer["error_code"] == "RESOURCE_NOT_FOUND"


def test_a_failed_write_of_a_user_stays_an_internal_error():
    from unittest.mock import patch

    from mcp_service.tools import users

    with patch("mcp_service.tools.users.delete_doc", return_value=(False, "boom")):
        answer = users.delete_user("u1")

    assert answer["error_code"] != "RESOURCE_NOT_FOUND"
