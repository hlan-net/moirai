"""The MCP tool `search_articles` (#387): it reads the search index in one
attempt with room to finish, and says so when the database did not answer."""

import logging
import os

os.environ.setdefault("ADMIN_PASSWORD", "test_password")

from unittest.mock import patch

import requests

from api.db_constants import ARTICLE_SEARCH_INDEX, ARTICLE_SEARCH_TEXT_FIELDS
from mcp_service.tools import search
from mcp_service.tools.search import search_articles

ARTICLE = {
    "_id": "a1",
    "title": "Tasanteen eritasoliittymä",
    "link": "https://example.org/a1",
    "published": "2026-12-31T05:00:00+00:00",
    "feed_title": "Example",
    "summary": "Puita on kaadettu.",
    "language": "fi",
}


def _search(**kwargs):
    """The tool with the database's two answers: the ids, then the articles."""
    with patch.object(
        search, "query_couchdb", side_effect=[[{"_id": "a1"}], [ARTICLE]]
    ) as query:
        result = search_articles(**kwargs)
    return result, query.call_args_list


def test_the_search_is_answered_from_the_index_in_one_attempt():
    result, calls = _search(query="Tasanteen eritasoliittymä")

    assert result["status"] == "success"
    assert result["data"]["count"] == 1
    assert result["data"]["articles"][0]["description"] == "Puita on kaadettu."

    args, kwargs = calls[0]
    assert args == ("articles",)
    assert kwargs["use_index"] == ARTICLE_SEARCH_INDEX
    assert kwargs["retry"] is False
    assert kwargs["timeout"] == search.ARTICLE_SEARCH_TIMEOUT_SECONDS > 10
    assert kwargs["raise_on_error"] is True
    # Only ids are asked of the index; the documents come by id.
    assert kwargs["fields"] == ["_id", "published"]
    assert kwargs["sort"] == [{"published": "desc"}]
    # ... without their bodies.
    args, kwargs = calls[1]
    assert kwargs["selector"] == {"_id": {"$in": ["a1"]}}
    assert "content" not in kwargs["fields"]
    assert kwargs["limit"] == 1
    assert kwargs["raise_on_error"] is True


def test_the_selector_names_every_field_of_the_index_and_each_word():
    _, calls = _search(query="Tasanteen eritasoliittymä")
    selector = calls[0].kwargs["selector"]

    assert selector["published"] == {"$gt": None}
    for field in ARTICLE_SEARCH_TEXT_FIELDS:
        assert selector[field] == {"$gt": None}
    # Every word must match, each in any of the indexed fields.
    words = selector["$and"]
    assert len(words) == 2
    assert [list(clause)[0] for clause in words[0]["$or"]] == list(
        ARTICLE_SEARCH_TEXT_FIELDS
    )
    assert words[1]["$or"][0]["title"]["$regex"] == "(?i)eritasoliittymä"


def test_a_date_range_narrows_published():
    _, calls = _search(query="x", date_from="2026-12-01", date_to="2026-12-31")
    published = calls[0].kwargs["selector"]["published"]
    assert published == {
        "$gte": "2026-12-01T00:00:00+00:00",
        "$lte": "2026-12-31T00:00:00+00:00",
    }


def test_a_bad_date_is_a_validation_error():
    result, calls = _search(query="x", date_from="yesterday")
    assert result["error_code"] == "VALIDATION_ERROR"
    assert calls == []


def test_a_limit_below_one_asks_for_one():
    for limit in (0, -5):
        _, calls = _search(query="x", limit=limit)
        assert calls[0].kwargs["limit"] == 1


def test_the_articles_keep_the_order_of_the_search():
    newer = dict(ARTICLE, _id="n")
    older = dict(ARTICLE, _id="o")
    with patch.object(
        search,
        "query_couchdb",
        side_effect=[[{"_id": "n"}, {"_id": "gone"}, {"_id": "o"}], [older, newer]],
    ):
        result = search_articles(query="x")
    assert [a["_id"] for a in result["data"]["articles"]] == ["n", "o"]


def test_no_match_asks_the_database_once():
    with patch.object(search, "query_couchdb", return_value=[]) as query:
        result = search_articles(query="eiole")
    assert result["data"]["count"] == 0
    query.assert_called_once()


def test_a_search_that_times_out_is_logged_and_not_called_empty(caplog):
    with patch.object(
        search, "query_couchdb", side_effect=requests.exceptions.ReadTimeout()
    ), caplog.at_level(logging.WARNING, logger=search.__name__):
        result = search_articles(query="harvinainen")

    assert result["status"] == "error"
    assert "took too long" in result["message"]
    assert "articles" not in (result.get("data") or {})
    assert "search_articles" in caplog.text


def test_a_database_error_is_logged(caplog):
    with patch.object(
        search, "query_couchdb", side_effect=requests.exceptions.ConnectionError("x")
    ), caplog.at_level(logging.WARNING, logger=search.__name__):
        result = search_articles(query="sana")

    assert result["status"] == "error"
    assert "search_articles" in caplog.text


def test_a_database_that_cannot_be_reached_in_time_is_worth_another_try():
    with patch.object(
        search, "query_couchdb", side_effect=requests.exceptions.ConnectTimeout()
    ):
        result = search_articles(query="sana")

    assert result["status"] == "error"
    assert "took too long" not in result["message"]
    assert result["error_code"] != "INTERNAL_ERROR"
