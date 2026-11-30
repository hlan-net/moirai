"""The stream answers without Redis (#410).

Redis is a cache for the stream: without ``REDIS_HOST`` the stream is
uncached, not broken. The enrichment of articles called ``.get()`` on the
missing client and the stream answered 500 as soon as there were articles.
"""

import logging
import os
from unittest.mock import patch

os.environ.setdefault(
    "JWT_SECRET_KEY", "super_secret_test_key_that_is_at_least_32_chars_long"
)
os.environ.setdefault("ADMIN_USERNAME", "admin")
os.environ.setdefault("ADMIN_PASSWORD", "test_password_123")

import pytest  # noqa: E402

from api import enrichment  # noqa: E402
from main import app  # noqa: E402

FEED = {
    "url": "https://a.example/rss",
    "title": "A Example",
    "favicon_url": "https://a.example/favicon.ico",
}
ARTICLE = {
    "_id": "a1",
    "link": "https://a.example/1",
    "title": "Storm hits the coast",
    "feed_url": FEED["url"],
    "published": "2026-11-30T08:00:00+00:00",
}


@pytest.fixture
def no_redis(monkeypatch):
    monkeypatch.delenv("REDIS_HOST", raising=False)


def test_the_feed_mappings_are_not_cached_without_redis(no_redis, caplog) -> None:
    with caplog.at_level(logging.WARNING, logger="api.enrichment"):
        assert enrichment._get_cached_feed_mappings() == (None, None)
        enrichment._cache_feed_mappings({FEED["url"]: FEED["title"]}, {})
        enrichment.invalidate_feed_mappings_cache()

    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


def test_the_feed_mappings_are_read_from_the_database_without_redis(no_redis) -> None:
    with patch("api.enrichment.fetch_from_couchdb", return_value=[FEED]) as fetch:
        titles, favicons = enrichment._feed_mappings()

    fetch.assert_called_once_with("feeds")
    assert titles == {FEED["url"]: FEED["title"]}
    assert favicons == {FEED["url"]: FEED["favicon_url"]}


def test_the_stream_answers_without_redis(no_redis) -> None:
    with (
        patch("api.routes.check_public_read_access", return_value=True),
        patch("api.routes.query_couchdb", return_value=[dict(ARTICLE)]),
        patch("api.enrichment._article_issue_map_from_index", return_value={}),
        patch("api.enrichment.fetch_from_couchdb", return_value=[FEED]),
    ):
        res = app.test_client().get("/api/articles?limit=10")

    assert res.status_code == 200
    (article,) = res.get_json()["articles"]
    assert article["link"] == ARTICLE["link"]
    assert article["feed_title"] == FEED["title"]
