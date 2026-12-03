"""What the registry document of a feed remembers about its fetches.

Backoff of feeds that have nothing new (#414): after a fetch that brings no
new article the feed skips the next scheduler run, after each further empty
fetch twice as many, up to a cap (``FEED_BACKOFF_MAX_HOURS``, default 6, 0
turns it off). A feed with no new article for more than 30 days is checked
once a week, in the night between Sunday and Monday (UTC). A new article, a
manual fetch or an edit of the feed resets it. A failed fetch neither resets
nor extends the streak.

Health of a feed (#416): when it last brought an article (``last_article_at``,
the publication time of the newest article stored from it, never moved
backwards) and when a fetch last succeeded (``last_success_at``).

Fields on the registry document:

- ``empty_streak``: fetches in a row without a new article.
- ``empty_since``: when the streak began.
- ``next_fetch_at``: the scheduler leaves the feed alone until then. A
  timestamp rather than a count of runs, so it survives a change of the
  interval and missed CronJob runs.
- ``last_new_article_at``: when a fetch last stored a new article.
- ``last_article_at``, ``last_success_at``: see above.

A document without these fields is due on the next run; no migration.
"""

from datetime import datetime, timedelta, timezone
import logging
import os
from typing import Callable

import requests

from api.db_config import get_couchdb_uri

logger = logging.getLogger(__name__)

DEFAULT_BACKOFF_MAX_HOURS = 6.0
SILENT_AFTER = timedelta(days=30)
# A scheduler run that starts a little before next_fetch_at still fetches:
# CronJob runs drift by seconds, and a feed should not lose a whole run to it.
DUE_SLACK = timedelta(minutes=1)
DEFAULT_INTERVAL_SECONDS = 600

BACKOFF_FIELDS = ("empty_streak", "empty_since", "next_fetch_at")


def backoff_cap() -> timedelta:
    """The longest wait of a feed that has nothing new; zero turns it off."""
    raw = os.environ.get("FEED_BACKOFF_MAX_HOURS", "").strip()
    if not raw:
        return timedelta(hours=DEFAULT_BACKOFF_MAX_HOURS)
    try:
        hours = float(raw)
    except ValueError:
        logger.warning(
            "Invalid FEED_BACKOFF_MAX_HOURS=%r; using %s",
            raw,
            DEFAULT_BACKOFF_MAX_HOURS,
        )
        return timedelta(hours=DEFAULT_BACKOFF_MAX_HOURS)
    return timedelta(hours=max(0.0, hours))


def parse_time(value: object) -> datetime | None:
    """An ISO 8601 time from a document, as an aware datetime, or None."""
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat()


def next_weekly_check(now: datetime) -> datetime:
    """The next night between Sunday and Monday: Monday 00:00 UTC, after now."""
    now = now.astimezone(timezone.utc)
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    days = (7 - midnight.weekday()) % 7 or 7
    return midnight + timedelta(days=days)


def is_due(doc: dict, now: datetime) -> bool:
    """Whether the scheduler fetches the feed on a run at ``now``."""
    next_fetch = parse_time(doc.get("next_fetch_at"))
    return next_fetch is None or next_fetch <= now + DUE_SLACK


def clear_backoff(doc: dict) -> bool:
    """Remove the backoff fields; whether anything was removed."""
    changed = False
    for field in BACKOFF_FIELDS:
        if field in doc:
            del doc[field]
            changed = True
    return changed


def apply_fetch_outcome(
    doc: dict,
    new_articles: int,
    now: datetime,
    interval: timedelta,
    cap: timedelta,
    newest_published: str | None = None,
    manual: bool = False,
) -> bool:
    """Record one fetch's outcome on a registry document; whether it changed.

    ``new_articles`` counts the articles this fetch stored that were not
    stored before. A 304 or an unchanged body is zero. ``newest_published``
    is the publication time of the newest of them.
    """
    changed = False
    newest = parse_time(newest_published)
    if newest is not None:
        known = parse_time(doc.get("last_article_at"))
        if known is None or newest > known:
            doc["last_article_at"] = _iso(newest)
            changed = True

    if new_articles > 0:
        doc["last_new_article_at"] = _iso(now)
        clear_backoff(doc)
        return True
    if manual:
        return clear_backoff(doc) or changed

    streak = int(doc.get("empty_streak") or 0) + 1
    doc["empty_streak"] = streak
    empty_since = parse_time(doc.get("empty_since"))
    if empty_since is None:
        empty_since = now
        doc["empty_since"] = _iso(now)

    if cap <= timedelta(0):
        doc.pop("next_fetch_at", None)
        return True

    if now - empty_since > SILENT_AFTER:
        next_fetch = next_weekly_check(now)
    else:
        skipped_runs = 2 ** min(streak - 1, 30)
        next_fetch = now + min(cap, interval * (skipped_runs + 1))
    doc["next_fetch_at"] = _iso(next_fetch)
    return True


def _scheduler_interval() -> timedelta:
    """The scheduler's interval: the setting in the config database, else
    ``ITERATION_INTERVAL``, else 10 minutes (the chart's CronJob schedule)."""
    try:
        res = requests.get(f"{get_couchdb_uri()}config/main", timeout=2)
        if res.status_code == 200:
            seconds = int(res.json().get("iteration_interval", 0))
            if seconds > 0:
                return timedelta(seconds=seconds)
    except (requests.exceptions.RequestException, ValueError, TypeError):
        pass
    try:
        seconds = int(os.environ.get("ITERATION_INTERVAL", "0"))
    except ValueError:
        seconds = 0
    return timedelta(seconds=seconds if seconds > 0 else DEFAULT_INTERVAL_SECONDS)


def modify_registry(
    feed_id: str, change: Callable[[dict], bool], attempts: int = 3
) -> bool:
    """Read a feed's registry document, change it and write it back.

    ``change`` edits the document in place and says whether it changed. A
    write that loses to another (409) is tried again on a fresh read.
    Returns whether the document was written (or needed no write).
    """
    url = f"{get_couchdb_uri()}feeds/{feed_id}"
    for _ in range(attempts):
        try:
            res = requests.get(url, timeout=10)
            if res.status_code != 200:
                logger.error(
                    "Feed %s: registry read answered %s", feed_id, res.status_code
                )
                return False
            doc = res.json()
            if not change(doc):
                return True
            put = requests.put(url, json=doc, timeout=10)
            if put.status_code in (200, 201):
                return True
            if put.status_code != 409:
                logger.error(
                    "Feed %s: registry write answered %s", feed_id, put.status_code
                )
                return False
        except (requests.exceptions.RequestException, ValueError) as e:
            logger.error("Feed %s: registry update failed: %s", feed_id, e)
            return False
    logger.error("Feed %s: registry write conflicted %d times", feed_id, attempts)
    return False


def record_fetch_outcome(
    feed_id: str,
    new_articles: int,
    newest_published: str | None = None,
    manual: bool = False,
) -> bool:
    """Record a fetch's outcome on the feed's registry document."""
    now = datetime.now(timezone.utc)
    interval = _scheduler_interval()
    cap = backoff_cap()
    return modify_registry(
        feed_id,
        lambda doc: apply_fetch_outcome(
            doc,
            new_articles,
            now,
            interval,
            cap,
            newest_published=newest_published,
            manual=manual,
        ),
    )


def _newest_article_time(url: str) -> tuple[bool, datetime | None]:
    """The publication time of the newest stored article of a feed address.

    Returns (answered, time): answered is False when CouchDB did not answer.
    """
    try:
        res = requests.post(
            f"{get_couchdb_uri()}articles/_find",
            json={
                "selector": {"feed_url": url},
                "sort": [{"feed_url": "desc"}, {"published": "desc"}],
                "fields": ["published"],
                "limit": 1,
            },
            timeout=10,
        )
    except requests.exceptions.RequestException as e:
        logger.error("Feed health backfill: article query failed: %s", e)
        return False, None
    if res.status_code != 200:
        logger.error(
            "Feed health backfill: articles/_find answered %s", res.status_code
        )
        return False, None
    docs = res.json().get("docs", [])
    return True, parse_time(docs[0].get("published")) if docs else None


def backfill_last_article_at() -> int:
    """Give ``last_article_at`` to the feeds that do not have it yet (#416).

    From the newest stored article of the feed, so the feed list can tell a
    quiet feed from the start rather than after the next new article. A feed
    with no stored article gets ``None``: none within the time articles are
    kept. Only feeds without the field are read, so a later start does
    nothing. Never raises; returns the number of feeds written.
    """
    try:
        res = requests.post(
            f"{get_couchdb_uri()}feeds/_find",
            json={
                "selector": {"last_article_at": {"$exists": False}},
                "fields": ["_id", "url", "original_url"],
                "limit": 10000,
            },
            timeout=10,
        )
        if res.status_code != 200:
            logger.error(
                "Feed health backfill: feeds/_find answered %s", res.status_code
            )
            return 0
        feeds = res.json().get("docs", [])
    except (requests.exceptions.RequestException, ValueError) as e:
        logger.error("Feed health backfill: feed query failed: %s", e)
        return 0

    written = 0
    for feed in feeds:
        newest: datetime | None = None
        complete = True
        for url in dict.fromkeys(
            u for u in (feed.get("url"), feed.get("original_url")) if u
        ):
            answered, found = _newest_article_time(url)
            complete = complete and answered
            if found and (newest is None or found > newest):
                newest = found
        if not complete:
            continue

        def change(doc: dict, newest: datetime | None = newest) -> bool:
            if "last_article_at" in doc:
                return False
            doc["last_article_at"] = _iso(newest) if newest else None
            return True

        if modify_registry(feed["_id"], change):
            written += 1
    if written:
        logger.info("Feed health backfill: last_article_at for %d feeds", written)
    return written
