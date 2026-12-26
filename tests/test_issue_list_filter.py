"""The Issue lists leave out the Events of the event grouping (#378).

The grouping makes tens of Events a day, marked ``origin: "event_group"``.
The lists that people and agents read are of the Issues somebody made, and
show the others only when asked. The filter is part of the query, because a
list cut at a limit and filtered afterwards would lose Issues to the crowd.

What CouchDB makes of the selector is in
``test_issue_list_filter_integration.py``; these pin that each list uses it.
"""

import os
from unittest.mock import MagicMock, patch

os.environ.setdefault(
    "JWT_SECRET_KEY", "super_secret_test_key_that_is_at_least_32_chars_long"
)
os.environ.setdefault("ADMIN_USERNAME", "admin")
os.environ.setdefault("ADMIN_PASSWORD", "test_password_123")

import pytest  # noqa: E402
import requests  # noqa: E402
from flask import g  # noqa: E402

from api.db_constants import (  # noqa: E402
    EVENT_GROUP_ORIGIN,
    TREND_LINK_ORIGIN,
    without_automatic_events,
)
from main import app  # noqa: E402
from mcp_service.tools.issues import list_issues  # noqa: E402
from mcp_service.tools.search import search_issues  # noqa: E402
from tasks import event_issues  # noqa: E402

USERSPACE = "00000000-0000-0000-0000-000000000000"
MADE_BY_SOMEBODY = {
    "$or": [
        {"origin": {"$exists": False}},
        {"origin": {"$nin": [EVENT_GROUP_ORIGIN, TREND_LINK_ORIGIN]}},
    ]
}


def _filtered(selector: dict) -> bool:
    """Whether the selector is some selector narrowed by the filter."""
    return selector == MADE_BY_SOMEBODY or (
        list(selector) == ["$and"] and selector["$and"][-1] == MADE_BY_SOMEBODY
    )


def _mentions_origin(selector: dict) -> bool:
    return "origin" in repr(selector)


# ---------------------------------------------------------------------------
# The selector
# ---------------------------------------------------------------------------


def test_the_mark_is_the_one_the_grouping_writes() -> None:
    assert event_issues.ORIGIN == EVENT_GROUP_ORIGIN


def test_the_mark_of_a_trend_is_the_one_the_linking_writes() -> None:
    from tasks import trend_issues

    assert trend_issues.ORIGIN == TREND_LINK_ORIGIN


def test_a_selector_is_kept_whole_beside_the_filter() -> None:
    selector = {"kind": "event", "$or": [{"userspace": "u"}]}

    assert without_automatic_events(selector) == {"$and": [selector, MADE_BY_SOMEBODY]}


def test_an_empty_selector_becomes_the_filter_alone() -> None:
    assert without_automatic_events({}) == MADE_BY_SOMEBODY


# ---------------------------------------------------------------------------
# GET /api/issues
# ---------------------------------------------------------------------------


@pytest.fixture
def api_query():
    with (
        patch("api.routes.check_public_read_access", return_value=True),
        patch("api.routes.query_couchdb", return_value=[{"_id": "i1"}]) as query,
    ):
        yield query


def _issue_selector(query: MagicMock) -> dict:
    """What the list asked of the Issues, without the paging condition."""
    calls = [c for c in query.call_args_list if c.args[0] == "issues"]
    assert len(calls) == 1
    asked, paging = calls[0].kwargs["selector"]["$and"]
    assert paging == {"_id": {"$gt": None}}
    return asked


def test_the_api_list_leaves_automatic_events_out(api_query) -> None:
    res = app.test_client().get("/api/issues")

    assert res.status_code == 200
    assert res.get_json() == [{"_id": "i1"}]
    assert _issue_selector(api_query) == MADE_BY_SOMEBODY


def test_the_api_list_filters_in_the_query(api_query) -> None:
    app.test_client().get("/api/issues?kind=event&status=active")

    assert _issue_selector(api_query) == {
        "$and": [{"kind": "event", "status": "active"}, MADE_BY_SOMEBODY]
    }


def test_the_old_names_of_the_list_filters_are_not_read(api_query) -> None:
    """``?longevity=`` and ``status=eternal`` went in 1.0 (#408)."""
    app.test_client().get("/api/issues?longevity=transient&status=eternal")

    assert _issue_selector(api_query) == {
        "$and": [{"status": "eternal"}, MADE_BY_SOMEBODY]
    }


def test_the_api_list_reads_every_page(api_query) -> None:
    """The list is not cut at a page: the next page starts after the last id."""
    pages = [
        [{"_id": f"a{i:04d}"} for i in range(1000)],
        [{"_id": "b0000"}],
    ]
    api_query.side_effect = lambda *args, **kwargs: pages.pop(0)

    res = app.test_client().get("/api/issues")

    assert res.status_code == 200
    assert len(res.get_json()) == 1001
    first, second = (c.kwargs for c in api_query.call_args_list)
    assert first["sort"] == second["sort"] == [{"_id": "asc"}]
    assert first["limit"] == second["limit"] == 1000
    assert first["raise_on_error"] is True
    assert second["selector"]["$and"][1] == {"_id": {"$gt": "a0999"}}


def test_the_api_list_is_an_error_when_a_page_fails(api_query) -> None:
    """A part of the list is not returned as the whole of it."""
    pages = [[{"_id": f"a{i:04d}"} for i in range(1000)]]

    def answer(*args, **kwargs):
        if pages:
            return pages.pop(0)
        raise requests.exceptions.ConnectionError("down")

    api_query.side_effect = answer

    res = app.test_client().get("/api/issues")

    assert res.status_code == 503


def test_the_api_list_does_not_read_the_whole_database(api_query) -> None:
    with patch("api.routes.fetch_from_couchdb") as fetch:
        app.test_client().get("/api/issues")

    fetch.assert_not_called()


def test_the_api_list_shows_them_when_asked(api_query) -> None:
    app.test_client().get("/api/issues?kind=event&include_automatic=true")

    assert _issue_selector(api_query) == {"kind": "event"}


def test_the_api_list_without_filters_asks_for_everything_when_asked(
    api_query,
) -> None:
    """The paging condition alone is the query; CouchDB accepts it (integration)."""
    app.test_client().get("/api/issues?include_automatic=1")

    assert _issue_selector(api_query) == {}


def test_the_api_list_by_feed_leaves_them_out(api_query) -> None:
    api_query.side_effect = lambda db_name, **kwargs: (
        [{"link": "https://a.example/1"}] if db_name == "articles" else []
    )

    with patch("api.routes._resolve_feed_url", return_value="https://a.example/rss"):
        res = app.test_client().get("/api/issues?feed_url=https://a.example/rss")

    assert res.status_code == 200
    assert _filtered(_issue_selector(api_query))


# ---------------------------------------------------------------------------
# GET /api/issues/search and GET /mcp/events
# ---------------------------------------------------------------------------


def _as_admin() -> tuple[bool, str]:
    g.user_role = "admin"
    return True, ""


def test_the_api_search_leaves_automatic_events_out() -> None:
    with (
        patch("api.auth.verify_request_auth", side_effect=_as_admin),
        patch("api.routes.query_couchdb", return_value=[]) as query,
    ):
        res = app.test_client().get("/api/issues/search?q=storm")
        asked = app.test_client().get(
            "/api/issues/search?q=storm&include_automatic=true"
        )

    assert res.status_code == 200
    assert asked.status_code == 200
    first, second = (c.kwargs["selector"] for c in query.call_args_list)
    assert _filtered(first)
    assert not _mentions_origin(second)


def test_the_legacy_event_list_leaves_automatic_events_out() -> None:
    with (
        patch("api.mcp_routes.verify_request_auth", side_effect=_as_admin),
        patch("api.mcp_routes.query_couchdb", return_value=[]) as query,
    ):
        res = app.test_client().get(f"/mcp/events?userspace={USERSPACE}")
        asked = app.test_client().get(
            f"/mcp/events?userspace={USERSPACE}&include_automatic=true"
        )

    assert res.status_code == 200
    assert asked.status_code == 200
    first, second = (c.kwargs["selector"] for c in query.call_args_list)
    assert _filtered(first)
    assert first["$and"][0]["kind"] == "event"
    assert not _mentions_origin(second)
    assert second["kind"] == "event"


# ---------------------------------------------------------------------------
# The MCP tools, which are what the agents read
# ---------------------------------------------------------------------------


@pytest.fixture
def tool_selector():
    """Runs a tool against an empty database; returns the selector it sent."""
    response = MagicMock()
    response.status_code = 200
    response.json.return_value = {"docs": []}

    def run(tool, **kwargs) -> dict:
        with (
            patch("mcp_service.core.ADMIN_PASSWORD", "test_password"),
            patch(
                "mcp_service.tools.issues.db_request", return_value=response
            ) as listed,
            patch(
                "mcp_service.tools.search.db_request", return_value=response
            ) as searched,
        ):
            result = tool(**kwargs)
        assert result["status"] == "success"
        (call,) = listed.call_args_list + searched.call_args_list
        return call.kwargs["json_data"]["selector"]

    return run


@pytest.mark.parametrize(
    ("tool", "kwargs"),
    [
        (list_issues, {}),
        (list_issues, {"kind": "event", "status": "active"}),
        (search_issues, {"query": "storm"}),
        (search_issues, {"query": "storm", "kind": "event"}),
    ],
)
def test_a_tool_leaves_automatic_events_out(tool_selector, tool, kwargs) -> None:
    assert _filtered(tool_selector(tool, **kwargs))


@pytest.mark.parametrize(
    ("tool", "kwargs"),
    [
        (list_issues, {}),
        (list_issues, {"kind": "event"}),
        (search_issues, {"query": "storm"}),
        (search_issues, {"query": "storm", "kind": "event"}),
    ],
)
def test_a_tool_shows_them_when_asked(tool_selector, tool, kwargs) -> None:
    selector = tool_selector(tool, include_automatic=True, **kwargs)

    assert not _mentions_origin(selector)


def test_kind_event_asks_for_events_only(tool_selector) -> None:
    listed = tool_selector(list_issues, kind="event")
    searched = tool_selector(search_issues, query="storm", kind="event")

    assert listed["$and"][0]["kind"] == "event"
    assert searched["$and"][0]["kind"] == "event"
