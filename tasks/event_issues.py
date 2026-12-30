"""An event group as an Issue (issue #378).

``tasks.event_groups`` finds the articles about one event. A group that
several publishers report is kept as an Issue, of the shortest kind
(``kind: event``, an Event), so that the stream, the chat and the
agents meet it as they meet any other Issue. The Issue is also where a group
is remembered between runs: the articles themselves are only in the
short-lived store of ``tasks.event_store``.

Such an Issue is marked ``origin: "event_group"`` and carries, under
``event``, what the grouping needs of it:

    articles         the members: id, link, title, published, publisher;
                     the title is what names an article once its own
                     document has expired (#532)
    centroid         the mean of the members' embeddings, for linking
                     Events into trends (#393)
    first_published  \\ the span of the members
    last_published   /

Its ``members`` name the articles by link, as the members of other Issues
do. What a person reads and may change (``title``, ``description``,
``kind``, ``status``, ``public``) is set once, when the Issue is made,
and not written again: later runs only add members and renew ``event``.
A write is made against the latest version of the Issue, so that what a
person or another worker wrote meanwhile is not overwritten.

One run at a time. A run is ``load_groups``, then
``EventGroups.add``, then ``sync``, and the caller must hold a lock over
the three: two runs that each see a part of one event would each make an
Issue for their part, under different ids, and nothing here joins those.
The checks against the latest version keep a late write from undoing
another; they do not make concurrent runs safe.

The rules take the database as an argument (``IssueDb``), so they can be
tested without one; ``CouchIssues`` is the one that writes to CouchDB.
``tasks.event_worker`` is the caller.
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable, Iterable, Mapping, Optional, Protocol

import bleach

from api import history
from api.db import (
    delete_from_couchdb,
    fetch_from_couchdb,
    query_couchdb,
    store_to_couchdb,
    update_couchdb_doc,
)
from api.db_constants import EVENT_ARTICLE_COPY_OF as COPY_OF, EVENT_GROUP_ORIGIN
from api.issue_fields import (
    CLOSED_AT,
    CREATED_AT,
    HISTORY,
    HISTORY_CREATED,
    HISTORY_MERGED,
    HISTORY_MERGED_INTO,
    KIND,
    KIND_EVENT,
    MEMBERS,
    TITLE,
    article_member,
    history_entry,
    with_history,
)
from tasks.event_embedding import EMBEDDING_MODEL
from tasks.event_groups import (
    Article,
    EventGroups,
    copies,
    language_code,
    normalise,
)
from tasks.event_store import pack_embedding

logger = logging.getLogger(__name__)

ORIGIN = EVENT_GROUP_ORIGIN
# Who the History says wrote what this module writes.
BY = {"source": "event_grouping"}
TITLE_CHARS = 200
# More event Issues than this in one window would be a fault somewhere else.
FIND_LIMIT = 5000
UPDATE_ATTEMPTS = 3


@dataclass(frozen=True)
class Source:
    """What an Issue shows of an article that the grouping does not carry."""

    link: str
    title: str = ""


# From the latest version of an Issue, the fields to write, or None to leave
# it: the Issue may have changed since this run read it.
Change = Callable[[dict], Optional[dict]]


class IssueDb(Protocol):
    """The writes this module makes; ``CouchIssues`` is the real one."""

    def create(self, doc: dict) -> bool:
        """Store a new Issue; False when its id is taken or the write fails."""

    def update(self, issue_id: str, change: "Change") -> bool:
        """Merge into the latest version of an Issue the fields ``change``
        gives for it; False when ``change`` gives None or the write fails."""

    def delete(self, issue: dict) -> bool:
        """Delete an Issue."""


def issue_id(article_id: str) -> str:
    """The id of the Issue of the group that began with this article.

    Fixed by the group, so two workers that find the same group at the same
    time make one Issue: the second write meets the id and is refused.
    """
    digest = hashlib.sha256(article_id.encode()).hexdigest()
    return f"event-{digest[:40]}"


def is_event_issue(issue: Mapping) -> bool:
    return issue.get("origin") == ORIGIN and isinstance(issue.get("event"), dict)


def is_untouched(issue: Mapping) -> bool:
    """Is the Issue still as the grouping made it, and so its to remove?

    A person who renames an Event, describes it, lengthens it, seals it,
    publishes it, gives it a member of their own or takes one of its
    members away has taken it over. The
    grouping still adds articles to it but never deletes it.
    """
    if not is_event_issue(issue):
        return False
    event = issue["event"]
    held = issue.get(MEMBERS)
    links = [a.get("link") for a in event.get("articles") or [] if isinstance(a, dict)]
    return (
        issue.get(KIND) == KIND_EVENT
        and issue.get("status") == "active"
        and not issue.get("public")
        and not issue.get("description")
        and issue.get(TITLE) == event.get(TITLE)
        and isinstance(held, list)
        # Each member as the grouping writes it, with nothing changed on it.
        and all(isinstance(m, dict) and m == article_member(m.get("id")) for m in held)
        # Exactly the articles, each once: none added, none taken away.
        and sorted(str(m.get("id")) for m in held) == sorted(map(str, links))
    )


def _member_ids(issue: Mapping) -> list[str]:
    articles = issue.get("event", {}).get("articles")
    if not isinstance(articles, list):
        return []
    return [
        a["id"]
        for a in articles
        if isinstance(a, dict) and isinstance(a.get("id"), str)
    ]


def _is_live(issue: Mapping) -> bool:
    """An event Issue that has not been merged into another."""
    return is_event_issue(issue) and not issue["event"].get("merged_into")


def centroid(articles: Iterable[Article]) -> tuple[float, ...]:
    """The unit-length mean of the embeddings of a group's articles."""
    embeddings = [article.embedding for article in articles]
    if not embeddings:
        return ()
    return normalise([sum(values) / len(embeddings) for values in zip(*embeddings)])


def load_groups(
    window: Iterable[Article],
    issues: Iterable[Mapping],
    waiting: Iterable[str] = (),
) -> EventGroups:
    """The groups as the last run left them: the Issues, and single articles.

    An Issue whose articles are all in the window is a group again. One that
    has lost an article from the window is closed: without that article its
    span and its similarities cannot be checked, so what is left of it is
    kept out of the grouping and it gains no more articles. That only
    happens at the far edge of the window, where a group can no longer grow
    by a new article anyway.

    The ``waiting`` articles of the last ``sync`` are left out, unless an
    Issue holds them: the caller adds them again with the new articles.
    """
    waiting = set(waiting)
    by_id = {article.id: article for article in window}
    groups: dict[str, list[Article]] = {}
    taken: set[str] = set()
    # Two Issues name the same article only when one of them was to go after
    # a merge and could not be retired. The larger one is the group.
    live = [issue for issue in issues if _is_live(issue)]
    for issue in sorted(live, key=lambda i: (-len(_member_ids(i)), i["_id"])):
        ids = [i for i in _member_ids(issue) if i not in taken]
        taken.update(ids)
        if ids and all(i in by_id for i in ids):
            groups[issue["_id"]] = [by_id[i] for i in ids]
    for article_id, article in by_id.items():
        if article_id not in taken and article_id not in waiting:
            groups[article_id] = [article]
    return EventGroups(groups)


def _iso(moment: datetime) -> str:
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).isoformat()


def _title(title: str) -> str:
    return bleach.clean(title or "", tags=[], strip=True).strip()[:TITLE_CHARS]


def _languages(members: Iterable[Article], before: Iterable[Mapping] = ()) -> list:
    """The languages of a group's articles, for the Issue to list (#469).

    A group only grows, so what the Issues of its articles listed ``before``
    (their ``event``) still holds; that keeps the languages of articles
    stored before the grouping carried one. An article whose language is not
    known adds none.
    """
    codes = {article.language for article in members}
    for event in before:
        known = event.get("languages") if isinstance(event, Mapping) else None
        if isinstance(known, list):
            codes |= {language_code(code) for code in known}
    return sorted(code for code in codes if code)


def _article_titles(
    titles: Mapping[str, str], before: Iterable[Optional[Mapping]]
) -> dict[str, str]:
    """The title of each article: as stored before, else as just looked up.

    Only an article that no Issue names yet is looked up, so the title of
    one that an Issue holds is the one that Issue has.
    """
    known = {i: _title(t) for i, t in titles.items() if t}
    for event in before:
        articles = event.get("articles") if isinstance(event, Mapping) else None
        for article in articles or []:
            if isinstance(article, dict) and isinstance(article.get("title"), str):
                known[article.get("id")] = article["title"]
    return {i: t for i, t in known.items() if t}


def _event(
    members: list[Article],
    links: Mapping[str, str],
    title: str,
    before: Iterable[Optional[Mapping]] = (),
    titles: Optional[Mapping[str, str]] = None,
) -> dict:
    before = list(before)
    members = sorted(members, key=lambda a: (a.published, a.id))
    named = _article_titles(titles or {}, before)
    copied = copies(members)
    return {
        # The name the grouping gave; a different ``title`` is a person's.
        TITLE: title,
        "articles": [
            {
                "id": a.id,
                "link": links[a.id],
                # What the article was called: its document expires before
                # the Issue does (#532). Left out when it is not known.
                **({"title": named[a.id]} if a.id in named else {}),
                "published": _iso(a.published),
                "publisher": a.publisher,
                # Another publisher's text again: not a source of its own.
                **({COPY_OF: copied[a.id]} if a.id in copied else {}),
            }
            for a in members
        ],
        "centroid": pack_embedding(centroid(members)),
        # The model the centroid belongs to: one of another model cannot be
        # compared with it (#532).
        "embedding_model": EMBEDDING_MODEL,
        "first_published": _iso(members[0].published),
        "last_published": _iso(members[-1].published),
        "languages": _languages(members, before),
    }


def _issue_members(existing: Optional[list], event: Mapping) -> list[dict]:
    """The Issue's members there are, then one for each article not yet named."""
    held = []
    if isinstance(existing, list):
        held = [m for m in existing if isinstance(m, dict)]
    named = {m.get("id") for m in held}
    for article in event["articles"]:
        if article["link"] not in named:
            held.append(article_member(article["link"]))
            named.add(article["link"])
    return held


def _known_links(issues: Iterable[Mapping]) -> dict[str, str]:
    links = {}
    for issue in issues:
        for article in issue.get("event", {}).get("articles") or []:
            if isinstance(article, dict) and isinstance(article.get("link"), str):
                links[article.get("id")] = article["link"]
    return links


def _survivor(issues: list[Mapping]) -> Mapping:
    """Of the Issues of groups that merged, the one that stays.

    One that a person has taken over, before one that nobody has touched;
    then the one that was made first, so the id that has been around longest
    is the one that lasts.
    """
    return min(
        issues,
        key=lambda i: (is_untouched(i), str(i.get(CREATED_AT) or ""), i["_id"]),
    )


@dataclass(frozen=True)
class Outcome:
    """What a call to ``sync`` reports."""

    # (gone, stays) for each Issue whose group merged into that of another.
    merged: tuple[tuple[str, str], ...] = ()
    # The articles of groups that no Issue holds in full after the call.
    waiting: frozenset[str] = frozenset()
    # How many Issues were made, changed or removed.
    written: int = 0


class _Counted:
    """An ``IssueDb`` that counts the writes that were made."""

    def __init__(self, db: IssueDb) -> None:
        self._db = db
        self.written = 0

    def create(self, doc: dict) -> bool:
        done = self._db.create(doc)
        self.written += bool(done)
        return done

    def update(self, issue_id: str, change: Change) -> bool:
        done = self._db.update(issue_id, change)
        self.written += bool(done)
        return done

    def delete(self, issue: dict) -> bool:
        done = self._db.delete(issue)
        self.written += bool(done)
        return done


def sync(
    groups: EventGroups,
    issues: Iterable[Mapping],
    sources: Callable[[list[str]], Mapping[str, Source]],
    db: IssueDb,
    now: Optional[datetime] = None,
) -> Outcome:
    """Make the stored Issues match the groups.

    ``issues`` are the event Issues that ``groups`` was loaded from, and
    ``sources`` gives link and title for articles that no Issue names yet.
    A group that several publishers report gets an Issue, or its Issue gets
    the group's new articles. When groups with an Issue each have merged,
    one Issue stays and takes the articles of the others; each pair
    ``(gone, stays)`` is reported so that whatever refers to an Issue by id
    (#393) can follow. An untouched Issue that went is deleted; one that a
    person has taken over is left as it is and only marked as merged.

    A group is remembered only by its Issue. When the Issue could not be
    written, or an article has no link yet, or the group is not one to keep
    as an Issue, its articles are reported as ``waiting``: the caller hands
    them to ``EventGroups.add`` again with the next new articles, which
    finds the same links again. Without that the group would be forgotten.
    """
    now = now or datetime.now(timezone.utc)
    db = _Counted(db)
    live = [issue for issue in issues if _is_live(issue)]
    links = _known_links(live)
    issues_of_article: dict[str, list[Mapping]] = {}
    for issue in live:
        for article_id in _member_ids(issue):
            issues_of_article.setdefault(article_id, []).append(issue)

    several = {
        group_id: members
        for group_id, members in groups.groups().items()
        if len(members) > 1
    }
    flagged = {g: m for g, m in several.items() if groups.is_flagged(g)}
    unknown = sorted(
        {a.id for members in flagged.values() for a in members if a.id not in links}
    )
    found = sources(unknown) if unknown else {}
    links.update({i: s.link for i, s in found.items() if s.link})

    titles = {i: s.title for i, s in found.items()}
    merged: list[tuple[str, str]] = []
    waiting: set[str] = set()
    for group_id, members in sorted(several.items()):
        ids = {a.id for a in members}
        gone = None
        if group_id not in flagged:
            pass  # not one to keep as an Issue
        elif not ids <= links.keys():
            logger.warning("Event group %s waits: an article has no link", group_id)
        else:
            stored = {
                issue["_id"]: issue
                for a in members
                for issue in issues_of_article.get(a.id, ())
            }
            gone = _store(members, links, titles, stored, db, now)
        if gone is None:
            waiting |= ids
        else:
            merged += gone
    return Outcome(tuple(merged), frozenset(waiting), db.written)


def _store(
    members: list[Article],
    links: Mapping[str, str],
    titles: Mapping[str, str],
    stored: Mapping[str, Mapping],
    db: IssueDb,
    now: datetime,
) -> Optional[list[tuple[str, str]]]:
    """Write one group; the Issues that merged, or None when it must wait."""
    ids = {a.id for a in members}
    if not stored:
        first = min(members, key=lambda a: (a.published, a.id)).id
        event = _event(members, links, _title(titles.get(first, "")), titles=titles)
        if db.create(_new_issue(event, now)):
            return []
        logger.warning("Could not store the event Issue of the group of %s", first)
        return None

    stays = _survivor(list(stored.values()))
    # An Issue that is about to go may list a language the one that stays
    # does not: a run that moved its articles but could not retire it leaves
    # the two like that. The list is renewed before the other is removed.
    listed = set(_languages((), [stays.get("event")]))
    brought = set(_languages((), (i.get("event") for i in stored.values())))
    went = sorted(i for i in stored if i != stays["_id"])
    if set(_member_ids(stays)) != ids or brought - listed or _unrecorded(stays, went):

        def add_members(latest: dict) -> Optional[dict]:
            # Another worker may have written since this run read the Issue.
            # If it added an article this run does not know, the run's own
            # picture is the stale one: leave the Issue and group again.
            if not _is_live(latest) or set(_member_ids(latest)) - ids:
                return None
            # The Issues that go into this one bring their languages along.
            before = [latest["event"], *(i.get("event") for i in stored.values())]
            event = _event(
                members, links, latest["event"].get(TITLE, ""), before, titles
            )
            return {
                MEMBERS: _issue_members(latest.get(MEMBERS), event),
                "event": event,
                **_merges_recorded(latest, went, now),
            }

        if not db.update(stays["_id"], add_members):
            logger.warning("Could not update the event Issue %s", stays["_id"])
            return None  # the others keep their articles until this succeeds

    merged = []
    for gone in stored.values():
        if gone["_id"] != stays["_id"] and _retire(gone, stays["_id"], ids, db, now):
            merged.append((gone["_id"], stays["_id"]))
    return merged


def _unrecorded(issue: Mapping, went: Iterable[str]) -> list[str]:
    """Of the Issues that went into this one, those its history does not name."""
    history = issue.get(HISTORY)
    named = {
        entry.get("from")
        for entry in (history if isinstance(history, list) else [])
        if isinstance(entry, dict) and entry.get("what") == HISTORY_MERGED
    }
    return [gone for gone in went if gone not in named]


def _merges_recorded(issue: Mapping, went: Iterable[str], now: datetime) -> dict:
    """The history to write for the Issues that went into this one, if any.

    The id of an Issue that goes is kept here, where it can still be found:
    an untouched one is deleted (#532).
    """
    merges = [
        history_entry(HISTORY_MERGED, now, **{"from": gone})
        for gone in _unrecorded(issue, went)
    ]
    return {HISTORY: with_history(issue, *merges)} if merges else {}


def _new_issue(event: dict, now: datetime) -> dict:
    return {
        "_id": issue_id(event["articles"][0]["id"]),
        "type": "issue",
        "origin": ORIGIN,
        TITLE: event[TITLE],
        "description": "",
        MEMBERS: _issue_members([], event),
        KIND: KIND_EVENT,
        "status": "active",
        "public": False,
        CREATED_AT: _iso(now),
        CLOSED_AT: None,
        HISTORY: [history_entry(HISTORY_CREATED, now)],
        "event": event,
    }


def _retire(
    issue: Mapping, into: str, moved: set[str], db: IssueDb, now: datetime
) -> bool:
    """Remove an Issue whose group merged into that of another.

    ``moved`` are the articles the Issue that stays now holds.

    Deleted when untouched. The delete names the version this run read, so
    it is refused if a person has changed the Issue meanwhile; the next run
    then sees the change and only marks the Issue.
    """
    if is_untouched(issue):
        done = db.delete(dict(issue))
        if done:
            # Under its own id too: the Issue that stays records the merge,
            # but a reader who follows this one would find it end unsaid.
            history.record_issue_deleted(issue, "merged", BY, into=into)
    else:

        def mark(latest: dict) -> Optional[dict]:
            # Not live any more: another worker has already marked it, perhaps
            # as merged into a different Issue, and reported that. The mark
            # that is there stands.
            if not _is_live(latest):
                return None
            # An article added meanwhile is not in the Issue that stays. The
            # Issue is left as it is; the next run reads it with the article.
            if set(_member_ids(latest)) - moved:
                return None
            return {
                "event": {**latest["event"], "merged_into": into},
                HISTORY: with_history(
                    latest, history_entry(HISTORY_MERGED_INTO, now, into=into)
                ),
            }

        done = db.update(issue["_id"], mark)
    if not done:
        logger.warning("Could not retire the event Issue %s", issue["_id"])
    return done


class CouchIssues:
    """The event Issues, in CouchDB.

    ``by`` is who the History says made the writes; the Trends of
    ``tasks.trend_issues`` are written through this too.
    """

    def __init__(self, by: Optional[Mapping] = None) -> None:
        self._by = dict(by or BY)

    def find(self, since: datetime) -> list[dict]:
        """The event Issues whose latest article is no older than ``since``.

        Older ones cannot gain an article. Raises when the query fails or
        its answer is cut off at ``FIND_LIMIT``: a caller that took either
        for "these are all the Issues" would make the missing ones again.
        """
        found = query_couchdb(
            "issues",
            selector={
                "type": "issue",
                "origin": ORIGIN,
                "event.last_published": {"$gte": _iso(since)},
            },
            limit=FIND_LIMIT,
            raise_on_error=True,
        )
        if len(found) >= FIND_LIMIT:
            # A cut-off answer would hide Issues, and their groups would be
            # made a second time.
            raise RuntimeError(
                f"{len(found)} event Issues in the window: more than can be read"
            )
        # api.db reads an Issue not yet renamed with the new names (#408).
        return found

    def create(self, doc: dict) -> bool:
        try:
            store_to_couchdb("issues", doc)
            history.record_issue_write(None, doc, self._by)
            return True
        except Exception as exc:  # the helper aborts on any refusal, 409 included
            logger.info("Event Issue %s was not stored: %s", doc.get("_id"), exc)
            return False

    def update(self, issue_id: str, change: Change) -> bool:
        """Write what ``change`` gives for the latest version of the Issue.

        The write names that version; when another write got in between it
        is refused, and the latest version is read and changed again.
        """
        try:
            for _ in range(UPDATE_ATTEMPTS):
                latest = fetch_from_couchdb("issues", issue_id)
                if not isinstance(latest, dict) or "_rev" not in latest:
                    return False
                # An Issue not yet renamed is read with the new names
                # (api.db, #408) and so written back whole with them.
                updates = change(dict(latest))
                if updates is None:
                    return False
                written = {**latest, **updates}
                if update_couchdb_doc("issues", issue_id, written):
                    history.record_issue_write(latest, written, self._by)
                    return True
        except Exception as exc:
            logger.warning("Event Issue %s was not updated: %s", issue_id, exc)
        return False

    def delete(self, issue: dict) -> bool:
        try:
            return bool(delete_from_couchdb("issues", issue["_id"], issue["_rev"]))
        except Exception as exc:
            logger.warning("Event Issue %s was not deleted: %s", issue.get("_id"), exc)
            return False
