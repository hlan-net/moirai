import time
import unittest
from datetime import datetime, timedelta, timezone

import pytest

from tasks.article_processor import ArticleProcessor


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


@pytest.fixture()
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
