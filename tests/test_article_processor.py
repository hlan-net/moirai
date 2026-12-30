import time
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest

from tasks.article_processor import (
    ArticleProcessor,
    article_id,
    legacy_article_id,
)


class TestArticleProcessor(unittest.TestCase):
    def test_process_feed(self):
        # Mock feed content
        now = datetime.now(timezone.utc)
        pub_date = now.strftime("%a, %d %b %Y %H:%M:%S GMT")

        feed_content = f"""
        <rss version="2.0">
            <channel>
                <title>Test Feed</title>
                <item>
                    <title>Test Article</title>
                    <link>http://example.com/article</link>
                    <description>This is a summary.</description>
                    <pubDate>{pub_date}</pubDate>
                </item>
            </channel>
        </rss>
        """

        processor = ArticleProcessor()
        _, articles = processor.process_feed("http://example.com/feed", feed_content)

        self.assertEqual(len(articles), 1)
        self.assertEqual(articles[0]["title"], "Test Article")
        self.assertEqual(articles[0]["link"], "http://example.com/article")
        self.assertEqual(articles[0]["summary"], "This is a summary.")


def _feed_with_item_published(pub_date: datetime) -> str:
    return f"""
    <rss version="2.0">
        <channel>
            <title>Test Feed</title>
            <item>
                <title>Test Article</title>
                <link>http://example.com/article</link>
                <description>This is a summary of the article.</description>
                <pubDate>{pub_date.strftime("%a, %d %b %Y %H:%M:%S GMT")}</pubDate>
            </item>
        </channel>
    </rss>
    """


@pytest.fixture
def local_time_ahead_of_utc(monkeypatch):
    """A machine whose local time is 14 hours ahead of UTC."""
    monkeypatch.setenv("TZ", "Pacific/Kiritimati")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


@pytest.mark.usefixtures("local_time_ahead_of_utc")
def test_expiration_is_measured_in_utc_not_local_time():
    """The feed's dates are UTC; the local clock must not age an article."""
    processor = ArticleProcessor()
    processor.expiration_days = 1
    published = datetime.now(timezone.utc) - timedelta(hours=20)

    _, articles = processor.process_feed(
        "http://example.com/feed", _feed_with_item_published(published)
    )

    assert len(articles) == 1
    assert articles[0]["published"] == published.replace(microsecond=0).isoformat()


def test_an_article_older_than_the_expiration_is_left_out():
    processor = ArticleProcessor()
    processor.expiration_days = 1
    published = datetime.now(timezone.utc) - timedelta(hours=30)

    _, articles = processor.process_feed(
        "http://example.com/feed", _feed_with_item_published(published)
    )

    assert articles == []


# --- what makes two entries one article ---------------------------------------


def _entry_feed(items: list[tuple[str, str, str]]) -> str:
    """An RSS body of (title, link, guid) items; an empty guid leaves it out."""
    body = "".join(
        f"<item><title>{title}</title><link>{link}</link>"
        + (f"<guid>{guid}</guid>" if guid else "")
        + "</item>"
        for title, link, guid in items
    )
    return f'<rss version="2.0"><channel><title>T</title>{body}</channel></rss>'


def _articles(feed_url: str, items: list[tuple[str, str, str]]) -> list[dict]:
    return ArticleProcessor().process_feed(feed_url, _entry_feed(items))[1]


def test_an_edited_headline_is_the_same_article():
    feed = "https://www.hs.fi/rss/tuoreimmat.xml"
    link = "https://www.hs.fi/helsinki/art-1.html"
    (first,) = _articles(feed, [("Liikenne katkeaa", link, "hs-1")])
    (edited,) = _articles(feed, [("Poliisi: liikenne katkeaa", link, "hs-1")])

    assert first["guid"] == "hs-1"
    assert article_id(first) == article_id(edited)


def test_one_article_in_two_feeds_of_a_publisher_is_one_article():
    link = "https://www.theguardian.com/world/2026/dec/03/story"
    (uk,) = _articles("https://www.theguardian.com/uk/rss", [("Story", link, link)])
    (world,) = _articles(
        "https://www.theguardian.com/world/rss", [("Story", link, link)]
    )

    assert article_id(uk) == article_id(world)


def test_entries_that_share_a_link_but_not_an_id_stay_apart():
    front = "https://www.kernel.org/"
    releases = _articles(
        "https://www.kernel.org/feeds/kdist.xml",
        [("6.18.70: longterm", front, "kernel.org,longterm,6.18.70")]
        + [("6.18.67: longterm", front, "kernel.org,longterm,6.18.67")],
    )

    assert len({article_id(a) for a in releases}) == 2


def test_the_same_id_on_two_sites_is_two_articles():
    (a,) = _articles("https://a.example/feed", [("One", "https://a.example/1", "1")])
    (b,) = _articles("https://b.example/feed", [("Two", "https://b.example/1", "1")])

    assert article_id(a) != article_id(b)


def test_an_entry_without_an_id_is_told_apart_as_before():
    feed = "https://www.hansel.fi/fi/tiedotteet/rss"
    (article,) = _articles(feed, [("Tiedote", "https://www.hansel.fi/t/1", "")])

    assert article["guid"] == ""
    assert article_id(article) == legacy_article_id(article)


def test_an_article_stored_by_an_earlier_release_is_not_stored_again():
    (article,) = _articles(
        "https://www.hs.fi/rss/tuoreimmat.xml",
        [("Otsikko", "https://www.hs.fi/art-1.html", "hs-1")],
    )
    old_id, new_id = legacy_article_id(article), article_id(article)
    assert old_id != new_id

    with patch("tasks.article_processor.requests") as mock_requests:
        mock_requests.head.side_effect = lambda url, **_: type(
            "R", (), {"status_code": 200 if url.endswith(old_id) else 404}
        )()
        stored = ArticleProcessor().store_article(article)

    assert stored is False
    mock_requests.post.assert_not_called()


def test_a_new_article_is_stored_under_the_id_of_its_feed_entry():
    (article,) = _articles(
        "https://www.hs.fi/rss/tuoreimmat.xml",
        [("Otsikko", "https://www.hs.fi/art-1.html", "hs-1")],
    )

    with (
        patch("tasks.article_processor.requests") as mock_requests,
        patch("tasks.article_processor.get_redis_client", return_value=None),
    ):
        mock_requests.head.return_value.status_code = 404
        mock_requests.post.return_value.status_code = 201
        stored = ArticleProcessor().store_article(article)

    assert stored is True
    assert mock_requests.post.call_args.kwargs["json"]["_id"] == article_id(article)


def test_two_sites_under_one_suffix_are_two_sites():
    (a,) = _articles("https://a.ne.jp/feed", [("One", "https://a.ne.jp/1", "1")])
    (b,) = _articles("https://b.ne.jp/feed", [("Two", "https://b.ne.jp/1", "1")])

    assert article_id(a) != article_id(b)


def test_www_does_not_make_another_site():
    (a,) = _articles("https://x.example/f", [("One", "https://www.x.example/1", "1")])
    (b,) = _articles("https://x.example/g", [("One", "https://x.example/1", "1")])

    assert article_id(a) == article_id(b)


def test_an_answer_that_does_not_tell_stores_nothing():
    (article,) = _articles(
        "https://www.hs.fi/rss/tuoreimmat.xml",
        [("Otsikko", "https://www.hs.fi/art-1.html", "hs-1")],
    )
    old_id = legacy_article_id(article)

    with patch("tasks.article_processor.requests") as mock_requests:
        mock_requests.head.side_effect = lambda url, **_: type(
            "R", (), {"status_code": 503 if url.endswith(old_id) else 404}
        )()
        stored = ArticleProcessor().store_article(article)

    assert stored is False
    mock_requests.post.assert_not_called()


def test_a_malformed_link_does_not_stop_the_article():
    article = {
        "title": "One",
        "link": "https://[bad",
        "feed_url": "https://x.example/feed",
        "guid": "1",
    }
    (other,) = _articles(
        "https://x.example/feed", [("One", "https://x.example/1", "1")]
    )

    assert article_id(article) == article_id(other)  # the feed's host stands in


def test_an_article_stored_meanwhile_is_not_new():
    (article,) = _articles(
        "https://www.hs.fi/rss/tuoreimmat.xml",
        [("Otsikko", "https://www.hs.fi/art-1.html", "hs-1")],
    )

    with (
        patch("tasks.article_processor.requests") as mock_requests,
        patch("tasks.article_processor.get_redis_client") as redis,
    ):
        mock_requests.head.return_value.status_code = 404
        mock_requests.post.return_value.status_code = 409
        stored = ArticleProcessor().store_article(article)

    assert stored is False
    redis.assert_not_called()
