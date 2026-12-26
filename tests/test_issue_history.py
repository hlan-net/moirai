"""Unit tests for the history of an Issue (#532)."""

import os

os.environ.setdefault("ADMIN_PASSWORD", "test_password")

from datetime import datetime, timezone
from unittest.mock import patch

from api.issue_fields import (
    HISTORY_LIMIT,
    history_entry,
    history_of_change,
    new_issue,
    recorded_change,
    with_history,
)
from mcp_service.tools.issues import close_issue, update_issue

NOW = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)
AT = NOW.isoformat()


def _trend(**changes) -> dict:
    issue = {
        "_id": "t1",
        "type": "issue",
        "title": "Election",
        "kind": "trend",
        "status": "active",
        "members": [
            {"type": "article", "id": "http://news/1"},
            {"type": "issue", "id": "e1"},
        ],
        "history": [{"at": "2026-12-01T00:00:00+00:00", "what": "created"}],
    }
    issue.update(changes)
    return issue


def test_a_new_issue_starts_its_history() -> None:
    issue = new_issue("Storm", "", [], "event")

    assert issue["history"] == [{"at": issue["created_at"], "what": "created"}]


def test_a_changed_field_is_recorded_with_both_values() -> None:
    entries = history_of_change(
        _trend(), {"title": "Vote", "kind": "epic", "status": "closed"}, NOW
    )

    assert entries == [
        {"at": AT, "what": "title", "from": "Election", "to": "Vote"},
        {"at": AT, "what": "kind", "from": "trend", "to": "epic"},
        {"at": AT, "what": "status", "from": "active", "to": "closed"},
    ]


def test_a_field_written_with_the_value_it_has_is_not_recorded() -> None:
    assert history_of_change(_trend(), {"kind": "trend", "public": False}, NOW) == []
    assert history_of_change(_trend(), {"description": "More"}, NOW) == []


def test_publishing_is_recorded() -> None:
    assert history_of_change(_trend(), {"public": True}, NOW) == [
        {"at": AT, "what": "public", "from": False, "to": True}
    ]


def test_an_issue_that_joins_or_leaves_is_recorded_and_an_article_is_not() -> None:
    members = [
        {"type": "article", "id": "http://news/2"},
        {"type": "issue", "id": "e2"},
    ]

    assert history_of_change(_trend(), {"members": members}, NOW) == [
        {"at": AT, "what": "issue_added", "issue": "e2"},
        {"at": AT, "what": "issue_removed", "issue": "e1"},
    ]


def test_the_history_only_grows() -> None:
    before = _trend()

    updates = recorded_change(before, {"status": "closed"}, NOW)

    assert updates["history"][0] == before["history"][0]
    assert updates["history"][1]["what"] == "status"
    assert len(before["history"]) == 1  # the Issue that was read is not changed


def test_a_change_that_records_nothing_writes_no_history() -> None:
    assert recorded_change(_trend(), {"description": "More"}, NOW) == {
        "description": "More"
    }


def test_an_issue_stored_before_the_history_gets_one() -> None:
    issue = _trend()
    del issue["history"]

    assert with_history(issue, history_entry("archived", NOW)) == [
        {"at": AT, "what": "archived"}
    ]


def test_the_oldest_entries_go_first_past_the_limit() -> None:
    issue = {"history": [{"what": str(n)} for n in range(HISTORY_LIMIT)]}

    history = with_history(issue, history_entry("archived", NOW))

    assert len(history) == HISTORY_LIMIT
    assert history[0] == {"what": "1"}
    assert history[-1]["what"] == "archived"


@patch("mcp_service.tools.issues.update_doc", return_value=(True, "ok"))
@patch("mcp_service.tools.issues.get_doc")
def test_the_update_tool_records_a_kind_and_an_event_that_joins(
    mock_get, mock_update
) -> None:
    mock_get.return_value = _trend()

    with patch("mcp_service.core.ADMIN_PASSWORD", "test_password"):
        result = update_issue(
            issue_id="t1", kind="epic", add_members=[{"type": "issue", "id": "e2"}]
        )

    assert result["status"] == "success"
    written = mock_update.call_args.args[2]
    assert [(e["what"], e.get("to"), e.get("issue")) for e in written["history"]] == [
        ("created", None, None),
        ("kind", "epic", None),
        ("issue_added", None, "e2"),
    ]


@patch("mcp_service.tools.issues.update_doc", return_value=(True, "ok"))
@patch("mcp_service.tools.issues.get_doc")
def test_the_close_tool_records_the_status(mock_get, mock_update) -> None:
    mock_get.return_value = _trend()

    with patch("mcp_service.core.ADMIN_PASSWORD", "test_password"):
        result = close_issue(issue_id="t1")

    assert result["status"] == "success"
    written = mock_update.call_args.args[2]
    assert written["status"] == "closed"
    assert written["history"][-1]["what"] == "status"
    assert written["history"][-1]["to"] == "closed"


# --- the REST routes ------------------------------------------------------------


def _view(route):
    """The route's own function, under the checks of who may call it."""
    while hasattr(route, "__wrapped__"):
        route = route.__wrapped__
    return route


def test_the_route_that_publishes_an_issue_records_it() -> None:
    from api import routes
    from main import app

    with (
        app.test_request_context(json={"public": True}),
        patch.object(routes, "fetch_from_couchdb", return_value=_trend()),
        patch.object(
            routes, "update_couchdb_doc_safe", return_value=True
        ) as mock_update,
    ):
        _view(routes.patch_issue)("t1")

    written = mock_update.call_args.args[2]
    assert written["public"] is True
    assert [e["what"] for e in written["history"]] == ["created", "public"]


def test_the_route_that_removes_a_member_records_an_issue_that_leaves() -> None:
    from api import routes
    from main import app

    with (
        app.test_request_context(json={"id": "e1"}),
        patch.object(routes, "fetch_from_couchdb", return_value=_trend()),
        patch.object(routes, "update_couchdb_doc", return_value=True) as mock_update,
    ):
        _view(routes.remove_issue_member)("t1")

    written = mock_update.call_args.args[2]
    assert written["members"] == [{"type": "article", "id": "http://news/1"}]
    assert written["history"][-1]["what"] == "issue_removed"
    assert written["history"][-1]["issue"] == "e1"
