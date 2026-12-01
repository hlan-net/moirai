import os

os.environ.setdefault("ADMIN_PASSWORD", "test_password")

import pytest
from unittest.mock import patch, MagicMock
from mcp_service.tools.issues import (
    close_issue,
    create_issue,
    list_issues,
)


@pytest.fixture
def mock_db():
    with patch("mcp_service.tools.issues.store_doc") as mock_store, patch(
        "mcp_service.tools.issues.db_request"
    ) as mock_request, patch("mcp_service.tools.issues.get_doc") as mock_get, patch(
        "mcp_service.tools.issues.update_doc"
    ) as mock_update:
        yield {
            "store": mock_store,
            "request": mock_request,
            "get": mock_get,
            "update": mock_update,
        }


def test_create_issue_unit(mock_db):
    mock_db["store"].return_value = "issue_123"
    userspace = "00000000-0000-0000-0000-000000000000"

    with patch("mcp_service.core.ADMIN_PASSWORD", "test_password"):
        result = create_issue(
            title="Test Logos",
            description="Test Desc",
            members=[{"type": "article", "id": "msg_1"}],
            userspace=userspace,
            kind="event",
        )

    # Check new standardized response format
    assert isinstance(result, dict)
    assert result["status"] == "success"
    assert result["data"]["issue_id"] == "issue_123"
    assert result["data"]["title"] == "Test Logos"
    assert result["data"]["kind"] == "event"
    assert result["data"]["members_count"] == 1

    mock_db["store"].assert_called_once()
    args, _ = mock_db["store"].call_args
    assert args[0] == "issues"
    assert args[1]["title"] == "Test Logos"
    assert args[1]["kind"] == "event"


def test_list_issues_unit(mock_db):
    userspace = "00000000-0000-0000-0000-000000000000"
    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.json.return_value = {
        "docs": [
            {
                "_id": "issue_1",
                "title": "Logos 1",
                "kind": "event",
                "status": "active",
                "members": [],
            }
        ]
    }
    mock_db["request"].return_value = mock_response

    with patch("mcp_service.core.ADMIN_PASSWORD", "test_password"):
        result = list_issues(userspace=userspace)

    # Check new standardized response format
    assert isinstance(result, dict)
    assert result["status"] == "success"
    assert result["data"]["count"] == 1
    assert result["data"]["issues"][0]["id"] == "issue_1"
    assert result["data"]["issues"][0]["title"] == "Logos 1"
    assert result["data"]["issues"][0]["kind"] == "event"

    mock_db["request"].assert_called_once()
    _, kwargs = mock_db["request"].call_args
    # The selector is narrowed to leave out the automatic Events (#378).
    asked = kwargs["json_data"]["selector"]["$and"][0]
    assert asked["userspace"] == userspace


def test_create_issue_defaults_to_deployment_userspace(mock_db):
    mock_db["store"].return_value = "issue_456"
    default_userspace = "11111111-1111-4111-8111-111111111111"

    with patch(
        "mcp_service.core.get_default_userspace", return_value=default_userspace
    ):
        result = create_issue(
            title="No userspace given",
            description="Desc",
            members=[],
        )

    assert result["status"] == "success"
    stored = mock_db["store"].call_args[0][1]
    assert stored["userspace"] == default_userspace


def test_create_issue_without_userspace_or_default_fails(mock_db):
    with patch("mcp_service.core.get_default_userspace", return_value=None):
        result = create_issue(title="x", description="y", members=[])

    assert result["status"] == "error"
    assert "DEFAULT_USERSPACE" in str(result)
    mock_db["store"].assert_not_called()


# --- closing and listing -------------------------------------------------------

USERSPACE = "00000000-0000-0000-0000-000000000000"


def test_close_issue_closes_it(mock_db):
    mock_db["update"].return_value = (True, "ok")
    mock_db["get"].return_value = {
        "_id": "i1",
        "userspace": USERSPACE,
        "status": "active",
        "created_at": "2026-11-01T00:00:00+00:00",
    }

    with patch("mcp_service.core.ADMIN_PASSWORD", "test_password"):
        result = close_issue("i1", userspace=USERSPACE)

    assert result["status"] == "success"
    updates = mock_db["update"].call_args[0][2]
    assert updates["status"] == "closed"
    assert updates["closed_at"]


def test_a_closed_issue_is_not_closed_again(mock_db):
    mock_db["get"].return_value = {
        "_id": "i1",
        "userspace": USERSPACE,
        "status": "closed",
        "closed_at": "2026-11-02T00:00:00+00:00",
    }

    with patch("mcp_service.core.ADMIN_PASSWORD", "test_password"):
        result = close_issue("i1", userspace=USERSPACE)

    assert result["status"] == "success"
    assert result["data"]["closed_at"] == "2026-11-02T00:00:00+00:00"
    mock_db["update"].assert_not_called()


def test_list_issues_filters_by_kind_and_status(mock_db):
    mock_response = MagicMock(status_code=200)
    mock_response.json.return_value = {"docs": []}
    mock_db["request"].return_value = mock_response

    with patch("mcp_service.core.ADMIN_PASSWORD", "test_password"):
        list_issues(userspace=USERSPACE, kind="trend", status="closed")

    selector = mock_db["request"].call_args[1]["json_data"]["selector"]["$and"][0]
    assert selector["kind"] == "trend"
    assert selector["status"] == "closed"


def test_the_removed_tools_are_gone():
    """The Event/Trend aliases and the names of the previous release (#425)."""
    import asyncio

    from mcp_service import main  # noqa: F401  (imports the tool modules)
    from mcp_service.core import mcp

    names = {tool.name for tool in asyncio.run(mcp.list_tools())}
    removed = {
        f"{verb}_{what}"
        for what in ("event", "trend")
        for verb in ("add", "read", "get", "update", "delete")
    } | {"list_events", "list_trends", "search_events", "search_trends"}
    removed |= {"forge_issue", "measure_issue", "seal_issue"}
    assert not removed & names
    assert {"create_issue", "update_issue", "list_issues", "search_issues"} <= names


def test_the_experimental_tools_say_so_first():
    """Outside the 1.0 promise, and the description says it (#425)."""
    import asyncio

    from mcp_service import main  # noqa: F401  (imports the tool modules)
    from mcp_service.core import EXPERIMENTAL_NOTE, mcp

    marked = {
        tool.name
        for tool in asyncio.run(mcp.list_tools())
        if (tool.description or "").startswith(EXPERIMENTAL_NOTE)
    }
    assert marked == {
        "list_users",
        "add_user",
        "delete_user",
        "update_user_role",
        "add_agent_config",
        "get_agent_config",
        "list_agent_configs",
        "update_agent_config",
        "delete_agent_config",
    }
