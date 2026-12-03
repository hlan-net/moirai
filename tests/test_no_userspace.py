"""Moirai is one shared space (#438): nothing stores a userspace."""

from unittest.mock import patch


class TestStoreArticleWritesNoUserspace:
    def test_a_new_article_is_stored_without_one(self):
        """One shared space (#438): nothing is stamped on a new article."""
        from tasks.article_processor import ArticleProcessor

        article = {"title": "t", "link": "l", "feed_url": "f"}
        with (
            patch("tasks.article_processor.requests") as mock_requests,
            patch("tasks.article_processor.get_redis_client", return_value=None),
        ):
            mock_requests.head.return_value.status_code = 404
            mock_requests.post.return_value.status_code = 201
            ArticleProcessor().store_article(article)
        assert "userspace" not in mock_requests.post.call_args.kwargs["json"]
