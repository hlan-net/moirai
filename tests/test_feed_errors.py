"""Failing feeds, Retry-After and the server's own interval (#415)."""

import os
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

os.environ.setdefault("ADMIN_PASSWORD", "test_password")

import pytest  # noqa: E402

from tasks.feed_state import (  # noqa: E402
    MAX_RETRY_AFTER,
    DUE_SLACK,
    MAX_SERVER_INTERVAL,
    apply_fetch_error,
    apply_fetch_outcome,
    apply_fetch_success,
    clear_backoff,
    is_due,
    parse_retry_after,
    parse_time,
    server_interval,
    store_server_interval,
)
from tasks.fetch_feed_task import FetchFeedTask  # noqa: E402

NOW = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)
TEN_MIN = timedelta(minutes=10)
SIX_H = timedelta(hours=6)


def _next(doc: dict) -> timedelta:
    return parse_time(doc["next_fetch_at"]) - NOW


# --- Retry-After --------------------------------------------------------------


@pytest.mark.parametrize(
    "value, wait",
    [
        ("120", timedelta(seconds=120)),
        ("Wed, 02 Dec 2026 13:30:00 GMT", timedelta(minutes=90)),
        ("Wed, 02 Dec 2026 11:00:00 GMT", timedelta(0)),
        (None, None),
        ("", None),
        ("soon", None),
        ("-5", None),
        # Too large to compute, or beyond the bound: the bound.
        ("9" * 400, MAX_RETRY_AFTER),
        ("99999999", MAX_RETRY_AFTER),
        ("Fri, 01 Jan 2100 00:00:00 GMT", MAX_RETRY_AFTER),
    ],
)
def test_parse_retry_after(value, wait) -> None:
    assert parse_retry_after(value, NOW) == wait


def test_a_429_is_not_followed_by_a_request_before_retry_after() -> None:
    doc: dict = {}
    apply_fetch_error(doc, "HTTP 429", NOW, TEN_MIN, SIX_H, timedelta(hours=2))
    # The scheduler's slack is added, so no run fetches before the time.
    assert _next(doc) == timedelta(hours=2) + DUE_SLACK
    assert doc["last_fetch_error"] == "HTTP 429"


@pytest.mark.parametrize("seconds", [5, 30, 120, 3600])
def test_no_run_is_due_before_retry_after(seconds) -> None:
    doc: dict = {}
    wait = timedelta(seconds=seconds)
    apply_fetch_error(doc, "HTTP 503", NOW, TEN_MIN, timedelta(0), wait)
    assert not is_due(doc, NOW + wait - timedelta(microseconds=1))
    assert is_due(doc, NOW + wait)


def test_retry_after_is_bounded_to_a_day() -> None:
    doc: dict = {}
    apply_fetch_error(doc, "HTTP 503", NOW, TEN_MIN, SIX_H, timedelta(days=30))
    assert _next(doc) == MAX_RETRY_AFTER + DUE_SLACK


def test_retry_after_is_honoured_even_with_the_backoff_off() -> None:
    doc: dict = {}
    apply_fetch_error(doc, "HTTP 429", NOW, TEN_MIN, timedelta(0), timedelta(hours=1))
    assert _next(doc) == timedelta(hours=1) + DUE_SLACK


# --- the error streak -----------------------------------------------------------


def test_each_failure_in_a_row_doubles_the_wait_up_to_the_cap() -> None:
    doc: dict = {"empty_streak": 3}
    waits = []
    for _ in range(8):
        apply_fetch_error(doc, "timeout", NOW, TEN_MIN, SIX_H)
        waits.append(_next(doc))
    assert waits == [TEN_MIN * n for n in (1, 2, 4, 8, 16, 32)] + [SIX_H, SIX_H]
    assert doc["error_streak"] == 8
    # Failures do not touch the empty streak of #414.
    assert doc["empty_streak"] == 3


def test_a_success_ends_the_error_streak_and_keeps_the_latest_error_until_then() -> (
    None
):
    doc: dict = {}
    apply_fetch_error(doc, "HTTP 500", NOW, TEN_MIN, SIX_H)
    apply_fetch_error(doc, "HTTP 502", NOW, TEN_MIN, SIX_H)
    assert doc["last_fetch_error"] == "HTTP 502"
    apply_fetch_outcome(doc, 1, NOW, TEN_MIN, SIX_H)
    assert "error_streak" not in doc
    assert "next_fetch_at" not in doc


def test_without_a_cap_a_failure_waits_for_nothing() -> None:
    doc: dict = {"next_fetch_at": NOW.isoformat()}
    apply_fetch_error(doc, "HTTP 500", NOW, TEN_MIN, timedelta(0))
    assert "next_fetch_at" not in doc


def test_an_edit_clears_the_error_streak() -> None:
    doc = {"error_streak": 4, "next_fetch_at": NOW.isoformat()}
    clear_backoff(doc)
    assert doc == {}


# --- max-age and <ttl> ------------------------------------------------------------


@pytest.mark.parametrize(
    "cache_control, ttl, wait",
    [
        ("public, max-age=900", None, timedelta(minutes=15)),
        ("max-age=60", "30", timedelta(minutes=30)),
        (None, "60", timedelta(hours=1)),
        # An explicit "no wait" is zero; nothing named is None.
        ("no-cache, max-age=900", None, timedelta(0)),
        ("no-store", None, timedelta(0)),
        ("max-age=0", None, timedelta(0)),
        ("no-cache", "20", timedelta(minutes=20)),
        # Directives with a value are still recognised by name.
        ('no-cache="Set-Cookie", max-age=3600', None, timedelta(0)),
        ("max-age=3600, No-Store", None, timedelta(0)),
        ("MAX-AGE=600", None, timedelta(minutes=10)),
        ("max-age=abc", "x", None),
        ("public", None, None),
        (None, None, None),
        # Values too large to compute are the bound, not an error.
        ("max-age=" + "9" * 400, None, MAX_SERVER_INTERVAL),
        (None, "9" * 400, MAX_SERVER_INTERVAL),
        ("max-age=99999999", None, MAX_SERVER_INTERVAL),
    ],
)
def test_server_interval(cache_control, ttl, wait) -> None:
    assert server_interval(cache_control, ttl) == wait


def test_the_next_fetch_is_never_earlier_than_the_server_asks() -> None:
    doc: dict = {"server_interval_s": 3600}
    # A new article would put the feed on the next run; max-age holds it.
    apply_fetch_outcome(doc, 1, NOW, TEN_MIN, SIX_H)
    assert _next(doc) == timedelta(hours=1)
    # A longer backoff wins over a shorter max-age.
    doc = {"server_interval_s": 60, "empty_streak": 10, "empty_since": NOW.isoformat()}
    apply_fetch_outcome(doc, 0, NOW, TEN_MIN, SIX_H)
    assert _next(doc) == SIX_H


def test_a_server_interval_of_a_year_is_bounded() -> None:
    doc: dict = {"server_interval_s": 365 * 24 * 3600}
    apply_fetch_outcome(doc, 1, NOW, TEN_MIN, SIX_H)
    assert _next(doc) == MAX_SERVER_INTERVAL


# --- the fetch task -----------------------------------------------------------


def _task() -> FetchFeedTask:
    return FetchFeedTask("feed-1", "https://a.example/rss", "https://a.example/rss")


@pytest.mark.parametrize("status", [429, 503])
def test_a_429_or_503_passes_retry_after_on(status) -> None:
    task = _task()
    res = MagicMock(status_code=status)
    res.headers = {"Retry-After": "300"}
    with patch("tasks.fetch_feed_task.record_fetch_error", return_value=True) as rec:
        task.handle_response(res)
    rec.assert_called_once_with(
        "feed-1", f"HTTP {status}", retry_after=timedelta(seconds=300)
    )


def test_another_error_status_has_no_retry_after() -> None:
    task = _task()
    res = MagicMock(status_code=500)
    res.headers = {"Retry-After": "300"}
    with patch("tasks.fetch_feed_task.record_fetch_error", return_value=True) as rec:
        task.handle_response(res)
    rec.assert_called_once_with("feed-1", "HTTP 500", retry_after=None)


def test_a_connection_error_is_recorded() -> None:
    import requests

    task = _task()
    with (
        patch("tasks.fetch_feed_task.requests.put"),
        patch(
            "tasks.fetch_feed_task.requests.get",
            side_effect=requests.exceptions.ConnectTimeout("slow"),
        ),
        patch("tasks.fetch_feed_task.record_fetch_error", return_value=True) as rec,
    ):
        task.fetch_url()
    assert rec.call_args.args[0] == "feed-1"
    assert "slow" in rec.call_args.args[1]


def test_a_200_stores_the_servers_interval() -> None:
    task = _task()
    task.process_articles(
        """<?xml version="1.0"?><rss version="2.0"><channel><title>A</title>
        <ttl>45</ttl><item><title>x</title></item></channel></rss>"""
    )
    res = MagicMock(status_code=200)
    res.headers = {"Cache-Control": "max-age=600"}
    wait = server_interval(task._header(res, "Cache-Control"), task.ttl)
    task.server_interval_s = wait.total_seconds()
    doc = {"_id": "feed-1", "favicon_url": "x"}
    assert task._apply_registry_update(doc, "", "https://a.example/rss", False)
    assert doc["server_interval_s"] == 45 * 60


def test_a_changed_body_gets_the_floor_at_once() -> None:
    """The worker records a changed body's outcome later, or never if it
    fails: the fetch's own registry write already holds the next fetch."""
    task = _task()
    task.server_interval_s = 1800.0
    doc = {"_id": "feed-1", "favicon_url": "x"}
    before = datetime.now(timezone.utc)
    assert task._apply_registry_update(doc, "", "https://a.example/rss", False)
    wait = parse_time(doc["next_fetch_at"]) - before
    assert timedelta(minutes=29) < wait <= timedelta(minutes=31)


def test_a_200_that_names_no_interval_clears_the_stored_one() -> None:
    task = _task()
    task.server_interval_s = 0.0
    doc = {"_id": "feed-1", "favicon_url": "x", "server_interval_s": 600}
    assert task._apply_registry_update(doc, "", "https://a.example/rss", False)
    assert "server_interval_s" not in doc


@pytest.mark.parametrize(
    "cache_control, passed",
    [
        ("max-age=1200", 1200.0),
        # Asks for no wait: the stored interval goes.
        ("max-age=0", 0.0),
        ("no-cache", 0.0),
        # Names nothing: the stored interval stays.
        (None, None),
    ],
)
def test_a_304_passes_its_cache_control_on(cache_control, passed) -> None:
    task = _task()
    res = MagicMock(status_code=304)
    res.headers = {"Cache-Control": cache_control} if cache_control else {}
    with patch("tasks.fetch_feed_task.record_fetch_outcome") as outcome:
        task.handle_response(res)
    outcome.assert_called_once_with(
        "feed-1", 0, manual=False, fetched=True, server_interval_s=passed
    )


@pytest.mark.parametrize(
    "seconds, stored, changed",
    [
        (None, 600, False),
        (0.0, None, True),
        (600.0, 600.0, False),
        (900.0, 900.0, True),
    ],
)
def test_store_server_interval(seconds, stored, changed) -> None:
    doc = {"server_interval_s": 600}
    assert store_server_interval(doc, seconds) is changed
    assert doc.get("server_interval_s") == stored


def test_a_huge_retry_after_is_still_recorded() -> None:
    task = _task()
    res = MagicMock(status_code=429)
    res.headers = {"Retry-After": "9" * 400}
    with patch("tasks.fetch_feed_task.record_fetch_error", return_value=True) as rec:
        task.handle_response(res)
    rec.assert_called_once_with("feed-1", "HTTP 429", retry_after=MAX_RETRY_AFTER)


def test_a_success_clears_the_error_streak_at_once() -> None:
    task = _task()
    read = MagicMock(status_code=200)
    read.json.return_value = {
        "_id": "feed-1",
        "last_fetch_error": "x",
        "error_streak": 3,
    }
    with (
        patch("tasks.feed_state.requests.get", return_value=read),
        patch("tasks.feed_state.requests.put") as put,
    ):
        put.return_value.status_code = 201
        task.clear_fetch_error()
    assert "error_streak" not in put.call_args.kwargs["json"]


# --- overlapping fetches ------------------------------------------------------


def test_a_later_error_does_not_cut_a_retry_after_short() -> None:
    doc: dict = {}
    apply_fetch_error(doc, "HTTP 429", NOW, TEN_MIN, SIX_H, timedelta(hours=2))
    deadline = doc["next_fetch_at"]
    # An overlapping fetch fails with a 500 a minute later: ten-minute backoff.
    apply_fetch_error(doc, "HTTP 500", NOW + timedelta(minutes=1), TEN_MIN, SIX_H)
    assert doc["next_fetch_at"] == deadline
    assert doc["last_fetch_error"] == "HTTP 500"
    # Also with the backoff switched off.
    apply_fetch_error(
        doc, "HTTP 500", NOW + timedelta(minutes=2), TEN_MIN, timedelta(0)
    )
    assert doc["next_fetch_at"] == deadline


def test_a_longer_new_wait_still_replaces_a_shorter_one() -> None:
    doc = {"next_fetch_at": (NOW + TEN_MIN).isoformat()}
    apply_fetch_error(doc, "HTTP 503", NOW, TEN_MIN, SIX_H, timedelta(hours=1))
    assert _next(doc) == timedelta(hours=1) + DUE_SLACK


def test_an_outcome_of_an_older_body_keeps_a_newer_failure() -> None:
    doc: dict = {}
    fetched = NOW - timedelta(minutes=5)
    apply_fetch_error(doc, "HTTP 429", NOW, TEN_MIN, SIX_H, timedelta(hours=2))
    before = dict(doc)
    apply_fetch_outcome(
        doc,
        3,
        NOW + timedelta(seconds=30),
        TEN_MIN,
        SIX_H,
        newest_published=(NOW - timedelta(hours=1)).isoformat(),
        fetched_at=fetched,
    )
    # Only the health information moves.
    assert doc["last_article_at"] == (NOW - timedelta(hours=1)).isoformat()
    assert {k: v for k, v in doc.items() if k != "last_article_at"} == before


def test_an_outcome_after_the_failure_is_recorded() -> None:
    doc: dict = {}
    apply_fetch_error(doc, "HTTP 500", NOW, TEN_MIN, SIX_H)
    apply_fetch_outcome(
        doc, 1, NOW + TEN_MIN, TEN_MIN, SIX_H, fetched_at=NOW + timedelta(minutes=9)
    )
    assert "error_streak" not in doc
    assert "next_fetch_at" not in doc


def test_the_worker_passes_the_bodys_fetch_time() -> None:
    from tasks.enrichment_worker import EnrichmentWorker

    worker = EnrichmentWorker()
    content = {
        "_id": "feed-1",
        "url": "https://a.example/rss",
        "body": "<rss/>",
        "fetched_at": NOW.timestamp(),
    }
    with (
        patch.object(worker, "get_feed_category", return_value=None),
        patch.object(worker.processor, "process_feed", return_value=("", [])),
        patch.object(worker, "update_feed_title"),
        patch("tasks.enrichment_worker.record_fetch_outcome") as outcome,
    ):
        worker.process_feed_content(content)
    assert outcome.call_args.kwargs["fetched_at"] == NOW


def test_an_outcome_of_an_older_body_keeps_a_newer_success() -> None:
    doc: dict = {}
    fetched = NOW - timedelta(minutes=5)
    # A newer fetch succeeded and set a wait from the server's max-age.
    apply_fetch_success(doc, NOW)
    doc["next_fetch_at"] = (NOW + timedelta(hours=1)).isoformat()
    before = dict(doc)
    apply_fetch_outcome(doc, 0, NOW + TEN_MIN, TEN_MIN, SIX_H, fetched_at=fetched)
    assert doc == before


def test_an_older_failure_does_not_replace_a_newer_fetch() -> None:
    doc: dict = {}
    apply_fetch_error(doc, "HTTP 503", NOW, TEN_MIN, SIX_H)
    before = dict(doc)
    # A failure that happened a minute earlier is written last (a 409 retry).
    assert not apply_fetch_error(
        doc, "timeout", NOW - timedelta(minutes=1), TEN_MIN, SIX_H
    )
    assert doc == before


def test_an_older_success_does_not_clear_a_newer_failure() -> None:
    doc: dict = {}
    apply_fetch_error(doc, "HTTP 500", NOW, TEN_MIN, SIX_H)
    before = dict(doc)
    assert not apply_fetch_success(doc, NOW - timedelta(minutes=1))
    assert doc == before


def test_a_304_written_after_a_newer_fetch_changes_nothing() -> None:
    from tasks import feed_state

    later = (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()
    doc = {
        "_id": "f",
        "last_fetch_at": later,
        "last_fetch_error": "HTTP 500",
        "error_streak": 2,
        "next_fetch_at": later,
    }
    before = dict(doc)

    def fake_modify(feed_id, change):
        assert change(doc) is False
        return True

    with (
        patch("tasks.feed_state.modify_registry", side_effect=fake_modify),
        patch("tasks.feed_state._scheduler_interval", return_value=TEN_MIN),
    ):
        feed_state.record_fetch_outcome("f", 0, fetched=True)
    assert doc == before


def test_a_stale_304_keeps_the_newer_fetchs_server_interval() -> None:
    from tasks import feed_state

    later = (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()
    doc = {"_id": "f", "last_fetch_at": later, "server_interval_s": 21600.0}
    before = dict(doc)

    def fake_modify(feed_id, change):
        assert change(doc) is False
        return True

    with (
        patch("tasks.feed_state.modify_registry", side_effect=fake_modify),
        patch("tasks.feed_state._scheduler_interval", return_value=TEN_MIN),
    ):
        # The older 304 said max-age=0, which would remove the interval.
        feed_state.record_fetch_outcome("f", 0, fetched=True, server_interval_s=0.0)
    assert doc == before
