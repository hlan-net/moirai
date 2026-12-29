import json
import time
import requests
import datetime
import threading
import logging
from collections.abc import Iterator
from urllib.parse import quote

from api import history
from api.db_config import (
    get_article_expiration_days,
    get_couchdb_uri,
    get_event_archive_days,
)
from api.db_constants import TREND_LINK_ORIGIN
from api.issue_fields import (
    ARTICLE,
    CREATED_AT,
    HISTORY,
    HISTORY_ARCHIVED,
    ISSUE,
    KIND,
    KIND_EVENT,
    KIND_TREND,
    MEMBERS,
    STATUS_CLOSED,
    history_entry,
    rename_issue,
    with_history,
)
from tasks.event_issues import is_untouched

logger = logging.getLogger(__name__)

ARTICLE_PAGE_SIZE = 1000
# Who the History says did what the cleanup does.
BY = {"source": "cleanup"}

# An unreferenced Event is deleted after this many days.
TRANSIENT_ISSUE_MAX_AGE_DAYS = 365


def iter_doc_pages(
    db_name: str, page_size: int = ARTICLE_PAGE_SIZE
) -> Iterator[list[dict]]:
    """Yield pages of docs from _all_docs, keyed by _id, without loading the
    whole database. The articles DB is tens of MB of JSON; reading it in one
    request OOM-killed the scheduler pod."""
    url = f"{get_couchdb_uri()}{db_name}/_all_docs"
    start_key = None
    while True:
        params = {"include_docs": "true", "limit": page_size}
        if start_key is not None:
            # No skip=1: the previous page's last doc may have been deleted
            # meanwhile, and skipping would then drop a live doc instead.
            params["startkey"] = json.dumps(start_key)
        try:
            res = requests.get(url, params=params, timeout=30)
        except requests.exceptions.RequestException as e:
            logger.error(f"Cleanup: Error fetching {db_name}: {e}")
            return
        if res.status_code != 200:
            logger.error(f"Cleanup: Error fetching {db_name}: HTTP {res.status_code}")
            return
        rows = res.json().get("rows", [])
        docs = [
            row["doc"]
            for row in rows
            if row.get("doc")
            and row["id"] != start_key
            and not row["id"].startswith("_design/")
        ]
        if docs:
            yield docs
        if len(rows) < page_size or rows[-1]["id"] == start_key:
            return
        start_key = rows[-1]["id"]


class ReadFailed(Exception):
    """A database could not be read, which is not the same as it being empty."""


def get_all_docs(db_name):
    """Every document of a database. Raises ReadFailed when it cannot be read:
    an empty list would say that nothing is there, and the cleanup deletes by
    what is not there."""
    url = f"{get_couchdb_uri()}{db_name}/_all_docs?include_docs=true"
    try:
        res = requests.get(url, timeout=30)
    except requests.exceptions.RequestException as e:
        raise ReadFailed(f"{db_name}: {e}") from e
    if res.status_code != 200:
        raise ReadFailed(f"{db_name}: HTTP {res.status_code}")
    try:
        return [row["doc"] for row in res.json()["rows"] if row.get("doc")]
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        raise ReadFailed(f"{db_name}: unreadable answer ({e})") from e


def delete_doc(db_name, doc_id, rev):
    try:
        # Construct proper CouchDB delete URL: /db/doc_id?rev=REV
        safe_db = quote(db_name, safe="")
        safe_id = quote(doc_id, safe="")
        url = f"{get_couchdb_uri()}{safe_db}/{safe_id}?rev={rev}"
        res = requests.delete(url, timeout=10)
        return res.status_code in (200, 202)
    except Exception as e:
        logger.error(f"Cleanup: Error deleting {doc_id} from {db_name}: {e}")
    return False


def parse_date(date_str):
    if not date_str:
        return datetime.datetime.now(datetime.timezone.utc)
    # Handle various formats or fallback
    try:
        # ISO format
        return datetime.datetime.fromisoformat(date_str.replace("Z", "+00:00"))
    except ValueError:
        pass

    return datetime.datetime.now(datetime.timezone.utc)


def _iter_members(doc):
    members = doc.get(MEMBERS)
    if isinstance(members, list):
        return [m for m in members if isinstance(m, dict)]
    return []


def _keeps_its_events(issue) -> bool:
    """Is this a Trend whose Events stay as long as it refers to them?

    A Trend of the linking (#393) does not keep its Events or their
    articles: a third of the Events are in one.
    """
    return (
        issue.get("type") == "issue"
        and issue.get(KIND) == KIND_TREND
        and issue.get("origin") != TREND_LINK_ORIGIN
    )


def _collect_linked_issue_ids(issues):
    linked_issue_ids = set()
    for issue in issues:
        if not _keeps_its_events(issue):
            continue
        for member in _iter_members(issue):
            if member.get("type") in {ISSUE, "event", "trend"}:
                issue_id = member.get("id")
                if isinstance(issue_id, str):
                    linked_issue_ids.add(issue_id)
    return linked_issue_ids


def _collect_article_links(issue):
    links = set()
    if isinstance(issue.get("article_links"), list):
        links.update(issue["article_links"])
    for member in _iter_members(issue):
        if member.get("type") == ARTICLE:
            link = member.get("id")
            if isinstance(link, str):
                links.add(link)
    return links


def _event_has_expired(issue, now, expiration_days):
    """Has the last article of an automatic Event passed the article limit?"""
    last = issue["event"].get("last_published") or issue.get(CREATED_AT)
    dt = parse_date(last)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.timezone.utc)
    return now - dt > datetime.timedelta(days=expiration_days)


def _archive_event(issue, now):
    """Mark an automatic Event whose articles have expired; True when written.

    The Event stays as the record of what was reported (#532): its articles
    are named under ``event.articles`` by title and link, and their
    documents go. The write names the version that was read, so it is
    refused if the Event was changed meanwhile; the next run sees the change.
    """
    doc = {
        **issue,
        "event": {**issue["event"], "archived_at": now.isoformat()},
        HISTORY: with_history(issue, history_entry(HISTORY_ARCHIVED, now)),
    }
    url = f"{get_couchdb_uri()}issues/{quote(str(issue['_id']), safe='')}"
    try:
        res = requests.put(url, json=doc, timeout=30)
        if res.status_code in (200, 201, 202):
            history.record_issue_write(issue, doc, BY)
            return True
        logger.warning(
            "Cleanup: Event %s not marked as archived: %s",
            issue.get("_id"),
            res.status_code,
        )
    except requests.exceptions.RequestException as e:
        logger.warning(
            "Cleanup: Event %s not marked as archived: %s", issue.get("_id"), e
        )
    return False


def _issue_outcome(issue, linked_issue_ids, now, expiration_days, archive_days):
    """What the cleanup did with one Issue.

    Three answers: was it deleted, does it keep its articles, and was it
    marked as archived by this call.
    """
    if issue.get(KIND) != KIND_EVENT:
        return False, True, False
    if is_untouched(issue) and issue.get("_id") not in linked_issue_ids:
        return _automatic_event_outcome(issue, now, expiration_days, archive_days)
    return _made_event_outcome(issue, linked_issue_ids, now)


def _automatic_event_outcome(issue, now, expiration_days, archive_days):
    """An automatic Event that nobody touched and no Trend refers to."""
    if not _event_has_expired(issue, now, expiration_days):
        return False, False, False
    if not _event_has_expired(issue, now, archive_days):
        # Kept without its articles. A mark that could not be written is
        # written by the next run.
        archived = not issue["event"].get("archived_at") and _archive_event(issue, now)
        return False, False, bool(archived)
    issue_id = issue.get("_id")
    logger.info("Cleanup: Deleting expired automatic event %s", issue_id)
    if delete_doc("issues", issue_id, issue.get("_rev")):
        history.record_issue_deleted(issue, "expired", BY)
        return True, False, False
    # Still there (it may have been written to since it was read): its
    # articles stay with it until the next run.
    return False, True, False


def _made_event_outcome(issue, linked_issue_ids, now):
    """An Event that somebody made or took over: kept, with its articles."""
    issue_id = issue.get("_id")
    dt = parse_date(issue.get(CREATED_AT))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.timezone.utc)
    age = now - dt

    should_delete = (
        issue_id not in linked_issue_ids
        and age.days > TRANSIENT_ISSUE_MAX_AGE_DAYS
        and issue.get("status") != STATUS_CLOSED
    )
    if should_delete:
        logger.info(
            "Cleanup: Deleting orphaned event %s (Age: %s days)", issue_id, age.days
        )
        if delete_doc("issues", issue_id, issue.get("_rev")):
            history.record_issue_deleted(issue, "orphaned", BY)
            return True, False, False
        # Still there: it keeps its articles until the next run.
    return False, True, False


def _process_issues(issues, linked_issue_ids, now, expiration_days, archive_days=0):
    """Process issues for cleanup and return deletion count + active article links.

    An automatic Event (#378) that nobody has touched and no Trend refers to
    does not keep its articles: they expire as other articles do. The Event
    itself stays for ``archive_days`` after its last article (#532), marked
    as archived when the articles have expired, and is deleted then. With
    ``archive_days`` no longer than the article limit it is deleted when its
    last article is. One that a person has taken over, or that a Trend
    refers to, is kept as any other Issue is.
    """
    active_article_links = set()
    issues_deleted = 0
    issues_kept = 0
    events_archived = 0

    for issue in issues:
        if issue.get("type") != "issue":
            continue
        deleted, keeps_articles, archived = _issue_outcome(
            issue, linked_issue_ids, now, expiration_days, archive_days
        )
        events_archived += archived
        if deleted:
            issues_deleted += 1
            continue
        issues_kept += 1
        if keeps_articles:
            active_article_links.update(_collect_article_links(issue))

    if events_archived:
        logger.info(
            "Cleanup: Archived %s automatic events whose articles expired.",
            events_archived,
        )
    return issues_deleted, issues_kept, active_article_links


def _process_articles(articles, active_article_links, now, expiration_days):
    """Delete unreferenced articles older than `expiration_days`; return the count."""
    articles_deleted = 0

    for article in articles:
        link = article.get("link")
        article_id = article.get("_id")
        published = article.get("published")

        dt = parse_date(published)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        age = now - dt

        # The exact age, as at ingestion: `age.days` would keep an article
        # until the next whole day.
        should_delete = link not in active_article_links and age > datetime.timedelta(
            days=expiration_days
        )
        if should_delete:
            logger.info(
                "Cleanup: Deleting orphaned article %s (Age: %s days, Link: %s)",
                article_id,
                age.days,
                link,
            )
            if delete_doc("articles", article_id, article.get("_rev")):
                articles_deleted += 1

    return articles_deleted


def run_cleanup():
    logger.info("Cleanup: Starting maintenance cycle...")

    now = datetime.datetime.now(datetime.timezone.utc)

    # What an Issue holds keeps its articles. Without the Issues nothing is
    # known to be held by one, and every old article would be deleted: a run
    # that cannot read them deletes nothing.
    try:
        issues = get_all_docs("issues")
    except ReadFailed:
        logger.exception("Cleanup: Issues not read. Nothing deleted this run.")
        return
    # An Issue still stored with the old names (#408) keeps its articles under
    # `premises`, which is not read here: wait until it has been renamed.
    old = [doc.get("_id") for doc in issues if rename_issue(doc)]
    if old:
        logger.error(
            "Cleanup: %d Issues still have the old field names (%s). "
            "Nothing deleted this run.",
            len(old),
            ", ".join(map(str, old[:5])),
        )
        return
    linked_issue_ids = _collect_linked_issue_ids(issues)

    logger.info(
        "Cleanup: Found %s trends referencing %s events.",
        len([i for i in issues if i.get(KIND) == KIND_TREND]),
        len(linked_issue_ids),
    )

    expiration_days = get_article_expiration_days()
    issues_deleted, issues_kept, active_article_links = _process_issues(
        issues, linked_issue_ids, now, expiration_days, get_event_archive_days()
    )

    logger.info(
        "Cleanup: Issues processed. Deleted: %s. Kept: %s. Active referenced articles: %s",
        issues_deleted,
        issues_kept,
        len(active_article_links),
    )

    logger.info("Cleanup: Articles expire after %s days.", expiration_days)

    articles_deleted = 0
    for articles in iter_doc_pages("articles"):
        articles_deleted += _process_articles(
            articles, active_article_links, now, expiration_days
        )

    logger.info(
        "Cleanup: Finished. Deleted %s issues and %s articles.",
        issues_deleted,
        articles_deleted,
    )


class CleanupTask(threading.Thread):
    def __init__(self, interval=86400):  # Default 24 hours
        threading.Thread.__init__(self)
        self.interval = interval
        self.daemon = True

    def run(self):
        while True:
            try:
                run_cleanup()
            except Exception as e:
                logger.error(f"Cleanup: Unexpected error in loop: {e}")
            time.sleep(self.interval)
