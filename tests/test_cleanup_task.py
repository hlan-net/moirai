"""Unit tests for paginated article cleanup in tasks/cleanup_task.py."""

import datetime
import json
from unittest.mock import MagicMock, patch

import pytest
import requests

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


# --- automatic Events (#378) --------------------------------------------------


def _event_issue(doc_id: str, last_days_ago: float, **changes) -> dict:
    """An Issue as tasks.event_issues makes it for an event group."""
    links = [f"http://news/{doc_id}-1", f"http://news/{doc_id}-2"]
    issue = {
        "_id": doc_id,
        "_rev": "1-a",
        "type": "issue",
        "origin": "event_group",
        "title": "Storm",
        "description": "",
        "kind": "event",
        "status": "active",
        "public": False,
        "created_at": (NOW - datetime.timedelta(days=last_days_ago)).isoformat(),
        "members": [{"type": "article", "id": link} for link in links],
        "event": {
            "title": "Storm",
            "articles": [{"id": f"a{n}", "link": link} for n, link in enumerate(links)],
            "last_published": (
                NOW - datetime.timedelta(days=last_days_ago)
            ).isoformat(),
        },
    }
    issue.update(changes)
    return issue


@patch("tasks.cleanup_task.delete_doc", return_value=True)
def test_an_automatic_event_does_not_keep_its_articles(mock_delete) -> None:
    deleted, kept, links = cleanup_task._process_issues(
        [_event_issue("e", 5)], set(), NOW, 30
    )

    assert (deleted, kept, links) == (0, 1, set())
    mock_delete.assert_not_called()


@patch("tasks.cleanup_task.delete_doc", return_value=True)
def test_an_automatic_event_goes_when_its_last_article_has_expired(mock_delete) -> None:
    issues = [_event_issue("old", 31), _event_issue("young", 29)]

    deleted, kept, links = cleanup_task._process_issues(issues, set(), NOW, 30)

    assert (deleted, kept, links) == (1, 1, set())
    mock_delete.assert_called_once_with("issues", "old", "1-a")


@patch("tasks.cleanup_task.delete_doc", return_value=True)
def test_the_limit_of_an_automatic_event_is_the_article_limit(mock_delete) -> None:
    deleted, _kept, _links = cleanup_task._process_issues(
        [_event_issue("e", 10)], set(), NOW, 7
    )

    assert deleted == 1


@pytest.mark.parametrize(
    "change",
    [
        {"title": "The storm of November"},
        {"description": "Mine"},
        {"public": True},
        {"status": "closed"},
    ],
)
@patch("tasks.cleanup_task.delete_doc", return_value=True)
def test_an_event_a_person_took_over_keeps_its_articles(mock_delete, change) -> None:
    issue = _event_issue("e", 40, **change)

    deleted, kept, links = cleanup_task._process_issues([issue], set(), NOW, 30)

    assert (deleted, kept) == (0, 1)
    assert links == {"http://news/e-1", "http://news/e-2"}
    mock_delete.assert_not_called()


@patch("tasks.cleanup_task.delete_doc", return_value=True)
def test_an_event_a_person_lengthened_is_kept_as_a_trend_is(mock_delete) -> None:
    issue = _event_issue("e", 400, kind="trend")

    deleted, kept, links = cleanup_task._process_issues([issue], set(), NOW, 30)

    assert (deleted, kept) == (0, 1)
    assert links == {"http://news/e-1", "http://news/e-2"}


@patch("tasks.cleanup_task.delete_doc", return_value=True)
def test_an_automatic_event_in_a_trend_keeps_its_articles(mock_delete) -> None:
    event = _event_issue("e", 40)
    trend = {
        "_id": "t",
        "type": "issue",
        "kind": "trend",
        "members": [{"type": "issue", "id": "e"}],
    }
    issues = [event, trend]
    linked = cleanup_task._collect_linked_issue_ids(issues)

    deleted, kept, links = cleanup_task._process_issues(issues, linked, NOW, 30)

    assert (deleted, kept) == (0, 2)
    assert links == {"http://news/e-1", "http://news/e-2"}
    mock_delete.assert_not_called()


def test_a_trend_of_the_linking_does_not_keep_its_events_or_their_articles() -> None:
    """A third of the Events are in such a Trend (#393)."""
    event = _event_issue("e", 40)
    trend = {
        "_id": "t",
        "type": "issue",
        "kind": "trend",
        "origin": "trend_link",
        "members": [{"type": "issue", "id": "e"}],
    }
    issues = [event, trend]
    linked = cleanup_task._collect_linked_issue_ids(issues)

    with patch("tasks.cleanup_task._archive_event", return_value=True) as archive:
        deleted, kept, links = cleanup_task._process_issues(
            issues, linked, NOW, 30, 365
        )

    assert linked == set()
    assert (deleted, kept) == (0, 2)  # the Event is archived, the Trend stays
    assert links == set()
    archive.assert_called_once()


@patch("tasks.cleanup_task.delete_doc", return_value=True)
def test_an_event_made_by_a_person_is_kept_for_a_year_as_before(mock_delete) -> None:
    by_hand = _event_issue("e", 40, origin=None)
    del by_hand["event"]

    deleted, kept, links = cleanup_task._process_issues([by_hand], set(), NOW, 30)

    assert (deleted, kept) == (0, 1)
    assert links == {"http://news/e-1", "http://news/e-2"}


@patch("tasks.cleanup_task.delete_doc", return_value=True)
def test_an_automatic_event_without_a_time_goes_by_when_it_was_made(
    mock_delete,
) -> None:
    issue = _event_issue("e", 40)
    del issue["event"]["last_published"]

    deleted, _kept, _links = cleanup_task._process_issues([issue], set(), NOW, 30)

    assert deleted == 1


@patch("tasks.cleanup_task.delete_doc", return_value=False)
def test_an_automatic_event_that_could_not_be_deleted_keeps_its_articles(
    mock_delete,
) -> None:
    deleted, kept, links = cleanup_task._process_issues(
        [_event_issue("e", 40)], set(), NOW, 30
    )

    assert (deleted, kept) == (0, 1)
    assert links == {"http://news/e-1", "http://news/e-2"}


@patch("tasks.cleanup_task.delete_doc", return_value=False)
def test_an_old_event_made_by_a_person_that_could_not_be_deleted_keeps_its_articles(
    mock_delete,
) -> None:
    by_hand = _event_issue("e", 400, origin=None)
    del by_hand["event"]

    deleted, kept, links = cleanup_task._process_issues([by_hand], set(), NOW, 30)

    mock_delete.assert_called_once()
    assert (deleted, kept) == (0, 1)
    assert links == {"http://news/e-1", "http://news/e-2"}


@patch("tasks.cleanup_task.iter_doc_pages")
@patch("tasks.cleanup_task.get_all_docs")
def test_the_articles_of_an_event_that_could_not_be_deleted_are_not_deleted(
    mock_issues, mock_pages, monkeypatch
) -> None:
    monkeypatch.setenv("ARTICLE_EXPIRATION_DAYS", "30")
    monkeypatch.setenv("EVENT_ARCHIVE_DAYS", "0")  # no archive: gone with them
    mock_issues.return_value = [_event_issue("e", 31)]
    article = {
        "_id": "a0",
        "_rev": "1-a",
        "link": "http://news/e-1",
        "published": (NOW - datetime.timedelta(days=32)).isoformat(),
    }
    mock_pages.return_value = iter([[article]])

    with patch("tasks.cleanup_task.delete_doc", return_value=False) as mock_delete:
        cleanup_task.run_cleanup()

    assert [made.args[:2] for made in mock_delete.call_args_list] == [("issues", "e")]


@patch("tasks.cleanup_task.delete_doc", return_value=True)
@patch("tasks.cleanup_task.iter_doc_pages")
@patch("tasks.cleanup_task.get_all_docs")
def test_the_articles_of_an_expired_automatic_event_are_deleted_with_it(
    mock_issues, mock_pages, mock_delete, monkeypatch
) -> None:
    monkeypatch.setenv("ARTICLE_EXPIRATION_DAYS", "30")
    monkeypatch.setenv("EVENT_ARCHIVE_DAYS", "0")  # no archive: gone with them
    mock_issues.return_value = [_event_issue("e", 31)]
    article = {
        "_id": "a0",
        "_rev": "1-a",
        "link": "http://news/e-1",
        "published": (NOW - datetime.timedelta(days=32)).isoformat(),
    }
    mock_pages.return_value = iter([[article]])

    cleanup_task.run_cleanup()

    assert [made.args[:2] for made in mock_delete.call_args_list] == [
        ("issues", "e"),
        ("articles", "a0"),
    ]


# --- the archive of automatic Events (#532) ------------------------------------


def _written(status: int = 201) -> MagicMock:
    return MagicMock(status_code=status)


@patch("tasks.cleanup_task.get_couchdb_uri", return_value="http://db/")
@patch("tasks.cleanup_task.requests.put")
@patch("tasks.cleanup_task.delete_doc", return_value=True)
def test_an_automatic_event_outlives_its_articles(mock_delete, mock_put, _uri) -> None:
    mock_put.return_value = _written()

    deleted, kept, links = cleanup_task._process_issues(
        [_event_issue("e", 31)], set(), NOW, 30, 365
    )

    assert (deleted, kept) == (0, 1)
    assert links == set()  # it does not keep its articles
    mock_delete.assert_not_called()
    (made,) = mock_put.call_args_list
    assert made.args == ("http://db/issues/e",)
    doc = made.kwargs["json"]
    assert doc["_rev"] == "1-a"  # refused if the Event changed meanwhile
    assert doc["event"]["archived_at"] == NOW.isoformat()
    assert doc["event"]["articles"] == _event_issue("e", 31)["event"]["articles"]
    assert doc["history"] == [{"at": NOW.isoformat(), "what": "archived"}]


@patch("tasks.cleanup_task.requests.put")
@patch("tasks.cleanup_task.delete_doc", return_value=True)
def test_an_archived_event_is_marked_once(mock_delete, mock_put) -> None:
    issue = _event_issue("e", 60)
    issue["event"]["archived_at"] = (NOW - datetime.timedelta(days=29)).isoformat()

    deleted, kept, _ = cleanup_task._process_issues([issue], set(), NOW, 30, 365)

    assert (deleted, kept) == (0, 1)
    mock_put.assert_not_called()
    mock_delete.assert_not_called()


@patch("tasks.cleanup_task.requests.put")
@patch("tasks.cleanup_task.delete_doc", return_value=True)
def test_an_archived_event_goes_at_the_archive_limit(mock_delete, mock_put) -> None:
    deleted, kept, _ = cleanup_task._process_issues(
        [_event_issue("e", 366)], set(), NOW, 30, 365
    )

    assert (deleted, kept) == (1, 0)
    mock_put.assert_not_called()


@pytest.mark.parametrize("archive_days", [0, 30])
@patch("tasks.cleanup_task.requests.put")
@patch("tasks.cleanup_task.delete_doc", return_value=True)
def test_an_archive_no_longer_than_the_article_limit_is_none(
    mock_delete, mock_put, archive_days
) -> None:
    deleted, _, _ = cleanup_task._process_issues(
        [_event_issue("e", 31)], set(), NOW, 30, archive_days
    )

    assert deleted == 1
    mock_put.assert_not_called()


@pytest.mark.parametrize(
    "answer",
    [_written(409), requests.exceptions.ConnectionError("down")],
    ids=["changed-meanwhile", "unreachable"],
)
@patch("tasks.cleanup_task.get_couchdb_uri", return_value="http://db/")
@patch("tasks.cleanup_task.requests.put")
@patch("tasks.cleanup_task.delete_doc", return_value=True)
def test_an_event_whose_mark_was_refused_is_kept_for_the_next_run(
    mock_delete, mock_put, _uri, answer
) -> None:
    mock_put.side_effect = [answer]

    deleted, kept, _ = cleanup_task._process_issues(
        [_event_issue("e", 31)], set(), NOW, 30, 365
    )

    assert (deleted, kept) == (0, 1)
    mock_delete.assert_not_called()


@patch("tasks.cleanup_task.get_couchdb_uri", return_value="http://db/")
@patch("tasks.cleanup_task.requests.put")
@patch("tasks.cleanup_task.delete_doc", return_value=True)
@patch("tasks.cleanup_task.iter_doc_pages")
@patch("tasks.cleanup_task.get_all_docs")
def test_by_default_the_event_stays_and_its_articles_go(
    mock_issues, mock_pages, mock_delete, mock_put, _uri, monkeypatch
) -> None:
    monkeypatch.setenv("ARTICLE_EXPIRATION_DAYS", "30")
    monkeypatch.delenv("EVENT_ARCHIVE_DAYS", raising=False)
    mock_put.return_value = _written()
    mock_issues.return_value = [_event_issue("e", 31)]
    article = {
        "_id": "a0",
        "_rev": "1-a",
        "link": "http://news/e-1",
        "published": (NOW - datetime.timedelta(days=32)).isoformat(),
    }
    mock_pages.return_value = iter([[article]])

    cleanup_task.run_cleanup()

    assert [made.args[:2] for made in mock_delete.call_args_list] == [
        ("articles", "a0")
    ]
    assert mock_put.call_count == 1


def test_the_archive_limit_is_a_year_unless_set(monkeypatch) -> None:
    from api.db_config import get_event_archive_days

    monkeypatch.delenv("EVENT_ARCHIVE_DAYS", raising=False)
    assert get_event_archive_days() == 365
    monkeypatch.setenv("EVENT_ARCHIVE_DAYS", "0")
    assert get_event_archive_days() == 0
    monkeypatch.setenv("EVENT_ARCHIVE_DAYS", "90")
    assert get_event_archive_days() == 90


@pytest.mark.parametrize("value", ["soon", "-1", "1.5", str(10**12)])
def test_an_invalid_archive_limit_is_logged(monkeypatch, caplog, value) -> None:
    from api.db_config import get_event_archive_days

    monkeypatch.setenv("EVENT_ARCHIVE_DAYS", value)
    with caplog.at_level("WARNING"):
        assert get_event_archive_days() == 365
    assert "EVENT_ARCHIVE_DAYS" in caplog.text


# --- a read of the Issues that fails ------------------------------------------


def _old_article() -> dict:
    return {
        "_id": "a0",
        "_rev": "1-a",
        "link": "http://news/held",
        "published": (NOW - datetime.timedelta(days=400)).isoformat(),
    }


@pytest.mark.parametrize(
    "answer",
    [
        MagicMock(status_code=503),
        requests.exceptions.ReadTimeout("slow"),
        MagicMock(status_code=200, **{"json.side_effect": ValueError("cut off")}),
    ],
    ids=["http-503", "timeout", "unreadable"],
)
@patch("tasks.cleanup_task.get_couchdb_uri", return_value="http://db/")
def test_nothing_is_deleted_when_the_issues_cannot_be_read(mock_uri, answer) -> None:
    """An answer that failed is not an empty database: with no Issues known,
    every old article would look unheld and be deleted."""
    get = {"side_effect": answer} if isinstance(answer, Exception) else {}
    with (
        patch("tasks.cleanup_task.requests.get", return_value=answer, **get),
        patch(
            "tasks.cleanup_task.iter_doc_pages", return_value=iter([[_old_article()]])
        ) as pages,
        patch("tasks.cleanup_task.delete_doc", return_value=True) as delete,
    ):
        cleanup_task.run_cleanup()

    delete.assert_not_called()
    pages.assert_not_called()


@patch("tasks.cleanup_task.get_couchdb_uri", return_value="http://db/")
@patch("tasks.cleanup_task.requests.get")
def test_an_empty_issues_database_is_read_as_empty(mock_get, mock_uri) -> None:
    mock_get.return_value = MagicMock(status_code=200)
    mock_get.return_value.json.return_value = {"rows": []}

    assert cleanup_task.get_all_docs("issues") == []
