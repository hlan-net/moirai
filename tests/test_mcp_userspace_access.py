"""MCP tools refuse a userspace the caller may not use (#399).

The rule is the REST API's (``can_access_userspace``): everyone may use the
deployment's userspace, another one only its owner and admins. Calls from
inside the server process (agents) have no caller and are not restricted.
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
    caller_may_use,
    current_caller,
    reset_caller,
    set_caller,
)

DEFAULT = "11111111-1111-4111-8111-111111111111"
OWNED = "22222222-2222-4222-8222-222222222222"
FOREIGN = "33333333-3333-4333-8333-333333333333"

USER = {"sub": "user-1", "role": "user"}
ADMIN = {"sub": "admin-1", "role": "admin"}


def _userspace_doc(userspace_id: str) -> dict | None:
    if userspace_id == OWNED:
        return {"_id": OWNED, "owner_user_id": "user-1"}
    if userspace_id == FOREIGN:
        return {"_id": FOREIGN, "owner_user_id": "someone-else"}
    return None


@pytest.fixture(autouse=True)
def userspaces():
    with (
        patch("api.userspace_ops.get_default_userspace", return_value=DEFAULT),
        patch("api.userspace_ops.get_userspace", side_effect=_userspace_doc),
    ):
        yield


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


# --- The rule ---------------------------------------------------------------


@pytest.mark.parametrize(
    "who, userspace, allowed",
    [
        (None, FOREIGN, True),  # inside the process: an agent
        (USER, DEFAULT, True),
        (USER, OWNED, True),
        (USER, FOREIGN, False),
        (ADMIN, FOREIGN, True),
        ({}, FOREIGN, False),  # a verified token without a subject
        ({"sub": FOREIGN, "role": "user"}, FOREIGN, True),  # a user's own id
    ],
)
def test_caller_may_use(who, userspace, allowed):
    with caller(who):
        assert caller_may_use(userspace) is allowed


def test_validate_userspace_refuses_a_foreign_userspace():
    from mcp_service.core import validate_userspace

    with caller(USER):
        assert validate_userspace(DEFAULT) == (True, "")
        valid, err = validate_userspace(FOREIGN)
    assert not valid
    assert "may not use" in err


# --- Every tool -------------------------------------------------------------


def _dummy(schema: dict) -> Any:
    if schema.get("enum"):
        return schema["enum"][0]
    kind = schema.get("type")
    if kind is None:
        options = [s for s in schema.get("anyOf", []) if s.get("type") != "null"]
        kind = options[0].get("type") if options else "string"
    return {"integer": 1, "number": 1, "boolean": False, "array": [], "object": {}}.get(
        kind, "x"
    )


def _tools_with_userspace() -> list[tuple[str, dict]]:
    from mcp_service import main  # noqa: F401  (imports the tool modules)
    from mcp_service.tools import feeds

    tools = asyncio.run(feeds.mcp.list_tools())
    found = []
    for tool in tools:
        props = tool.input_schema.get("properties", {})
        if "userspace" not in props:
            continue
        required = set(tool.input_schema.get("required", []))
        args = {k: _dummy(v) for k, v in props.items() if k in required}
        args["userspace"] = FOREIGN
        found.append((tool.name, args))
    return found


# Articles are one corpus shared by every userspace: these tools take a
# userspace for compatibility and ignore it.
SHARED_ARTICLE_TOOLS = {"search_articles", "get_recent_articles"}

TOOLS = [t for t in _tools_with_userspace() if t[0] not in SHARED_ARTICLE_TOOLS]


def test_the_tools_with_a_userspace_are_found():
    names = {name for name, _ in TOOLS}
    assert {"list_feeds", "create_issue", "search_issues"} <= names
    assert {"add_agent_config", "update_agent_config"} <= names


@pytest.mark.parametrize("name, args", TOOLS, ids=[n for n, _ in TOOLS])
def test_tool_refuses_a_foreign_userspace_before_touching_data(name, args):
    from mcp_service.local_client import InProcessMCPClient
    from mcp_service.tools import feeds

    client = InProcessMCPClient(feeds.mcp)
    with no_backend_calls() as calls, caller(USER):
        result = client.call_tool(name, **args)

    assert isinstance(result, dict) and result["status"] == "error", result
    assert "may not use" in result["message"], result
    assert calls == []


@pytest.mark.parametrize("name, args", TOOLS, ids=[n for n, _ in TOOLS])
def test_tool_lets_an_admin_use_any_userspace(name, args):
    from mcp_service.local_client import InProcessMCPClient
    from mcp_service.tools import feeds

    client = InProcessMCPClient(feeds.mcp)
    with no_backend_calls(), caller(ADMIN):
        result = client.call_tool(name, **args)

    assert "may not use" not in str(result)


@pytest.mark.parametrize(
    "name, args",
    [
        ("list_users", {}),
        ("add_user", {"email": "a@b.c", "password": "x" * 12, "role": "admin"}),
        ("delete_user", {"user_id": "u"}),
        ("update_user_role", {"user_id": "u", "role": "admin"}),
        ("migrate_agent_configs_userspace", {}),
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


# --- An article of another userspace --------------------------------------------


def test_reannotation_refuses_an_article_of_another_userspace():
    from unittest.mock import MagicMock

    from mcp_service.tools import annotations

    article = MagicMock(status_code=200)
    article.json.return_value = {"_id": "a1", "title": "T", "userspace": FOREIGN}
    with (
        caller(USER),
        patch.object(annotations, "db_request", return_value=article),
        patch.object(annotations, "annotate_article") as annotate,
        patch.object(annotations, "store_annotation") as store,
    ):
        result = annotations.reannotate_article("a1", userspace=DEFAULT)

    assert result["status"] == "error"
    assert result["error_code"] == "ARTICLE_NOT_FOUND"
    annotate.assert_not_called()
    store.assert_not_called()


@pytest.mark.parametrize(
    "article_userspace, requested, allowed",
    [
        (None, DEFAULT, True),  # an unscoped article belongs to the default one
        (None, OWNED, False),
        (DEFAULT, DEFAULT, True),
    ],
)
def test_an_unscoped_article_belongs_to_the_default_userspace(
    article_userspace, requested, allowed
):
    from unittest.mock import MagicMock

    from mcp_service.tools import annotations

    doc = {"_id": "a1", "title": "T"}
    if article_userspace:
        doc["userspace"] = article_userspace
    article = MagicMock(status_code=200)
    article.json.return_value = doc
    with (
        caller(USER),
        patch("mcp_service.core.get_default_userspace", return_value=DEFAULT),
        patch.object(annotations, "db_request", return_value=article),
        patch.object(annotations, "annotate_article", return_value={"x": 1}),
        patch.object(annotations, "store_annotation", return_value=True) as store,
    ):
        result = annotations.reannotate_article("a1", userspace=requested)

    assert (result["status"] == "success") is allowed, result
    assert store.called is allowed


# --- The written form of a UUID -------------------------------------------------


def test_a_uuid_is_resolved_to_its_canonical_form():
    from mcp_service.core import resolve_userspace

    assert resolve_userspace(OWNED.upper()) == OWNED
    assert resolve_userspace(OWNED.replace("-", "")) == OWNED
    assert resolve_userspace("not-a-uuid") == "not-a-uuid"


def test_an_upper_case_uuid_reaches_the_owners_agent_config():
    from mcp_service.tools import agent_configs

    config = {"_id": "ag1", "userspace": OWNED, "name": "A"}
    with (
        caller(USER),
        patch.object(agent_configs, "fetch_from_couchdb", return_value=config),
    ):
        result = agent_configs.get_agent_config("ag1", userspace=OWNED.upper())

    assert result["status"] == "success", result
