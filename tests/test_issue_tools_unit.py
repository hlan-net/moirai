import os

os.environ.setdefault("ADMIN_PASSWORD", "test_password")

import pytest
from unittest.mock import patch, MagicMock
from mcp_service.tools.issues import (
    close_issue,
    create_issue,
    forge_issue,
    measure_issue,
    seal_issue,
    add_event,
    add_trend,
    list_issues,
    list_events,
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


def test_add_event_alias_unit(mock_db):
    mock_db["store"].return_value = "event_123"
    userspace = "00000000-0000-0000-0000-000000000000"

    with patch("mcp_service.core.ADMIN_PASSWORD", "test_password"):
        result = add_event(
            name="Test Event",
            description="Event Desc",
            article_links=["http://link1.com"],
            userspace=userspace,
        )

    assert isinstance(result, dict)
    assert result["status"] == "success"
    assert result["data"]["issue_id"] == "event_123"
    assert result["data"]["title"] == "Test Event"
    assert result["data"]["kind"] == "event"
    mock_db["store"].assert_called_once()
    args, _ = mock_db["store"].call_args
    assert args[0] == "issues"  # Verify it uses issues DB
    assert args[1]["title"] == "Test Event"
    assert args[1]["kind"] == "event"
    assert args[1]["members"] == [{"type": "article", "id": "http://link1.com"}]


def test_add_trend_alias_unit(mock_db):
    mock_db["store"].return_value = "trend_123"
    userspace = "00000000-0000-0000-0000-000000000000"

    with patch("mcp_service.core.ADMIN_PASSWORD", "test_password"):
        result = add_trend(
            name="Test Trend",
            description="Trend Desc",
            event_ids=["event_1"],
            userspace=userspace,
        )

    assert isinstance(result, dict)
    assert result["status"] == "success"
    assert result["data"]["issue_id"] == "trend_123"
    assert result["data"]["title"] == "Test Trend"
    assert result["data"]["kind"] == "trend"
    mock_db["store"].assert_called_once()
    args, _ = mock_db["store"].call_args
    assert args[0] == "issues"  # Verify it uses issues DB
    assert args[1]["title"] == "Test Trend"
    assert args[1]["kind"] == "trend"
    assert args[1]["members"] == [{"type": "issue", "id": "event_1"}]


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
    assert {"userspace": userspace} in asked["$or"]


def test_list_events_alias_unit(mock_db):
    userspace = "00000000-0000-0000-0000-000000000000"
    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.json.return_value = {"docs": []}
    mock_db["request"].return_value = mock_response

    with patch("mcp_service.core.ADMIN_PASSWORD", "test_password"):
        list_events(userspace=userspace)

    mock_db["request"].assert_called_once()
    _, kwargs = mock_db["request"].call_args
    # Verify it filters by the kind event
    assert kwargs["json_data"]["selector"]["$and"][0]["kind"] == "event"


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


# --- the tools of the previous release (#408) -----------------------------------

USERSPACE = "00000000-0000-0000-0000-000000000000"


def test_forge_issue_takes_the_old_names_and_writes_the_new(mock_db):
    mock_db["store"].return_value = "issue_9"

    with patch("mcp_service.core.ADMIN_PASSWORD", "test_password"):
        result = forge_issue(
            logos="Storm",
            description="D",
            premises=[{"type": "message", "id": "https://a.example/1"}],
            userspace=USERSPACE,
            longevity="temporal",
        )

    assert result["status"] == "success"
    stored = mock_db["store"].call_args[0][1]
    assert stored["title"] == "Storm"
    assert stored["kind"] == "trend"
    assert stored["members"] == [{"type": "article", "id": "https://a.example/1"}]
    assert stored["status"] == "active"
    assert "created_at" in stored and stored["closed_at"] is None
    assert not {"logos", "premises", "longevity", "born_at", "passed_at"} & set(stored)


def test_forge_issue_refuses_an_unknown_longevity(mock_db):
    with patch("mcp_service.core.ADMIN_PASSWORD", "test_password"):
        result = forge_issue(
            logos="x", description="y", premises=[], userspace=USERSPACE, longevity="x"
        )

    assert result["status"] == "error"
    mock_db["store"].assert_not_called()


def test_measure_issue_adds_premises_as_article_members(mock_db):
    mock_db["get"].return_value = {
        "_id": "i1",
        "userspace": USERSPACE,
        "kind": "event",
        "members": [{"type": "article", "id": "https://a.example/1"}],
    }
    mock_db["update"].return_value = (True, "ok")

    with patch("mcp_service.core.ADMIN_PASSWORD", "test_password"):
        result = measure_issue(
            "i1",
            userspace=USERSPACE,
            longevity="epic",
            add_premises=[
                {"type": "message", "id": "https://a.example/1"},
                {"type": "message", "id": "https://a.example/2"},
            ],
        )

    assert result["status"] == "success"
    updates = mock_db["update"].call_args[0][2]
    assert updates["kind"] == "epic"
    assert updates["members"] == [
        {"type": "article", "id": "https://a.example/1"},
        {"type": "article", "id": "https://a.example/2"},
    ]


def test_seal_issue_and_close_issue_close_it(mock_db):
    mock_db["update"].return_value = (True, "ok")
    for tool in (seal_issue, close_issue):
        mock_db["update"].reset_mock()
        mock_db["get"].return_value = {
            "_id": "i1",
            "userspace": USERSPACE,
            "status": "active",
            "created_at": "2026-11-01T00:00:00+00:00",
        }

        with patch("mcp_service.core.ADMIN_PASSWORD", "test_password"):
            result = tool("i1", userspace=USERSPACE)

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


def test_list_issues_reads_the_old_longevity_as_the_kind(mock_db):
    mock_response = MagicMock(status_code=200)
    mock_response.json.return_value = {"docs": []}
    mock_db["request"].return_value = mock_response

    with patch("mcp_service.core.ADMIN_PASSWORD", "test_password"):
        list_issues(userspace=USERSPACE, longevity="temporal", status="eternal")

    selector = mock_db["request"].call_args[1]["json_data"]["selector"]["$and"][0]
    assert selector["kind"] == "trend"
    assert selector["status"] == "closed"
