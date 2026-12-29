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
from email.utils import parsedate_to_datetime
import logging
import os
import time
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

BACKOFF_FIELDS = ("empty_streak", "empty_since", "next_fetch_at", "error_streak")
# The longest wait a server's Retry-After is honoured for (#415).
MAX_RETRY_AFTER = timedelta(hours=24)
# The longest wait a server's max-age or <ttl> is honoured for, so that a
# misconfigured one does not silence a feed (#415).
MAX_SERVER_INTERVAL = timedelta(hours=6)
# More digits than any bounded wait needs; a longer number is the bound.
_MAX_DIGITS = 9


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
    fetched_at: datetime | None = None,
) -> bool:
    """Record one fetch's outcome on a registry document; whether it changed.

    ``new_articles`` counts the articles this fetch stored that were not
    stored before. A 304 or an unchanged body is zero. ``newest_published``
    is the publication time of the newest of them. The fetch succeeded, so
    the error streak of #415 ends; the next fetch is never earlier than the
    server's ``max-age`` or ``<ttl>`` (``server_interval_s``) allows.

    ``fetched_at``: when the body was fetched, for an outcome recorded later
    (the enrichment worker). When a fetch after it is recorded, succeeded or
    failed, the outcome is stale: only the newest article time is kept, and
    the newer fetch's streaks and wait stay.
    """
    before = dict(doc)
    newest = parse_time(newest_published)
    if newest is not None:
        known = parse_time(doc.get("last_article_at"))
        if known is None or newest > known:
            doc["last_article_at"] = _iso(newest)
    if _fetched_since(doc, fetched_at):
        return doc != before
    doc.pop("error_streak", None)

    if new_articles > 0:
        doc["last_new_article_at"] = _iso(now)
        clear_backoff(doc)
    elif manual:
        clear_backoff(doc)
    else:
        _extend_empty_streak(doc, now, interval, cap)

    respect_server_interval(doc, now)
    return doc != before


def _fetched_since(doc: dict, moment: datetime | None) -> bool:
    """Whether the registry records a fetch (a success or a failure) later
    than ``moment``: what is being recorded is older and must not replace it."""
    if moment is None:
        return False
    recorded = parse_time(doc.get("last_fetch_at"))
    return recorded is not None and recorded > moment


def _extend_empty_streak(
    doc: dict, now: datetime, interval: timedelta, cap: timedelta
) -> None:
    streak = int(doc.get("empty_streak") or 0) + 1
    doc["empty_streak"] = streak
    empty_since = parse_time(doc.get("empty_since"))
    if empty_since is None:
        empty_since = now
        doc["empty_since"] = _iso(now)

    if cap <= timedelta(0):
        doc.pop("next_fetch_at", None)
        return

    if now - empty_since > SILENT_AFTER:
        next_fetch = next_weekly_check(now)
    else:
        skipped_runs = 2 ** min(streak - 1, 30)
        next_fetch = now + min(cap, interval * (skipped_runs + 1))
    doc["next_fetch_at"] = _iso(next_fetch)


def respect_server_interval(doc: dict, now: datetime) -> bool:
    """Move next_fetch_at to no earlier than the server's own interval;
    whether it moved.

    The scheduler fetches up to DUE_SLACK before next_fetch_at, so a feed
    may be asked up to a minute before its max-age or <ttl> has passed. That
    tolerance is kept on purpose: without it a feed whose max-age equals the
    scheduler interval (600 s, say) would be fetched every other run.
    Retry-After, which a server sends when it refuses, is kept strictly
    (see apply_fetch_error).
    """
    try:
        seconds = float(doc.get("server_interval_s") or 0)
    except (TypeError, ValueError):
        seconds = 0.0
    if not 0 < seconds < float("inf"):
        return False
    floor = now + min(timedelta(seconds=min(seconds, 1e9)), MAX_SERVER_INTERVAL)
    current = parse_time(doc.get("next_fetch_at"))
    if current is None or current < floor:
        doc["next_fetch_at"] = _iso(floor)
        return True
    return False


def store_server_interval(doc: dict, seconds: float | None) -> bool:
    """Keep the server's interval from an answer; whether it changed.

    None: the answer said nothing about it, the stored one stays. Zero: the
    answer asks for no wait (``no-cache``, ``max-age=0``), the stored one goes.
    """
    if seconds is None:
        return False
    if seconds <= 0:
        return doc.pop("server_interval_s", None) is not None
    if doc.get("server_interval_s") == seconds:
        return False
    doc["server_interval_s"] = seconds
    return True


def _bounded_seconds(digits: str, bound: timedelta) -> timedelta:
    """A wait from a string of digits sent by a server, never above bound and
    never too large to compute."""
    if len(digits) > _MAX_DIGITS:
        return bound
    return min(timedelta(seconds=int(digits)), bound)


def parse_retry_after(value: str | None, now: datetime) -> timedelta | None:
    """The wait a ``Retry-After`` header asks for: seconds or an HTTP date,
    at most MAX_RETRY_AFTER. None when missing or not readable."""
    if not value:
        return None
    value = value.strip()
    if value.isdigit():
        return _bounded_seconds(value, MAX_RETRY_AFTER)
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError, OverflowError):
        return None
    if when is None:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return min(max(timedelta(0), when - now), MAX_RETRY_AFTER)


def _max_age(cache_control: str | None) -> timedelta | None:
    """``Cache-Control``'s wait: ``max-age``, zero for ``no-cache``,
    ``no-store`` or ``max-age=0``, None when it names none."""
    if not cache_control:
        return None
    directives = {}
    for directive in cache_control.split(","):
        name, _, raw = directive.partition("=")
        # A directive may carry a value, also no-cache="Set-Cookie".
        directives.setdefault(name.strip().lower(), raw.strip().strip('"'))
    if "no-cache" in directives or "no-store" in directives:
        return timedelta(0)
    raw = directives.get("max-age", "")
    if raw.isdigit():
        return _bounded_seconds(raw, MAX_SERVER_INTERVAL)
    return None


def _ttl(ttl_minutes: object) -> timedelta | None:
    """The feed's ``<ttl>``, in minutes, as a wait; None when not readable."""
    raw = str(ttl_minutes).strip() if ttl_minutes is not None else ""
    if not raw.isdigit():
        return None
    if len(raw) > _MAX_DIGITS:
        return MAX_SERVER_INTERVAL
    return min(timedelta(minutes=int(raw)), MAX_SERVER_INTERVAL)


def server_interval(
    cache_control: str | None, ttl_minutes: object = None
) -> timedelta | None:
    """How often the server asks to be fetched at most, from
    ``Cache-Control: max-age`` and the feed's ``<ttl>`` (the longer of the
    two, at most MAX_SERVER_INTERVAL). Zero when it asks for no wait, None
    when it names none."""
    max_age = _max_age(cache_control)
    ttl = _ttl(ttl_minutes)
    waits = [w for w in (max_age, ttl) if w]
    if waits:
        return max(waits)
    if max_age is not None or ttl is not None:
        return timedelta(0)
    return None


def apply_fetch_success(doc: dict, now: datetime) -> bool:
    """Record a successful fetch (200 or 304): no error, the times (#416);
    the error streak ends (#415). A fetch recorded later is left as it is:
    an older one that finishes last, or retries a write, does not replace it."""
    if _fetched_since(doc, now):
        return False
    doc.pop("last_fetch_error", None)
    doc.pop("error_streak", None)
    doc["last_fetch_at"] = _iso(now)
    doc["last_success_at"] = _iso(now)
    return True


def apply_fetch_error(
    doc: dict,
    error_message: str,
    now: datetime,
    interval: timedelta = timedelta(seconds=DEFAULT_INTERVAL_SECONDS),
    cap: timedelta = timedelta(0),
    retry_after: timedelta | None = None,
) -> bool:
    """Record a failed fetch: the error, and when to try again (#415);
    whether it changed the document.

    Each failure in a row doubles the wait (1, 2, 4, ... runs) up to the
    cap; a ``Retry-After`` of a 429 or 503 is honoured strictly, up to a
    day, also when the cap is zero. The empty streak of #414 is left as it is.
    A fetch recorded later than ``now`` is left as it is: an older failure
    that finishes last, or retries its write after a 409, is not the latest.
    """
    if _fetched_since(doc, now):
        return False
    doc["last_fetch_error"] = error_message
    doc["last_fetch_at"] = _iso(now)
    streak = int(doc.get("error_streak") or 0) + 1
    doc["error_streak"] = streak

    wait = timedelta(0)
    if cap > timedelta(0):
        wait = min(cap, interval * 2 ** min(streak - 1, 30))
    if retry_after is not None:
        # Strictly: the scheduler fetches up to DUE_SLACK before
        # next_fetch_at, so the slack is added to what the server asked.
        wait = max(wait, min(retry_after, MAX_RETRY_AFTER) + DUE_SLACK)
    # Never earlier than a wait already set: fetches that overlap (a manual
    # one, a slow one) must not cut a Retry-After or a longer backoff short.
    pending = parse_time(doc.get("next_fetch_at"))
    if pending is not None and pending > now + wait:
        return True
    if wait > timedelta(0):
        doc["next_fetch_at"] = _iso(now + wait)
    else:
        doc.pop("next_fetch_at", None)
    return True


def record_fetch_error(
    feed_id: str, error_message: str, retry_after: timedelta | None = None
) -> bool:
    """Record a failed fetch on the feed's registry document."""
    now = datetime.now(timezone.utc)
    interval = _scheduler_interval()
    cap = backoff_cap()

    return modify_registry(
        feed_id,
        lambda doc: apply_fetch_error(
            doc, error_message, now, interval, cap, retry_after
        ),
    )


# How long a scheduler interval read from the config database is reused, so
# that recording each feed's outcome does not read it again.
INTERVAL_CACHE_SECONDS = 300.0
# The last read: "at" (time.monotonic()) and "interval".
_INTERVAL_CACHE: dict[str, float | timedelta] = {}


def _scheduler_interval() -> timedelta:
    """The scheduler's interval, read at most every INTERVAL_CACHE_SECONDS."""
    now = time.monotonic()
    read_at = _INTERVAL_CACHE.get("at")
    cached = _INTERVAL_CACHE.get("interval")
    if (
        isinstance(read_at, float)
        and isinstance(cached, timedelta)
        and now - read_at < INTERVAL_CACHE_SECONDS
    ):
        return cached
    interval = _read_scheduler_interval()
    _INTERVAL_CACHE.update(at=now, interval=interval)
    return interval


def _read_scheduler_interval() -> timedelta:
    """The scheduler's interval: the setting in the config database, else
    ``ITERATION_INTERVAL``, else 10 minutes (the chart's CronJob schedule)."""
    try:
        res = requests.get(f"{get_couchdb_uri()}config/main", timeout=2)
        if res.status_code == 200:
            seconds = int(res.json().get("iteration_interval", 0))
            if seconds > 0:
                return timedelta(seconds=seconds)
    except (requests.exceptions.RequestException, ValueError, TypeError):
        # No setting to read: the environment or the default below applies.
        logger.debug("Scheduler interval not read from config", exc_info=True)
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
        except (requests.exceptions.RequestException, ValueError):
            logger.exception("Feed %s: registry update failed", feed_id)
            return False
    logger.error("Feed %s: registry write conflicted %d times", feed_id, attempts)
    return False


def record_fetch_outcome(
    feed_id: str,
    new_articles: int,
    newest_published: str | None = None,
    manual: bool = False,
    fetched: bool = False,
    server_interval_s: float | None = None,
    fetched_at: datetime | None = None,
) -> bool:
    """Record a fetch's outcome on the feed's registry document.

    ``fetched``: the fetch itself is recorded as a success in the same write
    (a 304, which has nothing else to write). ``server_interval_s``: the
    server's interval named by this answer (#415; see
    ``store_server_interval``); the enrichment worker leaves it out and the
    stored one applies. ``fetched_at``: see ``apply_fetch_outcome``.
    """
    now = datetime.now(timezone.utc)
    interval = _scheduler_interval()
    cap = backoff_cap()

    def change(doc: dict) -> bool:
        if fetched and _fetched_since(doc, now):
            # A newer fetch is recorded (this write lost a 409 or finished
            # last): its success, interval and wait stay.
            return False
        succeeded = fetched and apply_fetch_success(doc, now)
        interval_changed = store_server_interval(doc, server_interval_s)
        outcome = apply_fetch_outcome(
            doc,
            new_articles,
            now,
            interval,
            cap,
            newest_published=newest_published,
            manual=manual,
            # A fetch recorded here is as old as now: a later one stays.
            fetched_at=now if fetched else fetched_at,
        )
        return succeeded or interval_changed or outcome

    return modify_registry(feed_id, change)


def _docs_of(res: requests.Response) -> list[dict] | None:
    """The ``docs`` of a ``_find`` answer, or None when it is not one."""
    if res.status_code != 200:
        return None
    try:
        docs = res.json().get("docs")
    except (ValueError, AttributeError):
        return None
    if not isinstance(docs, list) or not all(isinstance(d, dict) for d in docs):
        return None
    return docs


# The backfill's article query runs through an index that the same start-up
# has just created. On a database with articles in it CouchDB answers only
# once the index is built, and during an upgrade its nodes may be restarting
# (#543). The backfill waits this long, in all, for an answer, so that
# start-up is not held for one timeout per feed.
ARTICLE_QUERY_TIMEOUT = 10
INDEX_WAIT_SECONDS = 60.0
INDEX_RETRY_PAUSE = 2.0


class _Patience:
    """How long one backfill still waits for CouchDB to answer."""

    def __init__(self, seconds: float) -> None:
        self.seconds = seconds
        self.deadline = time.monotonic() + seconds
        self.waited = False
        self.spent = False

    def wait(self) -> bool:
        """Pause before another try; False when the time is used up."""
        if time.monotonic() + INDEX_RETRY_PAUSE >= self.deadline:
            self.spent = True
            return False
        if not self.waited:
            self.waited = True
            logger.info(
                "Feed health backfill: no answer from articles/_find yet (its "
                "index may still be being built); waiting up to %d s",
                self.seconds,
            )
        time.sleep(INDEX_RETRY_PAUSE)
        return True


def _newest_article_time(
    url: str, patience: _Patience | None = None
) -> tuple[bool, datetime | None]:
    """The publication time of the newest stored article of a feed address.

    Returns (answered, time): answered is False when CouchDB did not answer,
    or answered with something that is not a list of documents. A query that
    times out or finds no connection is tried again while ``patience`` lasts.
    """
    patience = patience or _Patience(0)
    while True:
        try:
            res = requests.post(
                f"{get_couchdb_uri()}articles/_find",
                json={
                    "selector": {"feed_url": url},
                    "sort": [{"feed_url": "desc"}, {"published": "desc"}],
                    "fields": ["published"],
                    "limit": 1,
                },
                timeout=ARTICLE_QUERY_TIMEOUT,
            )
            break
        except (
            requests.exceptions.Timeout,
            requests.exceptions.ConnectionError,
        ):
            # A timeout while the body is read arrives as a ConnectionError.
            if not patience.wait():
                return False, None
        except requests.exceptions.RequestException:
            logger.exception("Feed health backfill: article query failed")
            return False, None
    docs = _docs_of(res)
    if docs is None:
        logger.error(
            "Feed health backfill: articles/_find answered %s", res.status_code
        )
        return False, None
    return True, parse_time(docs[0].get("published")) if docs else None


def _backfill_feed(feed: dict, patience: _Patience | None = None) -> bool:
    """Give one feed its ``last_article_at``; whether this call wrote it."""
    urls = [feed.get("url"), feed.get("original_url")]
    newest: datetime | None = None
    for url in dict.fromkeys(u for u in urls if isinstance(u, str) and u):
        answered, found = _newest_article_time(url, patience)
        if not answered:
            return False
        if found and (newest is None or found > newest):
            newest = found

    wrote = False

    def change(doc: dict) -> bool:
        # Another process that starts at the same time may have written it.
        nonlocal wrote
        wrote = "last_article_at" not in doc
        if wrote:
            doc["last_article_at"] = _iso(newest) if newest else None
        return wrote

    return modify_registry(feed["_id"], change) and wrote


def backfill_last_article_at() -> int:
    """Give ``last_article_at`` to the feeds that do not have it yet (#416).

    From the newest stored article of the feed, so the feed list can tell a
    quiet feed from the start rather than after the next new article. A feed
    with no stored article gets ``None``: none within the time articles are
    kept. Only feeds without the field are read, so a later start does
    nothing. Never raises: a feed whose query fails or answers something
    unexpected is left for the next start. While CouchDB does not answer the
    article query (the index it needs is being built, a node is restarting)
    the backfill waits, INDEX_WAIT_SECONDS in all, and then leaves the feeds
    that remain for the next start (#543). Returns the number of feeds
    written by this call.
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
    except requests.exceptions.RequestException:
        logger.exception("Feed health backfill: feed query failed")
        return 0
    feeds = _docs_of(res)
    if feeds is None:
        logger.error("Feed health backfill: feeds/_find answered %s", res.status_code)
        return 0

    written = 0
    patience = _Patience(INDEX_WAIT_SECONDS)
    for position, feed in enumerate(feeds):
        if not isinstance(feed.get("_id"), str):
            continue
        try:
            if _backfill_feed(feed, patience):
                written += 1
        except Exception:  # noqa: BLE001 - start-up must go on
            logger.exception("Feed health backfill failed for %s", feed.get("_id"))
        if patience.spent:
            logger.warning(
                "Feed health backfill: articles/_find did not answer within "
                "%d s; %d feeds are left for the next start",
                patience.seconds,
                len(feeds) - position,
            )
            break
    if written:
        logger.info("Feed health backfill: last_article_at for %d feeds", written)
    return written
