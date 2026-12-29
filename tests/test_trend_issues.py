"""Events linked into Trends that may overlap (#393)."""

import math
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest

from api.db_constants import TREND_LINK_ORIGIN
from tasks import trend_issues
from tasks.event_embedding import EMBEDDING_MODEL
from tasks.event_groups import embedding_similarity
from tasks.event_store import EMBEDDING_DIMENSIONS, pack_embedding, unpack_embedding
from tasks.trend_issues import (
    Outcome,
    events_of,
    link,
    merges_of,
    trend_id,
    write,
)

NOW = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)


def _at(degrees: float) -> tuple[float, ...]:
    """A centroid in one plane: two of them are as similar as cos(angle between)."""
    angle = math.radians(degrees)
    return (math.cos(angle), math.sin(angle)) + (0.0,) * (EMBEDDING_DIMENSIONS - 2)


def _event(event_id: str, degrees: float, days_ago: float = 0.5, **event) -> dict:
    """An Event of the grouping, as stored."""
    published = (NOW - timedelta(days=days_ago)).isoformat()
    return {
        "_id": event_id,
        "_rev": "1-a",
        "type": "issue",
        "origin": "event_group",
        "kind": "event",
        "title": f"Title of {event_id}",
        "members": [],
        "history": [{"at": published, "what": "created"}],
        "event": {
            "title": f"Title of {event_id}",
            "articles": [],
            "centroid": pack_embedding(_at(degrees)),
            "embedding_model": EMBEDDING_MODEL,
            "first_published": published,
            "last_published": published,
            "languages": ["en"],
            **event,
        },
    }


class FakeDb:
    """Issues in a dict, with the writes of IssueDb."""

    def __init__(self, *docs: dict) -> None:
        self.docs = {doc["_id"]: dict(doc) for doc in docs}

    def create(self, doc: dict) -> bool:
        if doc["_id"] in self.docs:
            return False
        self.docs[doc["_id"]] = {**doc, "_rev": "1-a"}
        return True

    def update(self, issue_id: str, change) -> bool:
        if issue_id not in self.docs:
            return False
        updates = change(dict(self.docs[issue_id]))
        if updates is None:
            return False
        self.docs[issue_id].update(updates)
        return True

    def delete(self, issue: dict) -> bool:
        return self.docs.pop(issue["_id"], None) is not None

    def trends(self) -> list[dict]:
        return [dict(d) for d in self.docs.values() if d.get("kind") == "trend"]


def _run(db: FakeDb, issues: list[dict], now: datetime = NOW) -> Outcome:
    """One run: link the Events with the stored Trends and write the result."""
    changed = link(events_of(issues), db.trends(), merges_of(issues), now)
    return write(changed, db, now)


def _ids(trend: dict) -> list[str]:
    return [member["id"] for member in trend["members"]]


# --- a Trend begins ---------------------------------------------------------------


def test_two_linked_events_begin_a_trend() -> None:
    db = FakeDb()
    early, late = _event("e1", 0, days_ago=2), _event("e2", 20, languages=["fi"])

    outcome = _run(db, [late, early])

    (trend,) = db.trends()
    assert outcome == Outcome(made=1, changed=0, joined=2)
    assert trend["_id"] == trend_id("e1", "e2")
    assert trend["origin"] == TREND_LINK_ORIGIN
    assert trend["kind"] == "trend"
    assert trend["status"] == "active"
    assert trend["members"] == [
        {"type": "issue", "id": "e1"},
        {"type": "issue", "id": "e2"},
    ]
    assert trend["title"] == "Title of e1"  # the earliest Event names it
    assert trend["history"] == [{"at": NOW.isoformat(), "what": "created"}]
    data = trend["trend"]
    assert [e["id"] for e in data["events"]] == ["e1", "e2"]
    assert data["events"][0]["title"] == "Title of e1"
    assert data["first_published"] == early["event"]["first_published"]
    assert data["last_published"] == late["event"]["last_published"]
    assert data["languages"] == ["en", "fi"]
    assert data["embedding_model"] == EMBEDDING_MODEL
    # The centroid lies between the two.
    centroid = unpack_embedding(data["centroid"])
    assert embedding_similarity(centroid, _at(10)) == pytest.approx(1.0)


def test_events_that_are_not_close_begin_nothing() -> None:
    db = FakeDb()

    # cos 45° is 0.71, under the link of 0.75.
    assert _run(db, [_event("e1", 0), _event("e2", 45)]) == Outcome()
    assert db.trends() == []


def test_an_event_that_can_no_longer_change_is_not_looked_at_again() -> None:
    db = FakeDb()

    _run(db, [_event("e1", 0, days_ago=10), _event("e2", 10, days_ago=9)])

    assert db.trends() == []


def test_a_new_event_reaches_back_to_an_old_one() -> None:
    db = FakeDb()

    _run(db, [_event("e1", 0, days_ago=25), _event("e2", 10)])

    assert _ids(db.trends()[0]) == ["e1", "e2"]


def test_a_second_run_changes_nothing() -> None:
    db = FakeDb()
    issues = [_event("e1", 0), _event("e2", 10), _event("e3", 20)]
    _run(db, issues)
    before = db.trends()

    assert _run(db, issues) == Outcome()
    assert db.trends() == before


# --- an Event joins ---------------------------------------------------------------


def test_an_event_joins_the_trend_it_is_close_to() -> None:
    db = FakeDb()
    issues = [_event("e1", 0, days_ago=8), _event("e2", 10, days_ago=6)]
    _run(db, issues, NOW - timedelta(days=6))

    outcome = _run(db, issues + [_event("e3", 20)])

    (trend,) = db.trends()
    assert outcome == Outcome(made=0, changed=1, joined=1)
    assert _ids(trend) == ["e1", "e2", "e3"]
    assert [e["id"] for e in trend["trend"]["events"]] == ["e1", "e2", "e3"]
    assert trend["history"][-1] == {
        "at": NOW.isoformat(),
        "what": "issue_added",
        "issue": "e3",
    }


def test_a_single_link_does_not_draw_an_event_into_a_large_trend() -> None:
    """The ice hockey boycott of #393: linked to one Event of the war, no more."""
    db = FakeDb()
    war = [_event(f"war{n}", 0, days_ago=6) for n in range(4)]
    edge = _event("edge", 35, days_ago=6)
    _run(db, war + [edge], NOW - timedelta(days=5))
    (large,) = db.trends()
    assert len(_ids(large)) == 5

    # Linked to the Event at the edge (cos 35° = 0.82), far from the whole.
    _run(db, war + [edge, _event("hockey", 70)])

    trends = {t["_id"]: _ids(t) for t in db.trends()}
    assert "hockey" not in trends[large["_id"]]
    # The link itself is kept, as a Trend of the two: Trends overlap.
    assert trends[trend_id("edge", "hockey")] == ["edge", "hockey"]
    assert sum("edge" in ids for ids in trends.values()) == 2


def test_an_event_joins_every_trend_it_is_close_to() -> None:
    db = FakeDb()
    old = [
        _event("a1", 0, days_ago=8),
        _event("a2", 10, days_ago=8),
        _event("b1", 60, days_ago=8),
        _event("b2", 70, days_ago=8),
    ]
    _run(db, old, NOW - timedelta(days=7))
    assert len(db.trends()) == 2

    _run(db, old + [_event("between", 35)])

    assert all("between" in _ids(trend) for trend in db.trends())
    assert len(db.trends()) == 2  # the Trends are not joined by it


def test_a_trend_whose_latest_event_is_old_takes_no_more() -> None:
    db = FakeDb()
    old = [_event("e1", 0, days_ago=40), _event("e2", 10, days_ago=39)]
    _run(db, old, NOW - timedelta(days=39))

    # The old Events are out of the window; only their Trend could be met.
    _run(db, [_event("e3", 5)])

    assert _ids(db.docs[trend_id("e1", "e2")]) == ["e1", "e2"]


# --- a Trend that is another Trend again --------------------------------------------


def _stored_trend(
    name: str, *events: dict, title: str | None = None, degrees: float = 5
) -> dict:
    """A Trend as the linking stored it, of these Events."""
    listed = [
        {
            "id": e["_id"],
            "title": e["title"],
            "first_published": e["event"]["first_published"],
            "last_published": e["event"]["last_published"],
        }
        for e in events
    ]
    return {
        "_id": f"trend-{name}",
        "_rev": "1-a",
        "type": "issue",
        "origin": TREND_LINK_ORIGIN,
        "kind": "trend",
        "status": "active",
        "public": False,
        "description": "",
        "title": title or listed[0]["title"],
        "members": [{"type": "issue", "id": e["_id"]} for e in events],
        "history": [],
        "trend": {
            "title": listed[0]["title"],
            "events": listed,
            "centroid": pack_embedding(_at(degrees)),
            "embedding_model": EMBEDDING_MODEL,
            "first_published": listed[0]["first_published"],
            "last_published": listed[-1]["last_published"],
            "languages": ["en"],
        },
    }


def test_two_stored_trends_of_the_same_events_become_one(history_entries) -> None:
    """Production, 1.0.1: one subject stored twice, with the same Events."""
    events = [_event(f"e{n}", n) for n in range(1, 6)]
    one = _stored_trend("one", *events)
    two = _stored_trend("two", *events[1:], events[0])
    db = FakeDb(one, two)

    outcome = _run(db, events)

    (left,) = db.trends()
    assert outcome.folded == 1
    assert sorted(_ids(left)) == ["e1", "e2", "e3", "e4", "e5"]
    (gone,) = [e for e in history_entries if e["what"] == "deleted"]
    assert gone["reason"] == "folded"
    assert gone["into"] == left["_id"]
    assert gone["by"] == {"source": "trend_linking"}


def test_a_trend_mostly_inside_a_larger_one_is_folded_and_nothing_is_lost() -> None:
    events = [_event(f"e{n}", n) for n in range(1, 8)]
    own = _event("own", 9)
    large = _stored_trend("large", *events[:6])
    # Four of its five are in the large one.
    small = _stored_trend("small", *events[:4], own)
    db = FakeDb(large, small)

    _run(db, events + [own])

    (left,) = db.trends()
    assert sorted(_ids(left)) == sorted([e["_id"] for e in events] + ["own"])


def test_a_small_trend_inside_a_large_one_stays() -> None:
    """The missile that reached Finland, inside what Russia does to Europe."""
    events = [_event(f"e{n}", n, days_ago=9) for n in range(1, 11)]
    large = _stored_trend("large", *events)
    part = _stored_trend("part", *events[:4])
    db = FakeDb(large, part)

    assert _run(db, events).folded == 0
    assert len(db.trends()) == 2


def test_trends_that_share_less_stay_apart() -> None:
    """The missile in Finland and Russia against Europe: two viewpoints."""
    events = [_event(f"e{n}", n) for n in range(1, 9)]
    large = _stored_trend("large", *events)
    apart = [_event("x1", 60, days_ago=9), _event("x2", 62, days_ago=9)]
    other = _stored_trend("other", *events[:3], *apart, degrees=50)
    db = FakeDb(large, other)

    assert _run(db, events + apart).folded == 0
    assert len(db.trends()) == 2


def test_a_trend_a_person_changed_is_not_folded() -> None:
    # Old Events: none of them joins anything in this run.
    events = [_event(f"e{n}", n, days_ago=9) for n in range(1, 8)]
    large = _stored_trend("large", *events)
    mine = _stored_trend("mine", *events[:5], title="As I see it")
    db = FakeDb(large, mine)

    assert _run(db, events).folded == 0
    assert len(db.trends()) == 2


@pytest.mark.parametrize("copy_id, my_id", [("copy", "mine"), ("zzz", "aaa")])
def test_the_linkings_own_copy_of_a_persons_trend_goes(copy_id, my_id) -> None:
    """Whichever of the two ids comes first."""
    events = [_event(f"e{n}", n) for n in range(1, 6)]
    copy = _stored_trend(copy_id, *events)
    mine = _stored_trend(my_id, *events[1:], events[0], title="As I see it")
    db = FakeDb(copy, mine)

    assert _run(db, events).folded == 1
    (left,) = db.trends()
    assert left["title"] == "As I see it"


def test_a_chain_of_folds_ends_in_the_last_trend(history_entries) -> None:
    # Old Events: none of them joins anything in this run.
    events = [_event(f"e{n}", n, days_ago=9) for n in range(1, 8)]
    first = _stored_trend("a", *events[:5])
    second = _stored_trend("b", *events[:6])
    third = _stored_trend("c", *events)
    db = FakeDb(first, second, third)

    assert _run(db, events).folded == 2
    (left,) = db.trends()
    assert left["_id"] == "trend-c"
    gone = {e["subject"]["id"]: e["into"] for e in history_entries}
    assert gone == {"trend-a": "trend-c", "trend-b": "trend-c"}


def test_a_folded_trend_stays_when_the_other_could_not_be_written() -> None:
    events = [_event(f"e{n}", n) for n in range(1, 6)]
    own = _event("own", 7)
    large = _stored_trend("large", *events, _event("e9", 3))
    small = _stored_trend("small", *events[:4], own)
    db = FakeDb(large, small)
    update = db.update
    db.update = lambda issue_id, change: False

    outcome = _run(db, events + [own])
    db.update = update

    assert outcome.folded == 0
    assert len(db.trends()) == 2


def test_trends_that_begin_alike_in_one_run_are_stored_once() -> None:
    db = FakeDb()
    issues = [_event(f"e{n}", n * 2) for n in range(8)]

    _run(db, issues)

    assert len(db.trends()) == 1
    assert len(_ids(db.trends()[0])) == 8
    assert _run(db, issues) == Outcome()


# --- what a person changed ----------------------------------------------------------


def test_what_a_person_wrote_on_a_trend_is_kept() -> None:
    db = FakeDb()
    issues = [_event("e1", 0, days_ago=8), _event("e2", 10, days_ago=6)]
    _run(db, issues, NOW - timedelta(days=6))
    mine = db.docs[trend_id("e1", "e2")]
    mine.update(title="The war", description="As I see it", public=True)

    _run(db, issues + [_event("e3", 20)])

    assert mine["title"] == "The war"
    assert mine["description"] == "As I see it"
    assert mine["public"] is True
    assert _ids(mine) == ["e1", "e2", "e3"]


def test_a_member_a_person_took_away_is_not_put_back() -> None:
    db = FakeDb()
    issues = [_event("e1", 0, days_ago=8), _event("e2", 10, days_ago=6)]
    _run(db, issues, NOW - timedelta(days=6))
    mine = db.docs[trend_id("e1", "e2")]
    mine["members"] = [{"type": "issue", "id": "e1"}]

    _run(db, issues + [_event("e3", 20)])

    assert _ids(mine) == ["e1", "e3"]
    assert len(db.trends()) == 1  # and the pair does not begin a second Trend


def test_a_trend_a_person_closed_takes_no_more_events() -> None:
    db = FakeDb()
    issues = [_event("e1", 0, days_ago=8), _event("e2", 10, days_ago=6)]
    _run(db, issues, NOW - timedelta(days=6))
    mine = db.docs[trend_id("e1", "e2")]
    mine["status"] = "closed"

    _run(db, issues + [_event("e3", 5)])

    assert _ids(mine) == ["e1", "e2"]
    assert mine["status"] == "closed"
    assert [e["id"] for e in mine["trend"]["events"]] == ["e1", "e2"]


def test_the_pair_of_a_closed_trend_does_not_begin_it_again() -> None:
    db = FakeDb()
    issues = [_event("e1", 0), _event("e2", 10)]
    _run(db, issues)
    db.docs[trend_id("e1", "e2")]["status"] = "closed"

    assert _run(db, issues) == Outcome()
    assert len(db.trends()) == 1


# --- Events that merge --------------------------------------------------------------


def test_a_trend_follows_an_event_that_merged_into_another() -> None:
    db = FakeDb()
    issues = [_event("e1", 0, days_ago=2), _event("gone", 10, days_ago=2)]
    _run(db, issues, NOW - timedelta(days=1))
    stays = _event("stays", 12)
    stays["history"].append({"at": NOW.isoformat(), "what": "merged", "from": "gone"})

    _run(db, [issues[0], stays])

    trend = db.docs[trend_id("e1", "gone")]
    assert _ids(trend) == ["e1", "stays"]
    assert [e["id"] for e in trend["trend"]["events"]] == ["e1", "stays"]
    whats = [(h["what"], h.get("issue")) for h in trend["history"][1:]]
    assert sorted(whats) == [("issue_added", "stays"), ("issue_removed", "gone")]
    assert all("gone" not in _ids(t) for t in db.trends())


def test_a_trend_that_held_both_merged_events_holds_one() -> None:
    db = FakeDb()
    issues = [_event("e1", 0, days_ago=2), _event("e2", 5, days_ago=2)]
    issues.append(_event("e3", 10, days_ago=2))
    _run(db, issues, NOW - timedelta(days=1))
    (trend,) = db.trends()
    assert _ids(trend) == ["e1", "e2", "e3"]
    # e3 went into e2; a person had taken e3 over, so it stays, marked.
    issues[2]["event"]["merged_into"] = "e2"

    _run(db, issues)

    assert _ids(db.docs[trend["_id"]]) == ["e1", "e2"]


def test_merges_are_followed_to_the_last_issue() -> None:
    first = _event("b", 0)
    first["history"].append({"at": "x", "what": "merged", "from": "a"})
    last = _event("c", 0)
    last["history"].append({"at": "x", "what": "merged", "from": "b"})

    assert merges_of([first, last]) == {"a": "c", "b": "c"}


# --- what can be linked -------------------------------------------------------------


def test_only_live_events_of_this_model_are_linked() -> None:
    other_model = _event("m", 0, embedding_model="another")
    merged = _event("g", 0, merged_into="e1")
    damaged = _event("d", 0, centroid="not base64!")
    by_hand = {"_id": "h", "type": "issue", "kind": "event", "title": "Mine"}

    found = events_of([other_model, merged, damaged, by_hand, _event("e1", 0)])

    assert [event.id for event in found] == ["e1"]


def test_an_event_written_before_the_model_was_named_is_linked() -> None:
    """The Events of a deployment that grouped before #532 name no model."""
    db = FakeDb()
    old, new = _event("e1", 0, days_ago=5), _event("e2", 10)
    del old["event"]["embedding_model"]
    del new["event"]["embedding_model"]

    _run(db, [old, new])

    assert _ids(db.trends()[0]) == ["e1", "e2"]


def test_a_person_s_title_of_an_event_is_the_one_the_trend_lists() -> None:
    renamed = _event("e1", 0)
    renamed["title"] = "What I call it"

    assert events_of([renamed])[0].title == "What I call it"


# --- a run ---------------------------------------------------------------------------


def test_nothing_runs_unless_switched_on(monkeypatch) -> None:
    monkeypatch.delenv("EVENT_TRENDS_ENABLED", raising=False)

    with patch.object(trend_issues, "due") as due:
        assert trend_issues.run(NOW) is None

    due.assert_not_called()


def test_a_run_waits_for_its_turn(monkeypatch) -> None:
    monkeypatch.setenv("EVENT_TRENDS_ENABLED", "true")

    with (
        patch.object(trend_issues, "due", return_value=False),
        patch.object(trend_issues.event_issues, "CouchIssues") as couch,
    ):
        assert trend_issues.run(NOW) is None

    couch.assert_not_called()


def test_a_run_reads_the_window_and_writes_the_trends(monkeypatch) -> None:
    monkeypatch.setenv("EVENT_TRENDS_ENABLED", "true")
    db = FakeDb()
    db.find = lambda since: [_event("e1", 0), _event("e2", 10)]

    with (
        patch.object(trend_issues, "due", return_value=True),
        patch.object(trend_issues, "find_trends", return_value=[]) as find_trends,
        patch.object(trend_issues.event_issues, "CouchIssues", return_value=db),
    ):
        outcome = trend_issues.run(NOW)

    assert outcome == Outcome(made=1, changed=0, joined=2)
    assert find_trends.call_args.args == (NOW - trend_issues.LINK_WINDOW,)
    assert _ids(db.trends()[0]) == ["e1", "e2"]


def test_the_trends_of_a_window_are_asked_for_by_their_mark() -> None:
    with patch.object(trend_issues, "query_couchdb", return_value=[]) as query:
        trend_issues.find_trends(NOW)

    assert query.call_args.kwargs["selector"] == {
        "type": "issue",
        "origin": "trend_link",
        "trend.last_published": {"$gte": NOW.isoformat()},
    }
    assert query.call_args.kwargs["raise_on_error"] is True


def test_due_is_once_in_the_interval() -> None:
    class Redis:
        def __init__(self) -> None:
            self.calls = []

        def set(self, key, value, nx, ex):
            self.calls.append((key, nx, ex))
            return len(self.calls) == 1

    redis = Redis()
    with patch.object(trend_issues, "get_redis_client", return_value=redis):
        assert trend_issues.due() is True
        assert trend_issues.due() is False

    assert redis.calls[0] == ("events:trends:ran", True, 1800)


def test_without_redis_nothing_is_due() -> None:
    with patch.object(trend_issues, "get_redis_client", return_value=None):
        assert trend_issues.due() is False
