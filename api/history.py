"""The History: a timeline of the deployment that only grows (#532).

An Issue tells its own story in its ``history`` field, for as long as the
Issue exists. The History is the same story told beside everything, in a
database of its own (``history``), one document for each thing that
happened: an Issue was made, gained articles, merged with another, entered a
Trend, was archived, was deleted.

Nothing is ever removed from it, and nothing reads it to decide anything.
What an entry refers to may go as it always did: an article expires, an
Event is deleted. So an entry does not rely on what it points at. It names
its subject and each thing it refers to with enough to be read alone: the
id, the kind and the title of an Issue, the link, title and publisher of an
article.

    {
      "_id": "20261225T083800123456Z-9f2c4e1ab07d",   time first: sorts by it
      "type": "history",
      "at": "2026-12-25T08:38:00.123456+00:00",
      "what": "created",
      "subject": {"type": "issue", "id": ..., "kind": "event", "title": ...},
      "refs": [{"type": "article", "id": <link>, "title": ..., ...}, ...],
      "by": {"source": "event_grouping"},             who did it, see below
      ...                                             whatever else ``what`` has
    }

An entry cannot be completed later, so it carries what no later reading
could find again:

- An Issue it refers to (one that merged into the subject, an Event that
  entered a Trend) is named with its kind and title, read when the entry is
  written.
- ``by`` says who did it: ``source`` is ``event_grouping``, ``cleanup``,
  ``mcp`` (a tool call, by an agent or a conversation) or ``api`` (a
  person, through the REST API), with ``user`` when one is known. One
  collector serves several points of view; which links a rule made and
  which a person chose is what tells them apart afterwards.
- The entry of a deleted automatic Event keeps what the grouping knew of
  it under ``event`` (its centroid and the model it belongs to, its span,
  its languages), so that events long gone can still be related to each
  other, by another rule or from another point of view than the one that
  was in use while they lived.

``what`` is one of the names of ``api.issue_fields`` (``created``,
``merged``, ``merged_into``, ``archived``, ``title``, ``kind``, ``status``,
``public``, ``issue_added``, ``issue_removed``) or one of the three below.

What belongs here. Not everything that is grouped is history. An Event
that the event grouping made enters when it is reported in at least
``MIN_LANGUAGES`` languages or by at least ``MIN_PUBLISHERS`` publishers
(``belongs``): two publishers in one language are a story, not yet history.
A single article never enters by itself; it has no Issue. An Issue that
somebody made, changed or published is a choice of a point of view and
always belongs, and so does every Trend and Epic. An Event may cross the
line days after it began: its first entry is then written at the time it
was made, with every article it has by then, each with its own time, and
``recorded_at`` says when that was written.

What returns every year. A feast whose point is that it returns (Christmas,
Easter, midsummer) is not history in this sense, and the reader of the
History is not shown it. It is told by the titles: an Event of the grouping
most of whose articles name such a feast (``recurring_terms``) has its
entries marked ``recurring``, and ``read`` leaves marked entries out unless
asked. They are marked and not dropped because the titles can mislead both
ways and an entry that was never written cannot be had back: an attack on a
Christmas market is named by Christmas in every headline. News that merely
falls on a feast day is not marked, since few of its headlines name the
day. The seasons themselves (winter, summer) are not looked for: the words
are too common in other news.

Writing is best effort: a write that fails is logged and the change to the
Issue stands. The History is a record beside the work, not a step of it.
"""

from __future__ import annotations

import logging
import re
import uuid
from collections.abc import Iterable, Mapping
from datetime import datetime, timezone
from typing import Any, Optional

from api.db import create_couchdb_doc, fetch_from_couchdb, query_couchdb
from api.db_constants import EVENT_ARTICLE_COPY_OF
from api.issue_fields import (
    ARTICLE,
    HISTORY,
    HISTORY_CREATED,
    HISTORY_ISSUE_ADDED,
    HISTORY_ISSUE_REMOVED,
    HISTORY_MERGED,
    HISTORY_MERGED_INTO,
    ISSUE,
    KIND,
    MEMBERS,
    TITLE,
)

logger = logging.getLogger(__name__)

HISTORY_DB = "history"

ARTICLES_ADDED = "articles_added"
ARTICLES_REMOVED = "articles_removed"
DELETED = "deleted"

# An Event of the event grouping belongs to the History from either of these.
MIN_LANGUAGES = 2
MIN_PUBLISHERS = 3
EVENT_GROUP_ORIGIN = "event_group"  # as api.db_constants names it
# The feasts that return every year, as headlines name them in the languages
# of the feeds (Finnish, English, Swedish, Danish). Whole words or their
# beginnings; "joulukuu" is December and "juli" is July, not the feast.
RECURRING_TERMS = re.compile(
    r"\b("
    r"joulu(?!kuu)\w*|juhannu\w*|pääsiäi\w*|vappu\w*|vapun\w*"
    r"|uudenvuoden\w*|uusivuosi|uuttavuotta|uusi vuosi|uuden vuoden"
    r"|itsenäisyyspäiv\w*|äitienpäiv\w*|isänpäiv\w*|ystävänpäiv\w*"
    r"|christmas\w*|xmas|easter|midsummer\w*|new year\w*|halloween"
    r"|thanksgiving|valentine\w*|boxing day|mother's day|father's day"
    r"|jul|julen|julens|julafton\w*|juldag\w*|julhelg\w*|juleaften\w*"
    r"|påsk\w*|påske\w*|midsommar\w*|sankthans\w*|nyår\w*|nytår\w*"
    r"|valborg\w*"
    r")\b",
    re.IGNORECASE,
)
# An Event is of such a feast when this share of its titles names one.
RECURRING_SHARE = 0.6
# What the entry of a deleted automatic Event keeps of ``event``.
EVENT_KEPT = (
    "centroid",
    "embedding_model",
    "first_published",
    "last_published",
    "languages",
)
# An entry looks up at most this many of the Issues it refers to.
LOOKUP_LIMIT = 50
# How many entries one read answers with at most.
READ_LIMIT = 500
_ID_TIME = "%Y%m%dT%H%M%S%fZ"


def _moment(at: Any) -> datetime:
    """``at`` as a time in UTC; now when it is not a time."""
    if isinstance(at, str):
        try:
            at = datetime.fromisoformat(at.replace("Z", "+00:00"))
        except ValueError:
            at = None
    if not isinstance(at, datetime):
        return datetime.now(timezone.utc)
    if at.tzinfo is None:
        at = at.replace(tzinfo=timezone.utc)
    return at.astimezone(timezone.utc)


def time_key(at: Any) -> str:
    """Where a time falls among the ids of the entries."""
    return _moment(at).strftime(_ID_TIME)


def _coverage(issue: Mapping) -> tuple[list, list]:
    """The languages and the publishers of an automatic Event's articles.

    The publishers that report with a text of their own, as the count of
    sources everywhere else (``event_source_count``).
    """
    event = issue.get("event")
    if not isinstance(event, Mapping):
        return [], []
    listed = event.get("languages")
    languages = sorted({c for c in listed or [] if isinstance(c, str) and c})
    publishers = sorted(
        {
            a["publisher"]
            for a in event.get("articles") or []
            if isinstance(a, Mapping) and isinstance(a.get("publisher"), str)
            # One that repeats another publisher's text is no source.
            and not isinstance(a.get(EVENT_ARTICLE_COPY_OF), str)
        }
        - {""}
    )
    return languages, publishers


def belongs(issue: Optional[Mapping]) -> bool:
    """Is this Issue part of the History? See the module's description."""
    if not isinstance(issue, Mapping):
        return False
    event = issue.get("event")
    if issue.get("origin") != EVENT_GROUP_ORIGIN or not isinstance(event, Mapping):
        return True  # somebody made it
    taken_over = (
        issue.get(KIND) not in (None, "event")
        or issue.get("status") not in (None, "active")
        or bool(issue.get("public"))
        or bool(issue.get("description"))
        or issue.get(TITLE) != event.get(TITLE)
    )
    languages, publishers = _coverage(issue)
    return (
        taken_over
        or len(languages) >= MIN_LANGUAGES
        or len(publishers) >= MIN_PUBLISHERS
    )


def recurring_terms(issue: Mapping) -> list:
    """The yearly feasts that most titles of an automatic Event name.

    Empty when the Event is not of the grouping, when fewer than two of its
    articles have a title, or when less than ``RECURRING_SHARE`` of the
    titles name a feast: news that falls on a feast day is news.
    """
    event = issue.get("event")
    if issue.get("origin") != EVENT_GROUP_ORIGIN or not isinstance(event, Mapping):
        return []
    titles = [
        a["title"]
        for a in event.get("articles") or []
        if isinstance(a, Mapping) and isinstance(a.get("title"), str) and a["title"]
    ]
    if len(titles) < 2:
        return []
    found = [RECURRING_TERMS.findall(title) for title in titles]
    naming = [terms for terms in found if terms]
    if len(naming) < RECURRING_SHARE * len(titles):
        return []
    return sorted({term.lower() for terms in naming for term in terms})


def issue_ref(issue: Mapping) -> dict:
    """An Issue, named so that the entry can be read when the Issue is gone."""
    ref = {
        "type": ISSUE,
        "id": issue.get("_id"),
        KIND: issue.get(KIND),
        TITLE: issue.get(TITLE),
    }
    if issue.get("origin"):
        ref["origin"] = issue["origin"]
    return ref


def _known_articles(issue: Mapping) -> dict:
    """What an automatic Event knows of its articles, by link."""
    event = issue.get("event")
    articles = event.get("articles") if isinstance(event, Mapping) else None
    return {
        a["link"]: a
        for a in articles or []
        if isinstance(a, Mapping) and isinstance(a.get("link"), str)
    }


def _member_ids(issue: Optional[Mapping], member_type: str) -> list:
    members = issue.get(MEMBERS) if isinstance(issue, Mapping) else None
    if not isinstance(members, list):
        return []
    ids = []
    for member in members:
        if isinstance(member, Mapping) and member.get("type") == member_type:
            if member.get("id") is not None and member.get("id") not in ids:
                ids.append(member.get("id"))
    return ids


def article_refs(links: Iterable, *issues: Optional[Mapping]) -> list:
    """The articles at ``links``, with what any of ``issues`` knows of them."""
    known: dict = {}
    for issue in issues:
        if isinstance(issue, Mapping):
            known.update(_known_articles(issue))
    refs = []
    for link in links:
        ref = {"type": ARTICLE, "id": link}
        about = known.get(link, {})
        for name in ("title", "publisher", "published"):
            if about.get(name):
                ref[name] = about[name]
        refs.append(ref)
    return refs


def issue_refs(ids: Iterable, known: Iterable[Mapping] = ()) -> list:
    """The Issues with these ids, each named by kind and title where it can be.

    ``known`` are Issues the caller has at hand; the others are read, since
    the entry has to say what they were after they are gone. One that cannot
    be read is named by its id alone.
    """
    at_hand = {i.get("_id"): i for i in known if isinstance(i, Mapping)}
    refs = []
    for count, issue_id in enumerate(ids):
        issue = at_hand.get(issue_id)
        if issue is None and count < LOOKUP_LIMIT:
            try:
                issue = fetch_from_couchdb("issues", str(issue_id))
            except Exception:  # the helper aborts on an id it does not take
                issue = None
        if isinstance(issue, Mapping) and issue.get("_id") == issue_id:
            refs.append(issue_ref(issue))
        else:
            refs.append({"type": ISSUE, "id": issue_id})
    return refs


def record(
    what: str,
    subject: Mapping,
    at: Any = None,
    refs: Iterable[Mapping] = (),
    by: Optional[Mapping] = None,
    **detail: Any,
) -> bool:
    """Add one entry to the History; False when it could not be written.

    Never raises: the caller has already done what the entry tells.
    """
    moment = _moment(at)
    doc = {
        **detail,
        "_id": f"{time_key(moment)}-{uuid.uuid4().hex[:12]}",
        "type": "history",
        "at": moment.isoformat(),
        "what": what,
        "subject": dict(subject),
    }
    refs = [dict(ref) for ref in refs]
    if refs:
        doc["refs"] = refs
    if by:
        doc["by"] = {k: v for k, v in by.items() if v is not None}
    try:
        if create_couchdb_doc(HISTORY_DB, doc):
            return True
        logger.warning("History: entry %s was refused", doc["_id"])
    except Exception as exc:  # the helper aborts on a failed request
        logger.warning("History: %s of %s not recorded: %s", what, doc["subject"], exc)
    return False


def _entries(issue: Optional[Mapping]) -> list:
    held = issue.get(HISTORY) if isinstance(issue, Mapping) else None
    return [e for e in held if isinstance(e, Mapping)] if isinstance(held, list) else []


def _entry_refs(entry: Mapping, after: Mapping, known: Iterable[Mapping]) -> list:
    """What an entry of an Issue's own history refers to."""
    what = entry.get("what")
    if what == HISTORY_CREATED:
        issues = issue_refs(_member_ids(after, ISSUE), known)
        return article_refs(_member_ids(after, ARTICLE), after) + issues
    for name, key in (
        (HISTORY_MERGED, "from"),
        (HISTORY_MERGED_INTO, "into"),
        (HISTORY_ISSUE_ADDED, "issue"),
        (HISTORY_ISSUE_REMOVED, "issue"),
    ):
        if what == name and entry.get(key):
            return issue_refs([entry[key]], known)
    return []


def _recurring_detail(issue: Mapping) -> dict:
    """The mark of an entry about an Event of a yearly feast, if it is one."""
    terms = recurring_terms(issue)
    return {"recurring": terms} if terms else {}


def _coverage_detail(issue: Mapping) -> dict:
    """How widely an automatic Event is reported, as the entry found it."""
    languages, publishers = _coverage(issue)
    detail: dict = {}
    if languages:
        detail["languages"] = languages
    if publishers:
        detail["publishers"] = publishers
    return detail


def record_issue_write(
    before: Optional[Mapping],
    after: Mapping,
    by: Optional[Mapping] = None,
    known: Iterable[Mapping] = (),
) -> int:
    """Record what a write to an Issue did; the number of entries added.

    ``before`` is the Issue as it was read, None for a new one; ``after``
    as it was written. Each new entry of the Issue's own ``history`` becomes
    an entry here, and so do the articles that joined or left its members,
    which the Issue's own history leaves out. ``by`` says who made the
    write; ``known`` are other Issues the caller has read, to name those the
    entries refer to without reading them again.
    """
    # An Issue that was part of the History stays told when a member that
    # leaves takes it under the measure: what left is recorded too.
    if not belongs(after) and (before is None or not belongs(before)):
        return 0
    late: dict = _recurring_detail(after)
    if before is not None and not belongs(before):
        # It has just become part of the History: told from its beginning.
        before = None
        late["recorded_at"] = datetime.now(timezone.utc).isoformat()
    known = list(known)
    subject = issue_ref(after)
    seen = _entries(before)
    written = 0
    for entry in _entries(after):
        if entry in seen:
            continue
        detail = {k: v for k, v in entry.items() if k not in ("at", "what")}
        detail.update(late)
        if entry.get("what") == HISTORY_CREATED:
            detail.update(_coverage_detail(after))
        written += record(
            str(entry.get("what")),
            subject,
            entry.get("at"),
            _entry_refs(entry, after, known),
            by,
            **detail,
        )
    if before is None:
        return written  # the articles of a new Issue are named with "created"
    held, now_held = _member_ids(before, ARTICLE), _member_ids(after, ARTICLE)
    added = [link for link in now_held if link not in held]
    removed = [link for link in held if link not in now_held]
    if added:
        written += record(
            ARTICLES_ADDED,
            subject,
            refs=article_refs(added, after),
            by=by,
            **_coverage_detail(after),
            **_recurring_detail(after),
        )
    if removed:
        written += record(
            ARTICLES_REMOVED,
            subject,
            refs=article_refs(removed, before),
            by=by,
            **_recurring_detail(after),
        )
    return written


def record_issue_deleted(
    issue: Mapping, reason: str, by: Optional[Mapping] = None, **more: Any
) -> bool:
    """Record that an Issue is gone, with what it held when it went.

    ``more`` goes on the entry as it is (``into`` of a merge). Nothing for
    an Issue that never was part of the History.
    """
    if not belongs(issue):
        return False
    detail: dict = {**more, "reason": reason, **_recurring_detail(issue)}
    event = issue.get("event")
    if isinstance(event, Mapping):
        kept = {name: event[name] for name in EVENT_KEPT if event.get(name)}
        if kept:
            detail["event"] = kept
    return record(
        DELETED,
        issue_ref(issue),
        refs=article_refs(_member_ids(issue, ARTICLE), issue)
        + issue_refs(_member_ids(issue, ISSUE)),
        by=by,
        **detail,
    )


def read(
    since: Any = None,
    until: Any = None,
    limit: int = 100,
    newest_first: bool = True,
    include_recurring: bool = False,
) -> list:
    """The entries between two times, in the order of time.

    Without those marked ``recurring`` (the feasts of every year) unless
    ``include_recurring``.

    Raises the ``requests`` exception when the database cannot be read: an
    empty answer would say that nothing happened.
    """
    span: dict = {}
    if since is not None:
        span["$gte"] = time_key(since)
    if until is not None:
        # Every id of that moment: the id goes on after the time.
        span["$lte"] = time_key(until) + "\ufff0"
    # Every entry when no time is given: an id is above null.
    selector: dict = {"_id": span or {"$gt": None}}
    if not include_recurring:
        selector["recurring"] = {"$exists": False}
    return query_couchdb(
        HISTORY_DB,
        selector=selector,
        limit=max(1, min(int(limit), READ_LIMIT)),
        sort=[{"_id": "desc" if newest_first else "asc"}],
        raise_on_error=True,
    )
