"""The stream finds the Issues of its articles from the members view (#378)."""

from unittest.mock import MagicMock, patch

import pytest
import requests

from api import db, enrichment
from api.db_constants import ISSUE_MEMBERS_DESIGN_DOC, ISSUE_MEMBERS_VIEW

A, B, C = (f"https://example.com/{name}" for name in "abc")


def _row(issue_id, member_type, member_id, logos="Storm", longevity="transient"):
    return {
        "id": issue_id,
        "key": [member_type, member_id],
        "value": {"logos": logos, "longevity": longevity, "status": "active"},
    }


def _view(rows_by_type):
    """A members view that answers with the rows of the asked member type."""

    def answer(db_name, design_doc, view_name, keys):
        asked = {tuple(key) for key in keys}
        kind = keys[0][0] if keys else ""
        rows = rows_by_type.get(kind)
        if rows is None:
            return None
        return [row for row in rows if tuple(row["key"]) in asked]

    return answer


# --- from the view to the map -------------------------------------------------


def test_an_article_gets_the_issues_that_hold_it() -> None:
    rows = {
        "message": [_row("ev-1", "message", A), _row("ev-2", "message", B)],
        "issue": [],
    }

    with patch("api.enrichment.query_view_keys", side_effect=_view(rows)) as view:
        mapping = enrichment._article_issue_map_from_index([A, B, C])

    assert mapping == {
        A: [
            {
                "id": "ev-1",
                "logos": "Storm",
                "longevity": "transient",
                "status": "active",
                "origin": None,
                "sources": None,
            }
        ],
        B: [
            {
                "id": "ev-2",
                "logos": "Storm",
                "longevity": "transient",
                "status": "active",
                "origin": None,
                "sources": None,
            }
        ],
    }
    first = view.call_args_list[0].args
    assert first[:3] == ("issues", ISSUE_MEMBERS_DESIGN_DOC, ISSUE_MEMBERS_VIEW)
    assert first[3] == [["message", A], ["message", B], ["message", C]]


def test_a_trend_reaches_an_article_through_its_event_and_is_listed_once() -> None:
    rows = {
        # The trend holds the event, and one of its articles directly as well.
        "message": [
            _row("ev-1", "message", A),
            _row("ev-1", "message", B),
            _row("tr-1", "message", A, "Finances", "temporal"),
            _row("ev-2", "message", C),
        ],
        "issue": [_row("tr-1", "issue", "ev-1", "Finances", "temporal")],
    }

    with patch("api.enrichment.query_view_keys", side_effect=_view(rows)) as view:
        mapping = enrichment._article_issue_map_from_index([A, B, C])

    assert [i["id"] for i in mapping[A]] == ["ev-1", "tr-1"]
    assert [i["id"] for i in mapping[B]] == ["ev-1", "tr-1"]
    assert [i["id"] for i in mapping[C]] == ["ev-2"]
    # The parents are asked by the ids of the Issues that hold the articles.
    assert view.call_args_list[1].args[3] == [
        ["issue", "ev-1"],
        ["issue", "ev-2"],
        ["issue", "tr-1"],
    ]


def test_an_issue_without_a_name_is_not_shown_but_its_trend_is() -> None:
    rows = {
        "message": [_row("ev-1", "message", A, logos=None)],
        "issue": [
            _row("tr-1", "issue", "ev-1", "Finances", "temporal"),
            _row("tr-2", "issue", "ev-1", ""),
        ],
    }

    with patch("api.enrichment.query_view_keys", side_effect=_view(rows)):
        mapping = enrichment._article_issue_map_from_index([A])

    assert [i["id"] for i in mapping[A]] == ["tr-1"]


def test_no_issues_is_an_empty_map_and_the_parents_are_not_asked() -> None:
    with patch("api.enrichment.query_view_keys", return_value=[]) as view:
        assert enrichment._article_issue_map_from_index([A]) == {}

    assert view.call_count == 2
    assert view.call_args_list[1].args[3] == []


@pytest.mark.parametrize("missing", ["message", "issue"])
def test_a_view_that_cannot_answer_gives_no_map(missing) -> None:
    rows = {"message": [_row("ev-1", "message", A)], "issue": []}
    del rows[missing]

    with patch("api.enrichment.query_view_keys", side_effect=_view(rows)):
        assert enrichment._article_issue_map_from_index([A]) is None


# --- the stream ---------------------------------------------------------------


def test_the_stream_reads_the_view_and_no_issue_document() -> None:
    articles = [{"link": A, "feed_url": "f"}, {"link": B, "feed_url": "f"}]
    rows = {"message": [_row("ev-1", "message", A)], "issue": []}

    with (
        patch("api.enrichment.query_view_keys", side_effect=_view(rows)),
        patch("api.enrichment.query_couchdb") as scan,
        patch("api.enrichment._feed_mappings", return_value=({"f": "Feed"}, {})),
    ):
        enrichment.enrich_articles_with_issues(articles)

    scan.assert_not_called()
    assert [i["id"] for i in articles[0]["issues"]] == ["ev-1"]
    assert "issues" not in articles[1]
    assert articles[0]["feed_title"] == "Feed"


def test_without_the_view_the_stream_reads_the_issues_as_before() -> None:
    articles = [{"link": A, "feed_url": "f"}]
    event = {
        "_id": "ev-1",
        "logos": "Storm",
        "longevity": "transient",
        "premises": [{"type": "message", "id": A}],
    }

    with (
        patch("api.enrichment.query_view_keys", return_value=None),
        patch("api.enrichment.query_couchdb", side_effect=[[event], []]) as scan,
        patch("api.enrichment._feed_mappings", return_value=({}, {})),
    ):
        enrichment.enrich_articles_with_issues(articles)

    assert scan.call_count == 2  # the Issues of the articles, then their parents
    assert [i["id"] for i in articles[0]["issues"]] == ["ev-1"]


# --- asking a view by keys ----------------------------------------------------


def _response(status: int, rows=None) -> MagicMock:
    response = MagicMock(status_code=status)
    response.json.return_value = {"rows": rows or []}
    if status >= 400:
        response.raise_for_status.side_effect = requests.exceptions.HTTPError("bad")
    return response


def test_a_view_is_asked_for_its_rows_by_keys() -> None:
    rows = [_row("ev-1", "message", A)]

    with (
        patch("api.db.get_couchdb_uri", return_value="http://db/"),
        patch("api.db._request", return_value=_response(200, rows)) as request,
    ):
        answer = db.query_view_keys("issues", "members", "by_member", [["message", A]])

    assert answer == rows
    assert request.call_args.args == (
        "POST",
        "http://db/issues/_design/members/_view/by_member",
    )
    assert request.call_args.kwargs["json"] == {"keys": [["message", A]]}


def test_no_keys_is_no_rows_without_a_request() -> None:
    with patch("api.db._request") as request:
        assert db.query_view_keys("issues", "members", "by_member", []) == []

    request.assert_not_called()


@pytest.mark.parametrize("status", [404, 500])
def test_a_view_that_is_missing_or_fails_answers_none(status) -> None:
    with (
        patch("api.db.get_couchdb_uri", return_value="http://db/"),
        patch("api.db._request", return_value=_response(status)),
    ):
        assert (
            db.query_view_keys("issues", "members", "by_member", [["x", "y"]]) is None
        )


def test_a_view_request_that_cannot_be_made_answers_none() -> None:
    with (
        patch("api.db.get_couchdb_uri", return_value="http://db/"),
        patch(
            "api.db._request",
            side_effect=requests.exceptions.ConnectionError("away"),
        ),
    ):
        assert (
            db.query_view_keys("issues", "members", "by_member", [["x", "y"]]) is None
        )


# --- the mark of an Event of the grouping ------------------------------------


def test_an_automatic_event_carries_its_mark_and_sources_from_the_view() -> None:
    row = _row("event-1", "message", A)
    row["value"].update(origin="event_group", sources=3)
    rows = {"message": [row], "issue": []}

    with patch("api.enrichment.query_view_keys", side_effect=_view(rows)):
        mapping = enrichment._article_issue_map_from_index([A])

    (summary,) = mapping[A]
    assert summary["origin"] == "event_group"
    assert summary["sources"] == 3


def test_the_fallback_counts_publishers_as_the_view_does() -> None:
    """Without the view, the same count from the Issue document."""
    issue = {
        "_id": "event-1",
        "logos": "Storm",
        "longevity": "transient",
        "status": "active",
        "origin": "event_group",
        "premises": [{"type": "message", "id": A}],
        "event": {
            "articles": [
                {"id": "a", "publisher": "example.com"},
                {"id": "b", "publisher": "news.example"},
                {"id": "c", "publisher": "news.example"},
                {"id": "d"},
                {"id": "e", "publisher": ""},
            ]
        },
    }

    (summary,) = enrichment._build_article_issue_map([issue])[A]

    assert summary["origin"] == "event_group"
    assert summary["sources"] == 2


def test_an_event_field_on_an_issue_somebody_made_gives_no_count() -> None:
    issue = {
        "_id": "ev-1",
        "logos": "Storm",
        "premises": [{"type": "message", "id": A}],
        "event": {"articles": [{"id": "a", "publisher": "example.com"}]},
    }

    (summary,) = enrichment._build_article_issue_map([issue])[A]

    assert summary["sources"] is None


def test_an_issue_made_by_somebody_has_no_source_count() -> None:
    issue = {
        "_id": "ev-1",
        "logos": "Storm",
        "premises": [{"type": "message", "id": A}],
    }

    (summary,) = enrichment._build_article_issue_map([issue])[A]

    assert summary["origin"] is None
    assert summary["sources"] is None
