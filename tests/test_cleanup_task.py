"""Unit tests for paginated article cleanup in tasks/cleanup_task.py."""

import datetime
import json
from unittest.mock import MagicMock, patch

import pytest

from tasks import cleanup_task


def _page(ids: list[str]) -> MagicMock:
    res = MagicMock(status_code=200)
    res.json.return_value = {
        "rows": [{"id": i, "doc": {"_id": i, "_rev": "1-a"}} for i in ids]
    }
    return res


@patch("tasks.cleanup_task.get_couchdb_uri", return_value="http://db/")
@patch("tasks.cleanup_task.requests.get")
def test_iter_doc_pages_pages_through_all_docs(mock_get, _uri) -> None:
    mock_get.side_effect = [_page(["a", "b"]), _page(["b", "c"]), _page(["c"])]

    pages = list(cleanup_task.iter_doc_pages("articles", page_size=2))

    assert [[d["_id"] for d in p] for p in pages] == [["a", "b"], ["c"]]
    assert "startkey" not in mock_get.call_args_list[0].kwargs["params"]
    assert mock_get.call_args_list[1].kwargs["params"]["startkey"] == json.dumps("b")
    assert mock_get.call_args_list[2].kwargs["params"]["startkey"] == json.dumps("c")


@patch("tasks.cleanup_task.get_couchdb_uri", return_value="http://db/")
@patch("tasks.cleanup_task.requests.get")
def test_iter_doc_pages_keeps_next_doc_when_last_was_deleted(mock_get, _uri) -> None:
    # "b" was deleted after the first page, so the next page starts at "c".
    mock_get.side_effect = [_page(["a", "b"]), _page(["c"])]

    pages = list(cleanup_task.iter_doc_pages("articles", page_size=2))

    assert [[d["_id"] for d in p] for p in pages] == [["a", "b"], ["c"]]


@patch("tasks.cleanup_task.get_couchdb_uri", return_value="http://db/")
@patch("tasks.cleanup_task.requests.get")
def test_iter_doc_pages_skips_design_docs_and_stops_on_error(mock_get, _uri) -> None:
    mock_get.side_effect = [
        _page(["_design/validation", "a"]),
        MagicMock(status_code=500),
    ]

    pages = list(cleanup_task.iter_doc_pages("articles", page_size=2))

    assert [[d["_id"] for d in p] for p in pages] == [["a"]]


@patch("tasks.cleanup_task._process_articles", return_value=1)
@patch("tasks.cleanup_task.iter_doc_pages")
@patch("tasks.cleanup_task.get_all_docs", return_value=[])
def test_run_cleanup_processes_articles_page_by_page(
    _issues, mock_pages, mock_process
) -> None:
    mock_pages.return_value = iter([[{"_id": "a"}], [{"_id": "b"}]])

    cleanup_task.run_cleanup()

    mock_pages.assert_called_once_with("articles")
    assert mock_process.call_count == 2


NOW = datetime.datetime(2026, 11, 29, tzinfo=datetime.timezone.utc)


def _article(doc_id: str, age_days: int, hours: int = 1) -> dict:
    published = NOW - datetime.timedelta(days=age_days, hours=hours)
    return {
        "_id": doc_id,
        "_rev": "1-a",
        "link": f"http://news/{doc_id}",
        "published": published.isoformat(),
    }


@patch("tasks.cleanup_task.delete_doc", return_value=True)
def test_process_articles_deletes_by_the_given_limit(mock_delete) -> None:
    articles = [_article("old", 10), _article("recent", 5)]

    deleted = cleanup_task._process_articles(articles, set(), NOW, 7)

    assert deleted == 1
    mock_delete.assert_called_once_with("articles", "old", "1-a")


@patch("tasks.cleanup_task.delete_doc", return_value=True)
def test_process_articles_keeps_an_article_a_kept_issue_refers_to(mock_delete) -> None:
    articles = [_article("referenced", 400)]

    deleted = cleanup_task._process_articles(
        articles, {"http://news/referenced"}, NOW, 7
    )

    assert deleted == 0
    mock_delete.assert_not_called()


@pytest.mark.parametrize(
    "value, expected",
    [(None, 30), ("7", 7), ("60", 60), ("", 30), ("0", 30), ("-5", 30), ("soon", 30)],
)
@patch("tasks.cleanup_task._process_articles", return_value=0)
@patch("tasks.cleanup_task.iter_doc_pages")
@patch("tasks.cleanup_task.get_all_docs", return_value=[])
def test_run_cleanup_reads_the_limit_from_the_environment(
    _issues, mock_pages, mock_process, monkeypatch, value, expected
) -> None:
    if value is None:
        monkeypatch.delenv("ARTICLE_EXPIRATION_DAYS", raising=False)
    else:
        monkeypatch.setenv("ARTICLE_EXPIRATION_DAYS", value)
    mock_pages.return_value = iter([[{"_id": "a"}]])

    cleanup_task.run_cleanup()

    assert mock_process.call_args.args[3] == expected


def test_ingestion_and_cleanup_share_the_limit(monkeypatch) -> None:
    from tasks.article_processor import ArticleProcessor

    monkeypatch.setenv("ARTICLE_EXPIRATION_DAYS", "14")

    assert ArticleProcessor().expiration_days == 14


@patch("tasks.cleanup_task.delete_doc", return_value=True)
def test_process_articles_uses_the_exact_age_like_ingestion(mock_delete) -> None:
    # Ingestion rejects an entry older than timedelta(days=limit); the cleanup
    # must not keep the same article until the next whole day.
    articles = [_article("just-over", 7, hours=1), _article("just-under", 6, hours=23)]

    deleted = cleanup_task._process_articles(articles, set(), NOW, 7)

    assert deleted == 1
    mock_delete.assert_called_once_with("articles", "just-over", "1-a")


@pytest.mark.parametrize("value", ["", "  ", "0", "soon", "1000000000"])
def test_an_invalid_limit_is_logged(monkeypatch, caplog, value) -> None:
    from api.db_config import get_article_expiration_days

    monkeypatch.setenv("ARTICLE_EXPIRATION_DAYS", value)

    with caplog.at_level("WARNING", logger="api.db_config"):
        assert get_article_expiration_days() == 30

    assert "ARTICLE_EXPIRATION_DAYS" in caplog.text


def test_an_unset_limit_is_the_default_without_a_warning(monkeypatch, caplog) -> None:
    from api.db_config import get_article_expiration_days

    monkeypatch.delenv("ARTICLE_EXPIRATION_DAYS", raising=False)

    with caplog.at_level("WARNING", logger="api.db_config"):
        assert get_article_expiration_days() == 30

    assert caplog.text == ""


def test_the_largest_limit_a_timedelta_holds_is_accepted(monkeypatch) -> None:
    from api.db_config import MAX_ARTICLE_EXPIRATION_DAYS, get_article_expiration_days

    monkeypatch.setenv("ARTICLE_EXPIRATION_DAYS", str(MAX_ARTICLE_EXPIRATION_DAYS))

    days = get_article_expiration_days()

    assert days == 999_999_999
    # Both readers build this; it must not overflow.
    assert datetime.timedelta(days=days).days == days


@patch("tasks.cleanup_task.delete_doc", return_value=True)
def test_a_limit_too_large_for_a_timedelta_does_not_break_the_cleanup(
    mock_delete, monkeypatch
) -> None:
    from api.db_config import get_article_expiration_days

    monkeypatch.setenv("ARTICLE_EXPIRATION_DAYS", "1000000000")

    deleted = cleanup_task._process_articles(
        [_article("old", 40)], set(), NOW, get_article_expiration_days()
    )

    assert deleted == 1
