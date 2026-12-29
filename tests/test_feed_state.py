"""Backoff of feeds that have nothing new (#414) and the health of a feed (#416)."""

import os
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

os.environ.setdefault("ADMIN_PASSWORD", "test_password")

import pytest  # noqa: E402

from tasks.feed_state import (  # noqa: E402
    apply_fetch_outcome,
    backoff_cap,
    clear_backoff,
    is_due,
    modify_registry,
    next_weekly_check,
    parse_time,
)
from tasks.fetch_feed_task import (  # noqa: E402
    CONTENT_FAILED,
    CONTENT_STORED,
    CONTENT_UNCHANGED,
    FetchFeedTask,
)
from tasks.scheduler import _process_feeds  # noqa: E402

# A Wednesday.
NOW = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)
TEN_MIN = timedelta(minutes=10)
SIX_H = timedelta(hours=6)


def _empty(doc: dict, now: datetime = NOW, cap: timedelta = SIX_H) -> datetime:
    apply_fetch_outcome(doc, 0, now, TEN_MIN, cap)
    return parse_time(doc.get("next_fetch_at"))


# --- the streak and next_fetch_at -------------------------------------------


def test_each_empty_fetch_doubles_the_runs_skipped() -> None:
    doc: dict = {}
    waits = [_empty(doc) - NOW for _ in range(5)]
    # Skip 1, 2, 4, 8, 16 runs: fetched again after 2, 3, 5, 9, 17 intervals.
    assert waits == [TEN_MIN * n for n in (2, 3, 5, 9, 17)]
    assert doc["empty_streak"] == 5
    assert doc["empty_since"] == NOW.isoformat()


def test_the_wait_stops_at_the_cap() -> None:
    doc: dict = {"empty_streak": 20, "empty_since": NOW.isoformat()}
    assert _empty(doc) - NOW == SIX_H


def test_a_new_article_resets_the_streak() -> None:
    doc: dict = {}
    for _ in range(3):
        _empty(doc)
    assert apply_fetch_outcome(doc, 2, NOW, TEN_MIN, SIX_H) is True
    assert "empty_streak" not in doc
    assert "next_fetch_at" not in doc
    assert "empty_since" not in doc
    assert doc["last_new_article_at"] == NOW.isoformat()
    assert is_due(doc, NOW)


def test_a_manual_fetch_resets_the_streak_even_when_empty() -> None:
    doc: dict = {}
    for _ in range(3):
        _empty(doc)
    apply_fetch_outcome(doc, 0, NOW, TEN_MIN, SIX_H, manual=True)
    assert "empty_streak" not in doc
    assert is_due(doc, NOW)


def test_a_cap_of_zero_turns_the_backoff_off() -> None:
    doc: dict = {}
    assert _empty(doc, cap=timedelta(0)) is None
    assert is_due(doc, NOW)


def test_a_feed_silent_for_thirty_days_is_checked_weekly() -> None:
    doc: dict = {
        "empty_streak": 400,
        "empty_since": (NOW - timedelta(days=31)).isoformat(),
    }
    next_fetch = _empty(doc)
    # Wednesday noon -> the coming Monday 00:00 UTC.
    assert next_fetch == datetime(2026, 12, 7, tzinfo=timezone.utc)


def test_the_weekly_check_is_the_night_between_sunday_and_monday() -> None:
    sunday_late = datetime(2026, 12, 6, 23, 30, tzinfo=timezone.utc)
    assert next_weekly_check(sunday_late) == datetime(2026, 12, 7, tzinfo=timezone.utc)
    monday_early = datetime(2026, 12, 7, 0, 5, tzinfo=timezone.utc)
    assert next_weekly_check(monday_early) == datetime(
        2026, 12, 14, tzinfo=timezone.utc
    )


def test_is_due() -> None:
    assert is_due({}, NOW)
    assert is_due({"next_fetch_at": "not a time"}, NOW)
    assert not is_due({"next_fetch_at": (NOW + TEN_MIN).isoformat()}, NOW)
    # A run that starts a few seconds early still fetches.
    assert is_due({"next_fetch_at": (NOW + timedelta(seconds=20)).isoformat()}, NOW)


def test_an_edit_clears_the_backoff() -> None:
    doc = {"empty_streak": 3, "next_fetch_at": NOW.isoformat(), "title": "x"}
    assert clear_backoff(doc) is True
    assert doc == {"title": "x"}
    assert clear_backoff(doc) is False


@pytest.mark.parametrize(
    "raw, hours", [("", 6), ("2.5", 2.5), ("0", 0), ("-1", 0), ("x", 6)]
)
def test_the_cap_from_the_environment(monkeypatch, raw: str, hours: float) -> None:
    monkeypatch.setenv("FEED_BACKOFF_MAX_HOURS", raw)
    assert backoff_cap() == timedelta(hours=hours)


# --- last_article_at (#416) --------------------------------------------------


def test_last_article_at_moves_forward_only() -> None:
    doc: dict = {}
    apply_fetch_outcome(
        doc, 1, NOW, TEN_MIN, SIX_H, newest_published="2026-12-01T08:00:00+02:00"
    )
    assert doc["last_article_at"] == "2026-12-01T06:00:00+00:00"
    apply_fetch_outcome(
        doc, 1, NOW, TEN_MIN, SIX_H, newest_published="2026-11-20T08:00:00+00:00"
    )
    assert doc["last_article_at"] == "2026-12-01T06:00:00+00:00"


# --- the registry write -------------------------------------------------------


def test_modify_registry_retries_a_conflict() -> None:
    reads = [MagicMock(status_code=200), MagicMock(status_code=200)]
    for i, r in enumerate(reads):
        r.json.return_value = {"_id": "f", "_rev": f"{i}-a"}
    writes = [MagicMock(status_code=409), MagicMock(status_code=201)]
    with (
        patch("tasks.feed_state.requests.get", side_effect=reads),
        patch("tasks.feed_state.requests.put", side_effect=writes) as put,
    ):
        assert modify_registry("f", lambda d: d.update(x=1) or True) is True
    assert put.call_args.kwargs["json"]["_rev"] == "1-a"


def test_modify_registry_does_not_write_without_a_change() -> None:
    read = MagicMock(status_code=200)
    read.json.return_value = {"_id": "f"}
    with (
        patch("tasks.feed_state.requests.get", return_value=read),
        patch("tasks.feed_state.requests.put") as put,
    ):
        assert modify_registry("f", lambda d: False) is True
    put.assert_not_called()


# --- the scheduler ------------------------------------------------------------


def test_the_scheduler_skips_feeds_that_are_not_due() -> None:
    later = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    rows = [
        {"doc": {"_id": "due", "url": "https://a.example/rss"}},
        {
            "doc": {
                "_id": "wait",
                "url": "https://b.example/rss",
                "next_fetch_at": later,
            }
        },
    ]
    listing = MagicMock(status_code=200)
    listing.json.return_value = {"rows": rows}
    fetched: list[str] = []

    def fake_fetch(self) -> None:
        fetched.append(self.feed_id)

    with (
        patch("tasks.scheduler.requests.get", return_value=listing),
        patch("tasks.scheduler.add_scheduler_log"),
        patch.object(FetchFeedTask, "fetch_url", fake_fetch),
    ):
        result = _process_feeds("http://couchdb/feeds/_all_docs")

    assert fetched == ["due"]
    assert result == {"total": 2, "started": 1, "skipped": 0, "not_due": 1}


# --- the fetch task -----------------------------------------------------------


def _task(manual: bool = False) -> FetchFeedTask:
    return FetchFeedTask(
        "feed-1", "https://a.example/rss", "https://a.example/rss", manual=manual
    )


def _ok(text: str) -> MagicMock:
    res = MagicMock(status_code=200, text=text, url="https://a.example/rss")
    res.headers = {}
    return res


RSS = """<?xml version="1.0"?><rss version="2.0"><channel><title>A</title>
<item><title>One</title><link>https://a.example/1</link></item></channel></rss>"""
EMPTY_RSS = """<?xml version="1.0"?><rss version="2.0"><channel><title>A</title>
</channel></rss>"""


@pytest.mark.parametrize(
    "stored, manual, expected",
    [
        (CONTENT_UNCHANGED, False, [((("feed-1", 0),), {"manual": False})]),
        (CONTENT_STORED, False, []),
        (CONTENT_STORED, True, [((("feed-1", 0),), {"manual": True})]),
        # The body could not be stored: nothing is known, no outcome.
        (CONTENT_FAILED, False, []),
        (CONTENT_FAILED, True, [((("feed-1", 0),), {"manual": True})]),
    ],
)
def test_who_records_the_outcome_of_a_200(stored, manual, expected) -> None:
    """An unchanged body is empty; a changed one is left to the enrichment
    worker, except after a manual fetch, which resets; a body that could not
    be stored records nothing."""
    task = _task(manual)
    with (
        patch.object(task, "clear_fetch_error"),
        patch.object(task, "_update_registry"),
        patch.object(task, "_store_content", return_value=stored),
        patch("tasks.fetch_feed_task.record_fetch_outcome") as outcome,
    ):
        task.handle_response(_ok(RSS))
    assert [((c.args,), c.kwargs) for c in outcome.call_args_list] == [
        ((e[0][0],), e[1]) for e in expected
    ]


@pytest.mark.parametrize(
    "body, problem",
    [(RSS, None), (EMPTY_RSS, "no_entries"), ("<html><p>not a feed", "unparseable")],
)
def test_a_200_that_is_not_a_feed_with_entries_is_recorded(body, problem) -> None:
    task = _task()
    task.process_articles(body)
    assert task.parse_problem == problem

    doc = {"_id": "feed-1", "last_fetch_problem": "unparseable", "favicon_url": "x"}
    changed = task._apply_registry_update(doc, "", "https://a.example/rss", False)
    assert doc.get("last_fetch_problem") == problem
    assert changed is (problem != "unparseable")


def test_a_success_records_last_success_at() -> None:
    task = _task()
    read = MagicMock(status_code=200)
    read.json.return_value = {"_id": "feed-1", "last_fetch_error": "HTTP 500"}
    with (
        patch("tasks.fetch_feed_task.requests.get", return_value=read),
        patch("tasks.fetch_feed_task.requests.put") as put,
    ):
        task.clear_fetch_error()
    doc = put.call_args.kwargs["json"]
    assert "last_fetch_error" not in doc
    assert doc["last_success_at"] == doc["last_fetch_at"]


# --- the enrichment worker ----------------------------------------------------


def test_the_enrichment_worker_counts_new_articles() -> None:
    from tasks.enrichment_worker import EnrichmentWorker

    worker = EnrichmentWorker()
    articles = [
        {"published": "2026-12-01T10:00:00+00:00"},
        {"published": "2026-12-02T09:00:00+02:00"},
        {"published": "2026-12-03T10:00:00+00:00"},
    ]
    worker.processor = MagicMock()
    worker.processor.process_feed.return_value = ("A", articles)
    # The newest one was stored before: only the first two are new.
    worker.processor.store_article.side_effect = [True, True, False]
    with (
        patch.object(worker, "get_feed_category", return_value=None),
        patch.object(worker, "update_feed_title"),
        patch("tasks.enrichment_worker.record_fetch_outcome") as outcome,
    ):
        worker.process_feed_content(
            {"_id": "feed-1", "url": "https://a.example/rss", "body": "x"}
        )
    outcome.assert_called_once_with(
        "feed-1", 2, "2026-12-02T09:00:00+02:00", manual=False, fetched_at=None
    )


# --- the start-up backfill of last_article_at (#416) --------------------------


def test_the_backfill_reads_the_newest_article_of_each_address() -> None:
    from tasks import feed_state

    feeds = MagicMock(status_code=200)
    feeds.json.return_value = {
        "docs": [
            {
                "_id": "a",
                "url": "https://a.example/new",
                "original_url": "https://a.example/old",
            },
            {
                "_id": "b",
                "url": "https://b.example/rss",
                "original_url": "https://b.example/rss",
            },
        ]
    }

    def article(published: str | None) -> MagicMock:
        res = MagicMock(status_code=200)
        res.json.return_value = {
            "docs": [{"published": published}] if published else []
        }
        return res

    posts = [
        feeds,
        article("2026-11-30T10:00:00+00:00"),
        article("2026-12-01T10:00:00+00:00"),
        article(None),
    ]
    docs: dict[str, dict] = {"a": {"_id": "a"}, "b": {"_id": "b"}}

    def fake_modify(feed_id, change):
        change(docs[feed_id])
        return True

    with (
        patch("tasks.feed_state.requests.post", side_effect=posts) as post,
        patch("tasks.feed_state.modify_registry", side_effect=fake_modify),
    ):
        assert feed_state.backfill_last_article_at() == 2

    assert docs["a"]["last_article_at"] == "2026-12-01T10:00:00+00:00"
    # No stored article: none within the time articles are kept.
    assert docs["b"] == {"_id": "b", "last_article_at": None}
    # b's two addresses are the same: one query.
    assert post.call_count == 4
    assert post.call_args_list[1].kwargs["json"]["sort"] == [
        {"feed_url": "desc"},
        {"published": "desc"},
    ]


def test_the_backfill_skips_a_feed_when_an_article_query_fails() -> None:
    from tasks import feed_state

    feeds = MagicMock(status_code=200)
    feeds.json.return_value = {"docs": [{"_id": "a", "url": "https://a.example/rss"}]}
    with (
        patch(
            "tasks.feed_state.requests.post",
            side_effect=[feeds, MagicMock(status_code=500)],
        ),
        patch("tasks.feed_state.modify_registry") as modify,
    ):
        assert feed_state.backfill_last_article_at() == 0
    modify.assert_not_called()


def test_the_backfill_never_raises() -> None:
    import requests as real_requests

    from tasks import feed_state

    with patch(
        "tasks.feed_state.requests.post",
        side_effect=real_requests.exceptions.ConnectionError("down"),
    ):
        assert feed_state.backfill_last_article_at() == 0


def test_a_body_stored_by_a_manual_fetch_keeps_its_reset_in_the_worker() -> None:
    """The worker records the outcome of a changed body; when a manual fetch
    stored it, the reset holds even if none of its articles is new."""
    from tasks.enrichment_worker import EnrichmentWorker

    worker = EnrichmentWorker()
    worker.processor = MagicMock()
    worker.processor.process_feed.return_value = ("A", [{"published": None}])
    worker.processor.store_article.return_value = False
    with (
        patch.object(worker, "get_feed_category", return_value=None),
        patch.object(worker, "update_feed_title"),
        patch("tasks.enrichment_worker.record_fetch_outcome") as outcome,
    ):
        worker.process_feed_content(
            {
                "_id": "feed-1",
                "url": "https://a.example/rss",
                "body": "x",
                "manual": True,
            }
        )
    outcome.assert_called_once_with("feed-1", 0, None, manual=True, fetched_at=None)


@pytest.mark.parametrize("manual", [False, True])
def test_the_stored_body_says_whether_a_manual_fetch_stored_it(manual) -> None:
    task = _task(manual)
    missing = MagicMock(status_code=404)
    written = MagicMock(status_code=201)
    with (
        patch("tasks.fetch_feed_task.requests.get", return_value=missing),
        patch("tasks.fetch_feed_task.requests.put", return_value=written) as put,
    ):
        result = task._store_content("feed-1", _ok(RSS), "https://a.example/rss", False)
    assert result == CONTENT_STORED
    assert put.call_args.kwargs["json"]["manual"] is manual


@pytest.mark.parametrize(
    "read, write, result",
    [
        (MagicMock(status_code=500), None, CONTENT_FAILED),
        (MagicMock(status_code=404), MagicMock(status_code=500), CONTENT_FAILED),
    ],
)
def test_a_body_that_cannot_be_stored_is_not_unchanged(read, write, result) -> None:
    task = _task()
    with (
        patch("tasks.fetch_feed_task.requests.get", return_value=read),
        patch("tasks.fetch_feed_task.requests.put", return_value=write),
    ):
        assert (
            task._store_content("feed-1", _ok(RSS), "https://a.example/rss", False)
            == result
        )


def test_a_304_records_success_and_outcome_in_one_write() -> None:
    task = _task()
    res = MagicMock(status_code=304)
    res.headers = {}
    with patch("tasks.fetch_feed_task.record_fetch_outcome") as outcome:
        task.handle_response(res)
    outcome.assert_called_once_with(
        "feed-1", 0, manual=False, fetched=True, server_interval_s=None
    )


def test_the_registry_update_retries_a_conflict_with_another_writer() -> None:
    """A write that loses to, say, the worker's outcome is redone on a fresh
    read, so the other writer's fields stay."""
    task = _task()
    first = MagicMock(status_code=200)
    first.json.return_value = {"_id": "feed-1", "_rev": "1", "favicon_url": "x"}
    second = MagicMock(status_code=200)
    second.json.return_value = {
        "_id": "feed-1",
        "_rev": "2",
        "favicon_url": "x",
        "empty_streak": 4,
    }
    with (
        patch("tasks.feed_state.requests.get", side_effect=[first, second]),
        patch(
            "tasks.feed_state.requests.put",
            side_effect=[MagicMock(status_code=409), MagicMock(status_code=201)],
        ) as put,
    ):
        task._update_registry("feed-1", "New title", "https://a.example/rss", False)
    written = put.call_args.kwargs["json"]
    assert written["title"] == "New title"
    assert written["empty_streak"] == 4
    assert written["_rev"] == "2"


def test_the_favicon_is_looked_up_once_across_retries() -> None:
    task = _task()
    reads = []
    for rev in ("1", "2"):
        r = MagicMock(status_code=200)
        r.json.return_value = {"_id": "feed-1", "_rev": rev}
        reads.append(r)
    with (
        patch("tasks.feed_state.requests.get", side_effect=reads),
        patch(
            "tasks.feed_state.requests.put",
            side_effect=[MagicMock(status_code=409), MagicMock(status_code=201)],
        ),
        patch(
            "tasks.fetch_feed_task.fetch_favicon_url", return_value="https://a/f.ico"
        ) as favicon,
    ):
        task._update_registry("feed-1", "", "https://a.example/rss", False)
    favicon.assert_called_once()


@pytest.mark.parametrize(
    "answer",
    [
        {"docs": "not a list"},
        {"docs": [None]},
        ValueError("not JSON"),
    ],
)
def test_the_backfill_skips_a_malformed_article_answer(answer) -> None:
    from tasks import feed_state

    feeds = MagicMock(status_code=200)
    feeds.json.return_value = {"docs": [{"_id": "a", "url": "https://a.example/rss"}]}
    bad = MagicMock(status_code=200)
    if isinstance(answer, Exception):
        bad.json.side_effect = answer
    else:
        bad.json.return_value = answer
    with (
        patch("tasks.feed_state.requests.post", side_effect=[feeds, bad]),
        patch("tasks.feed_state.modify_registry") as modify,
    ):
        assert feed_state.backfill_last_article_at() == 0
    modify.assert_not_called()


def test_the_backfill_goes_on_after_a_feed_that_raises() -> None:
    from tasks import feed_state

    feeds = MagicMock(status_code=200)
    feeds.json.return_value = {
        "docs": [{"_id": "a", "url": "https://a/"}, {"_id": "b", "url": "https://b/"}]
    }
    with (
        patch("tasks.feed_state.requests.post", return_value=feeds),
        patch("tasks.feed_state._backfill_feed", side_effect=[RuntimeError("x"), True]),
    ):
        assert feed_state.backfill_last_article_at() == 1


def test_a_malformed_feed_answer_does_not_stop_start_up() -> None:
    from tasks import feed_state

    bad = MagicMock(status_code=200)
    bad.json.side_effect = ValueError("not JSON")
    with patch("tasks.feed_state.requests.post", return_value=bad):
        assert feed_state.backfill_last_article_at() == 0


# --- the backfill while CouchDB builds the index it asks through (#543) -------


def _one_article(published: str) -> MagicMock:
    res = MagicMock(status_code=200)
    res.json.return_value = {"docs": [{"published": published}]}
    return res


def _feed_list(*ids: str) -> MagicMock:
    res = MagicMock(status_code=200)
    res.json.return_value = {
        "docs": [{"_id": i, "url": f"https://{i}.example/rss"} for i in ids]
    }
    return res


@pytest.mark.parametrize("error", ["ReadTimeout", "ConnectionError"])
def test_the_backfill_tries_again_when_the_article_query_times_out(
    error, caplog
) -> None:
    import logging

    import requests as real_requests

    from tasks import feed_state

    docs: dict[str, dict] = {"a": {"_id": "a"}}

    def fake_modify(feed_id, change):
        return change(docs[feed_id]) or True

    posts = [
        _feed_list("a"),
        getattr(real_requests.exceptions, error)("timed out"),
        _one_article("2026-12-01T10:00:00+00:00"),
    ]
    with (
        patch("tasks.feed_state.requests.post", side_effect=posts),
        patch("tasks.feed_state.modify_registry", side_effect=fake_modify),
        patch("tasks.feed_state.time.sleep") as sleep,
        caplog.at_level(logging.INFO, logger="tasks.feed_state"),
    ):
        assert feed_state.backfill_last_article_at() == 1

    assert docs["a"]["last_article_at"] == "2026-12-01T10:00:00+00:00"
    sleep.assert_called_once_with(feed_state.INDEX_RETRY_PAUSE)
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert not [r for r in caplog.records if r.exc_info]


def test_the_backfill_stops_when_the_article_query_keeps_timing_out(caplog) -> None:
    import logging

    import requests as real_requests

    from tasks import feed_state

    clock = iter(range(0, 10_000, 20))
    posts = [_feed_list("a", "b", "c")] + [
        real_requests.exceptions.ReadTimeout("timed out")
    ] * 50
    with (
        patch("tasks.feed_state.requests.post", side_effect=posts) as post,
        patch("tasks.feed_state.modify_registry") as modify,
        patch("tasks.feed_state.time.sleep"),
        patch("tasks.feed_state.time.monotonic", side_effect=lambda: next(clock)),
        caplog.at_level(logging.INFO, logger="tasks.feed_state"),
    ):
        assert feed_state.backfill_last_article_at() == 0

    modify.assert_not_called()
    # The feed list, then the first feed's query until the wait is used up:
    # the other two feeds are not asked.
    assert 2 <= post.call_count <= 1 + feed_state.INDEX_WAIT_SECONDS / 20
    warnings = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert len(warnings) == 1
    assert warnings[0].levelno == logging.WARNING
    assert "3 feeds are left" in warnings[0].getMessage()
    assert not [r for r in caplog.records if r.exc_info]


def test_the_backfill_counts_only_the_feeds_it_wrote() -> None:
    from tasks import feed_state

    # Another process wrote "a" between the feed list and this write.
    docs: dict[str, dict] = {
        "a": {"_id": "a", "last_article_at": "2026-12-02T10:00:00+00:00"},
        "b": {"_id": "b"},
    }

    def fake_modify(feed_id, change):
        return change(docs[feed_id]) or True

    posts = [
        _feed_list("a", "b"),
        _one_article("2026-12-01T10:00:00+00:00"),
        _one_article("2026-12-01T10:00:00+00:00"),
    ]
    with (
        patch("tasks.feed_state.requests.post", side_effect=posts),
        patch("tasks.feed_state.modify_registry", side_effect=fake_modify),
    ):
        assert feed_state.backfill_last_article_at() == 1

    assert docs["a"]["last_article_at"] == "2026-12-02T10:00:00+00:00"
    assert docs["b"]["last_article_at"] == "2026-12-01T10:00:00+00:00"


def test_record_fetch_outcome_with_fetched_writes_the_success_too() -> None:
    from tasks import feed_state

    doc = {"_id": "f", "last_fetch_error": "HTTP 500"}

    def fake_modify(feed_id, change):
        assert change(doc) is True
        return True

    with (
        patch("tasks.feed_state.modify_registry", side_effect=fake_modify) as modify,
        patch("tasks.feed_state._scheduler_interval", return_value=TEN_MIN),
    ):
        feed_state.record_fetch_outcome("f", 0, fetched=True)
    modify.assert_called_once()
    assert "last_fetch_error" not in doc
    assert doc["last_success_at"] == doc["last_fetch_at"]
    assert doc["empty_streak"] == 1


@pytest.mark.parametrize(
    "title, written",
    [
        ("", True),
        ("Pending Enrichment...", True),
        ("Unknown Feed", True),
        ("Mine", False),
    ],
)
def test_the_worker_sets_a_missing_title_conflict_safely(title, written) -> None:
    from tasks.enrichment_worker import EnrichmentWorker

    first = {"_id": "f", "_rev": "1", "title": title}
    fresh = {"_id": "f", "_rev": "2", "title": title, "empty_streak": 2}
    reads = [MagicMock(status_code=200), MagicMock(status_code=200)]
    reads[0].json.return_value = first
    reads[1].json.return_value = fresh
    puts = [MagicMock(status_code=409), MagicMock(status_code=201)]
    with (
        patch("tasks.feed_state.requests.get", side_effect=reads),
        patch("tasks.feed_state.requests.put", side_effect=puts) as put,
    ):
        EnrichmentWorker().update_feed_title("f", "Real Title")
    if written:
        # The lost write is redone on the fresh read, keeping its fields.
        assert put.call_count == 2
        assert put.call_args.kwargs["json"] == {**fresh, "title": "Real Title"}
    else:
        put.assert_not_called()


def test_the_scheduler_interval_is_read_once_per_cache_period() -> None:
    from tasks import feed_state

    with (
        patch.dict(feed_state._INTERVAL_CACHE, clear=True),
        patch.object(
            feed_state, "_read_scheduler_interval", return_value=TEN_MIN
        ) as read,
        patch("tasks.feed_state.time.monotonic", side_effect=[0.0, 10.0, 301.0]),
    ):
        assert feed_state._scheduler_interval() == TEN_MIN
        assert feed_state._scheduler_interval() == TEN_MIN
        assert read.call_count == 1
        feed_state._scheduler_interval()
        assert read.call_count == 2


@pytest.mark.parametrize("placeholder", ["Unknown Feed", ""])
def test_a_body_without_a_title_does_not_write_a_placeholder(placeholder) -> None:
    # An address that serves no feed (a web page) parses to "Unknown Feed":
    # writing it over the placeholder changed nothing, at every fetch.
    from tasks.enrichment_worker import EnrichmentWorker

    read = MagicMock(status_code=200)
    read.json.return_value = {"_id": "f", "_rev": "1-a", "title": "Unknown Feed"}
    with (
        patch("tasks.feed_state.requests.get", return_value=read),
        patch("tasks.feed_state.requests.put") as put,
    ):
        EnrichmentWorker().update_feed_title("f", placeholder)
    put.assert_not_called()
