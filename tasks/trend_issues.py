"""Events linked into trends (issue #393).

``tasks.event_issues`` keeps the articles about one event as an Issue, an
Event of at most three days. A subject that lasts is reported as a series
of such Events, and nothing connects them. Here Events are linked by the
closeness of their centroids, and Events that are linked form a Trend: an
Issue of ``kind: trend`` whose members are the Events.

An article never joins a Trend; it belongs to an Event, and the Event to a
Trend. So a single article cannot stretch a Trend: an Event exists only
when several publishers report it.

Trends may overlap. Moirai is one collector and its readers have
viewpoints: an Event (a drone shot down in Finland) can belong to the war
it is a part of and to a subject of its own (autonomous weapons), and
pressing it into one of them loses the other. So this is not a division of
the Events into groups:

- An Event joins every open Trend that it is close to, by two measures at
  once: its centroid is close to the Trend's (``TREND_SIMILARITY``) and it
  is linked to at least one Event of the Trend (``LINK_SIMILARITY``). A link
  alone is not enough: Events chained through single links gathered a whole
  topic, and unrelated Events with it, in the trial of #393.
- Two linked Events that no Trend holds together begin a Trend of their
  own, even when each is in other Trends.
- A Trend most of whose Events (``FOLD_SHARE``) are in another Trend of
  about its size is that Trend again and not a viewpoint of its own: it is
  folded into the other, which takes the Events it lacked. A small Trend
  inside a large one stays: the missile that reached Finland is a subject
  by itself and a part of what Russia does to Europe. Two Trends can begin in one
  run from different pairs and grow into the same Events; in production
  the first run left one subject as two Trends of the same fifteen Events.
  A Trend that a person has changed is not folded.
- Otherwise Trends are not joined, and an Event never leaves one.
- A Trend that a person closed (``status: closed``) takes no more Events.
  Two Events it holds still count as held together, so the pair does not
  begin a Trend again; a new Event linked to one of them may begin one.

Such a Trend is marked ``origin: "trend_link"`` and carries, under
``trend``, what the linking needs of it:

    events           the Events: id, title, first_published, last_published;
                     what names an Event once its Issue is gone
    centroid         the mean of the Events' centroids
    embedding_model  the model the centroid belongs to
    first_published  \\ the span of the Events
    last_published   /
    languages        the languages of the Events' articles

Its ``members`` name the Events by the id of their Issue. What a person
reads and may change (``title``, ``description``, ``kind``, ``status``,
``public``) is set once, when the Trend is made. A member that a person
takes away is not put back: later runs add only the Events that join.

When two Events merge (``tasks.event_issues``), the id of one disappears.
A Trend that named it names the one that stays instead; a Trend that named
both names it once. Two Trends do not become one by that.

A Trend does not keep the articles of its Events, and an Event is not kept
longer for being in a Trend (``tasks.cleanup_task``): the Event stays as
long as other automatic Events do (``EVENT_ARCHIVE_DAYS``), and the Trend
remembers what it was called and when.

Off unless ``EVENT_TRENDS_ENABLED`` is true, and of no effect without the
event groups (``EVENT_EMBEDDING_ENABLED``). The thresholds were read from
one month of data (#393) and belong to the embedding model; they have not
been measured against a labelled sample.

The rules take what they read as arguments, so they can be tested without
a database; ``run`` reads and writes CouchDB and is called by
``tasks.event_worker`` under the grouping lock.
"""

from __future__ import annotations

import hashlib
import logging
import os
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Iterable, Mapping, Optional

from api import history
from api.db import query_couchdb
from api.db_constants import TREND_LINK_ORIGIN
from api.extensions import get_redis_client
from api.issue_fields import (
    CLOSED_AT,
    CREATED_AT,
    HISTORY,
    HISTORY_CREATED,
    HISTORY_MERGED,
    ISSUE,
    KIND,
    KIND_TREND,
    MEMBERS,
    STATUS_CLOSED,
    TITLE,
    history_entry,
    recorded_change,
)
from tasks import event_issues
from tasks.event_embedding import EMBEDDING_MODEL
from tasks.event_groups import GROUP_MAX_SPAN, embedding_similarity, normalise
from tasks.event_issues import Change, IssueDb
from tasks.event_store import pack_embedding, unpack_embedding

logger = logging.getLogger(__name__)

ORIGIN = TREND_LINK_ORIGIN
# Who the History says wrote what this module writes.
BY = {"source": "trend_linking"}

# Two Events are linked when their centroids are this close (#393).
LINK_SIMILARITY = 0.75
# An Event joins a Trend whose centroid is this close, if it is also linked
# to one of the Trend's Events.
TREND_SIMILARITY = 0.75
# A Trend is folded into one that holds this share of its Events and is
# not much larger: it has at least this share of the other's size. A small
# Trend inside a large one is a part of it seen by itself, and stays.
FOLD_SHARE = 0.8
# Events are compared with those of this many days, and a Trend takes new
# Events while its latest one is no older.
LINK_WINDOW = timedelta(days=30)
# An Event can gain articles for this long, and its centroid moves with
# them: only such Events are looked at again by a run.
RECENT = GROUP_MAX_SPAN + timedelta(days=1)
# A run compares every recent Event with every Event of the window, so it is
# made no more often than this.
RUN_INTERVAL = timedelta(minutes=30)
RUN_KEY = "events:trends:ran"
# More Trends than this in one window would be a fault somewhere else.
FIND_LIMIT = 5000

_TRUE = frozenset({"1", "true", "yes", "on"})


def trends_enabled() -> bool:
    return os.environ.get("EVENT_TRENDS_ENABLED", "").strip().lower() in _TRUE


@dataclass(frozen=True)
class Event:
    """What the linking reads of an Event."""

    id: str
    title: str
    centroid: tuple[float, ...]
    first_published: str
    last_published: str
    languages: tuple[str, ...] = ()

    def summary(self) -> dict:
        return {
            "id": self.id,
            TITLE: self.title,
            "first_published": self.first_published,
            "last_published": self.last_published,
        }


@dataclass
class _Trend:
    """A Trend while a run works on it."""

    id: str
    events: dict[str, dict]  # by Event id, in the order they joined
    centroid: tuple[float, ...]
    languages: set[str]
    stored: Optional[Mapping] = None  # the Issue as read; None for a new one
    added: list[str] = field(default_factory=list)
    moved: dict[str, str] = field(default_factory=dict)  # gone -> stays
    changed: bool = False
    # Closed by a person: it is still followed through merges and kept up
    # to date, but takes no more Events.
    closed: bool = False
    # Changed by a person (or closed): it is not folded into another.
    touched: bool = False
    # The Trend this one was folded into, when most of its Events are there.
    folded_into: Optional[str] = None

    @property
    def last_published(self) -> str:
        return max((e.get("last_published") or "" for e in self.events.values()))

    @property
    def first_published(self) -> str:
        return min((e.get("first_published") or "" for e in self.events.values()))


@dataclass(frozen=True)
class Outcome:
    """What a run reports."""

    made: int = 0
    changed: int = 0
    joined: int = 0  # Events that joined a Trend, new Trends included
    folded: int = 0  # stored Trends removed as another Trend again


def is_trend_issue(issue: Mapping) -> bool:
    return issue.get("origin") == ORIGIN and isinstance(issue.get("trend"), dict)


def is_untouched(issue: Mapping) -> bool:
    """Is the Trend still as the linking made it, and so its to remove?

    A person who renames a Trend, describes it, closes it, publishes it,
    changes its kind or gives or takes a member has taken it over.
    """
    if not is_trend_issue(issue):
        return False
    trend = issue["trend"]
    listed = trend.get("events")
    held = issue.get(MEMBERS)
    if not isinstance(listed, list) or not isinstance(held, list):
        return False
    ids = [e.get("id") for e in listed if isinstance(e, dict)]
    return (
        issue.get(KIND) == KIND_TREND
        and issue.get("status") == "active"
        and not issue.get("public")
        and not issue.get("description")
        and issue.get(TITLE) == trend.get(TITLE)
        and all(isinstance(m, dict) and m == issue_member(m.get("id")) for m in held)
        and sorted(str(m.get("id")) for m in held) == sorted(map(str, ids))
    )


def trend_id(first: str, second: str) -> str:
    """The id of the Trend that began with these two Events.

    Fixed by the pair, so the same pair found twice makes one Trend: the
    second write meets the id and is refused.
    """
    digest = hashlib.sha256(f"{first} {second}".encode()).hexdigest()
    return f"trend-{digest[:40]}"


def _iso(moment: datetime) -> str:
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).isoformat()


def _centroid(packed: object) -> Optional[tuple[float, ...]]:
    try:
        return unpack_embedding(packed)  # type: ignore[arg-type]
    except Exception:
        return None


def events_of(issues: Iterable[Mapping]) -> list[Event]:
    """The Events that can be linked: live, with a centroid of this model.

    One that merged into another is left out, and so is one whose centroid
    is of another embedding model or cannot be read: it cannot be compared.
    """
    events = []
    for issue in issues:
        if not event_issues.is_event_issue(issue):
            continue
        event = issue["event"]
        # An Event last written before #532 names no model. There has been
        # one model since the grouping began, so its centroid is of this one.
        model = event.get("embedding_model") or EMBEDDING_MODEL
        if event.get("merged_into") or model != EMBEDDING_MODEL:
            continue
        centroid = _centroid(event.get("centroid"))
        first, last = event.get("first_published"), event.get("last_published")
        if not centroid or not isinstance(first, str) or not isinstance(last, str):
            continue
        languages = event.get("languages")
        events.append(
            Event(
                id=issue["_id"],
                title=str(issue.get(TITLE) or event.get(TITLE) or ""),
                centroid=centroid,
                first_published=first,
                last_published=last,
                languages=tuple(
                    code
                    for code in (languages if isinstance(languages, list) else [])
                    if isinstance(code, str)
                ),
            )
        )
    return sorted(events, key=lambda e: (e.first_published, e.id))


def merges_of(issues: Iterable[Mapping]) -> dict[str, str]:
    """Where each Event that merged went: the id that is gone, the id that stays.

    Read from what a merge leaves: the Issue that stays has it in its
    history (``merged``, ``from``), and one a person had taken over stays
    itself, marked ``event.merged_into``. Followed to the end, so a chain of
    merges names the last Issue.
    """
    went: dict[str, str] = {}
    for issue in issues:
        if event_issues.is_event_issue(issue):
            _note_merges(issue, went)
    return {gone: _last(gone, went) for gone in went}


def _note_merges(issue: Mapping, went: dict[str, str]) -> None:
    """Add to ``went`` what one Issue says of merges."""
    into = issue["event"].get("merged_into")
    if isinstance(into, str) and into:
        went[issue["_id"]] = into
    for entry in issue.get(HISTORY) or []:
        if not isinstance(entry, Mapping) or entry.get("what") != HISTORY_MERGED:
            continue
        gone = entry.get("from")
        if isinstance(gone, str) and gone and gone != issue["_id"]:
            went.setdefault(gone, issue["_id"])


def _last(gone: str, went: Mapping[str, str]) -> str:
    """The Issue at the end of the merges that began with ``gone``."""
    stays, seen = went[gone], {gone}
    while stays in went and stays not in seen:
        seen.add(stays)
        stays = went[stays]
    return stays


def _mean(centroids: Iterable[tuple[float, ...]]) -> tuple[float, ...]:
    centroids = list(centroids)
    return normalise([sum(values) / len(centroids) for values in zip(*centroids)])


def _load(issue: Mapping) -> Optional[_Trend]:
    """A stored Trend, or None when it cannot be worked on."""
    trend = issue["trend"]
    centroid = _centroid(trend.get("centroid"))
    listed = trend.get("events")
    if not centroid or not isinstance(listed, list):
        return None
    if trend.get("embedding_model") != EMBEDDING_MODEL:
        return None
    events = {
        e["id"]: dict(e)
        for e in listed
        if isinstance(e, dict) and isinstance(e.get("id"), str)
    }
    if not events:
        return None
    languages = trend.get("languages")
    return _Trend(
        id=issue["_id"],
        events=events,
        centroid=centroid,
        languages=set(languages if isinstance(languages, list) else []),
        stored=issue,
        closed=issue.get("status") == STATUS_CLOSED,
        touched=not is_untouched(issue),
    )


def _follow_merges(trend: _Trend, went: Mapping[str, str]) -> None:
    """Name the Event that stays in place of each one that merged into it."""
    if not any(event_id in went for event_id in trend.events):
        return
    events: dict[str, dict] = {}
    for event_id, summary in trend.events.items():
        stays = went.get(event_id, event_id)
        if stays != event_id:
            trend.moved[event_id] = stays
            summary = {**summary, "id": stays}
        events.setdefault(stays, summary)
    trend.events = events
    trend.changed = True


def _refresh(trend: _Trend, by_id: Mapping[str, Event]) -> None:
    """Bring what the Trend says of its Events up to what they are now.

    The centroid is the mean of the Events' own when all of them can still
    be read; otherwise it stays, and moves only by the Events that join.
    """
    for event_id in trend.events:
        event = by_id.get(event_id)
        if event is None:
            continue
        if trend.events[event_id] != event.summary():
            trend.events[event_id] = event.summary()
            trend.changed = True
        if not set(event.languages) <= trend.languages:
            trend.languages |= set(event.languages)
            trend.changed = True
    if trend.changed and all(event_id in by_id for event_id in trend.events):
        trend.centroid = _mean(by_id[event_id].centroid for event_id in trend.events)


def _join(trend: _Trend, event: Event) -> None:
    held = len(trend.events)
    trend.centroid = normalise(
        [
            (mean * held + value) / (held + 1)
            for mean, value in zip(trend.centroid, event.centroid)
        ]
    )
    trend.events[event.id] = event.summary()
    trend.languages |= set(event.languages)
    trend.added.append(event.id)
    trend.changed = True


class _Links:
    """Which Events are linked; each pair is compared once."""

    def __init__(self, by_id: Mapping[str, Event]) -> None:
        self._by_id = by_id
        self._known: dict[tuple[str, str], bool] = {}

    def linked(self, a: str, b: str) -> bool:
        if a == b or a not in self._by_id or b not in self._by_id:
            return False
        key = (a, b) if a < b else (b, a)
        if key not in self._known:
            self._known[key] = (
                embedding_similarity(self._by_id[a].centroid, self._by_id[b].centroid)
                >= LINK_SIMILARITY
            )
        return self._known[key]


def _accepts(trend: _Trend, event: Event, links: _Links) -> bool:
    """Is the Event close to the Trend as a whole and linked to one of its Events?"""
    if embedding_similarity(event.centroid, trend.centroid) < TREND_SIMILARITY:
        return False
    return any(links.linked(event.id, other) for other in trend.events)


def link(
    events: Iterable[Event],
    trends: Iterable[Mapping],
    went: Optional[Mapping[str, str]] = None,
    now: Optional[datetime] = None,
) -> list[_Trend]:
    """The Trends that a run has to write: the new ones and those that changed.

    ``events`` are the live Events of the window, ``trends`` the stored
    Trends, ``went`` where merged Events went (``merges_of``).
    """
    now = now or datetime.now(timezone.utc)
    events = sorted(events, key=lambda e: (e.first_published, e.id))
    by_id = {event.id: event for event in events}
    links = _Links(by_id)
    work: dict[str, _Trend] = {}
    for issue in sorted(trends, key=lambda i: i["_id"]):
        trend = _load(issue) if is_trend_issue(issue) else None
        if trend is not None:
            _follow_merges(trend, went or {})
            _refresh(trend, by_id)
            work[trend.id] = trend

    open_since = _iso(now - LINK_WINDOW)
    recent_since = _iso(now - RECENT)
    for event in events:
        if event.last_published >= recent_since:
            _join_open_trends(event, work, links, open_since)
            _begin_trends(event, events, work, links, open_since)
    _fold(work, by_id)
    return [trend for trend in work.values() if trend.changed]


def _fold(work: Mapping[str, _Trend], by_id: Mapping[str, Event]) -> None:
    """Fold each Trend that is another Trend again into that one.

    The smallest first, each into the largest Trend that holds
    ``FOLD_SHARE`` of its Events; that one takes the Events it lacked, so
    nothing a Trend held is lost. A Trend a person changed stays, and a
    closed one takes nothing.
    """
    order = sorted(work.values(), key=_rank)
    for small in order:
        if small.touched:
            continue
        into = _larger_twin(small, order)
        if into is None:
            continue
        _take(into, small, by_id)
        small.folded_into = into.id
        small.changed = True
    # A Trend folded into one that was folded in turn went, with its Events,
    # into the last of them: that is the one to name, and the one whose
    # write its removal waits for.
    for trend in order:
        while trend.folded_into and work[trend.folded_into].folded_into:
            trend.folded_into = work[trend.folded_into].folded_into


def _take(into: _Trend, small: _Trend, by_id: Mapping[str, Event]) -> None:
    """Give ``into`` the Events of ``small`` that it lacks."""
    for event_id, summary in small.events.items():
        if event_id in into.events:
            continue
        event = by_id.get(event_id)
        if event is not None:
            _join(into, event)
            continue
        # An Event out of the window: listed as the folded Trend knew it.
        into.events[event_id] = summary
        into.added.append(event_id)
        into.changed = True


def _rank(trend: _Trend) -> tuple:
    """The order in which Trends give way: the lowest is folded first.

    The smaller into the larger. Of two of one size, the one nobody changed
    into the one a person changed, whatever their ids; else the earlier id
    into the later.
    """
    return (len(trend.events), trend.touched, trend.id)


def _larger_twin(small: _Trend, trends: Iterable[_Trend]) -> Optional[_Trend]:
    """The largest Trend of about its size that holds most Events of ``small``."""
    best = None
    for other in trends:
        if other is small or other.closed or other.folded_into:
            continue
        if _rank(other) < _rank(small):
            continue
        if len(small.events) < FOLD_SHARE * len(other.events):
            continue  # a part of the other, not the other again
        shared = sum(1 for event_id in small.events if event_id in other.events)
        if shared < FOLD_SHARE * len(small.events):
            continue
        if best is None or _rank(other) > _rank(best):
            best = other
    return best


def _join_open_trends(
    event: Event, work: Mapping[str, _Trend], links: _Links, open_since: str
) -> None:
    """Add the Event to every open Trend that accepts it.

    Open: not closed by a person, and its latest Event within the window.
    """
    for trend in work.values():
        if trend.closed or event.id in trend.events:
            continue
        if trend.last_published < open_since:
            continue
        if _accepts(trend, event, links):
            _join(trend, event)


def _together(a: Event, b: Event, work: Mapping[str, _Trend]) -> bool:
    return any(a.id in t.events and b.id in t.events for t in work.values())


def _begin_trends(
    event: Event,
    events: Iterable[Event],
    work: dict[str, _Trend],
    links: _Links,
    open_since: str,
) -> None:
    """Begin a Trend with each linked Event that shares none with this one.

    The two are then a subject that no Trend holds yet. The other Event is
    first offered the Trends of this one: it may be an Event that no run
    has looked at since those Trends began.
    """
    for other in events:
        if not links.linked(event.id, other.id) or _together(event, other, work):
            continue
        for trend in work.values():
            if event.id in trend.events:
                _join_open_trends(other, {trend.id: trend}, links, open_since)
        if _together(event, other, work):
            continue
        first, second = sorted((event, other), key=lambda e: (e.first_published, e.id))
        new = _Trend(
            id=trend_id(first.id, second.id),
            events={first.id: first.summary(), second.id: second.summary()},
            centroid=_mean([first.centroid, second.centroid]),
            languages=set(first.languages) | set(second.languages),
            added=[first.id, second.id],
            changed=True,
        )
        # The id is taken when a stored Trend began with the same pair.
        work.setdefault(new.id, new)


def _data(trend: _Trend) -> dict:
    """What is stored under ``trend``."""
    events = sorted(
        trend.events.values(),
        key=lambda e: (e.get("first_published") or "", e["id"]),
    )
    return {
        # The name the linking gave; a different ``title`` is a person's.
        TITLE: events[0].get(TITLE) or "",
        "events": events,
        "centroid": pack_embedding(trend.centroid),
        "embedding_model": EMBEDDING_MODEL,
        "first_published": trend.first_published,
        "last_published": trend.last_published,
        "languages": sorted(code for code in trend.languages if code),
    }


def issue_member(issue_id: str) -> dict:
    return {"type": ISSUE, "id": issue_id}


def _new_issue(trend: _Trend, now: datetime) -> dict:
    data = _data(trend)
    return {
        "_id": trend.id,
        "type": "issue",
        "origin": ORIGIN,
        TITLE: data[TITLE],
        "description": "",
        MEMBERS: [issue_member(e["id"]) for e in data["events"]],
        KIND: KIND_TREND,
        "status": "active",
        "public": False,
        CREATED_AT: _iso(now),
        CLOSED_AT: None,
        HISTORY: [history_entry(HISTORY_CREATED, now)],
        "trend": data,
    }


def _members(held: object, trend: _Trend) -> list:
    """The members there are, with merged Events renamed and new ones added.

    A member that a person took away is not put back: only the Events that
    joined in this run are added.
    """
    members = []
    named: set = set()
    for member in held if isinstance(held, list) else []:
        if isinstance(member, dict) and member.get("type") == ISSUE:
            stays = trend.moved.get(member.get("id"), member.get("id"))
            if stays in named:
                continue
            named.add(stays)
            member = {**member, "id": stays}
        members.append(member)
    for event_id in trend.added:
        if event_id not in named:
            members.append(issue_member(event_id))
            named.add(event_id)
    return members


def write(trends: Iterable[_Trend], db: IssueDb, now: datetime) -> Outcome:
    """Store the Trends of a run."""
    trends = list(trends)
    made = changed = joined = 0
    written: set[str] = set()
    for trend in trends:
        if trend.folded_into:
            continue
        if trend.stored is None:
            done = db.create(_new_issue(trend, now))
            made += done
        else:
            done = db.update(trend.id, _change(trend, now))
            changed += done
        if done:
            written.add(trend.id)
            joined += len(trend.added)
    # A folded Trend goes only when the one that took its Events is stored
    # with them: written now, or in no need of a write because it held them
    # all. One that was never stored is simply not made.
    failed = {trend.id for trend in trends} - written
    folded = sum(
        _remove_folded(trend, db)
        for trend in trends
        if trend.folded_into and trend.folded_into not in failed
    )
    return Outcome(made=made, changed=changed, joined=joined, folded=folded)


def _change(trend: _Trend, now: datetime) -> Change:
    """The write of a stored Trend, made against its latest version."""

    def change(latest: dict) -> Optional[dict]:
        if not is_trend_issue(latest):
            return None  # no longer a Trend of the linking
        members = _members(latest.get(MEMBERS), trend)
        updates: dict = {"trend": _data(trend)}
        if members != latest.get(MEMBERS):
            updates[MEMBERS] = members
        return recorded_change(latest, updates, now)

    return change


def _remove_folded(trend: _Trend, db: IssueDb) -> bool:
    """Delete a stored Trend that was folded into another; was it deleted?

    The delete names the version this run read, so it is refused when a
    person has changed the Trend meanwhile; it then stays as theirs.
    """
    if trend.stored is None or not db.delete(dict(trend.stored)):
        return False
    history.record_issue_deleted(trend.stored, "folded", BY, into=trend.folded_into)
    return True


def find_trends(since: datetime) -> list[dict]:
    """The Trends of the linking whose latest Event is no older than ``since``.

    Raises when the query fails or its answer is cut off: a Trend that was
    not read would be begun a second time.
    """
    found = query_couchdb(
        "issues",
        selector={
            "type": "issue",
            "origin": ORIGIN,
            "trend.last_published": {"$gte": _iso(since)},
        },
        limit=FIND_LIMIT,
        raise_on_error=True,
    )
    if len(found) >= FIND_LIMIT:
        raise RuntimeError(f"{len(found)} Trends in the window: more than can be read")
    return found


def due() -> bool:
    """Is it time for a run? At most one in ``RUN_INTERVAL``.

    Without Redis there is no run: the grouping that calls this needs Redis
    too.
    """
    client = get_redis_client()
    if client is None:
        return False
    try:
        return bool(
            client.set(RUN_KEY, "1", nx=True, ex=int(RUN_INTERVAL.total_seconds()))
        )
    except Exception as exc:
        logger.warning("Could not tell whether the trends are due: %s", exc)
        return False


def run(now: Optional[datetime] = None) -> Optional[Outcome]:
    """Link the Events of the window into Trends; None when it is not time.

    The caller holds the grouping lock, so no Event changes meanwhile.
    Raises when CouchDB fails.
    """
    if not trends_enabled() or not due():
        return None
    now = now or datetime.now(timezone.utc)
    since = now - LINK_WINDOW
    issues = event_issues.CouchIssues().find(since)
    trends = link(events_of(issues), find_trends(since), merges_of(issues), now)
    outcome = write(trends, event_issues.CouchIssues(BY), now)
    logger.info(
        "Linked the Events: %s Trend(s) made, %s changed, %s Event(s) joined, "
        "%s Trend(s) folded into another",
        outcome.made,
        outcome.changed,
        outcome.joined,
        outcome.folded,
    )
    return outcome
