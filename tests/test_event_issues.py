"""Unit tests for tasks/event_issues.py (#378): a group kept as an Issue."""

from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest

from tasks import event_issues
from tasks.event_groups import Article, EventGroups, normalise
from tasks.event_issues import (
    ORIGIN,
    Source,
    centroid,
    is_untouched,
    issue_id,
    load_groups,
    sync,
)
from tasks.event_store import unpack_embedding, EMBEDDING_DIMENSIONS

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)


def _embedding(*head: float) -> tuple[float, ...]:
    return normalise(list(head) + [0.0] * (EMBEDDING_DIMENSIONS - len(head)))


STORM = _embedding(1.0, 0.1)
VOTE = _embedding(0.0, 0.1, 1.0)


def _article(doc_id, source, hours_ago=1.0, embedding=STORM, language="") -> Article:
    return Article(
        id=doc_id,
        published=NOW - timedelta(hours=hours_ago),
        publisher=source,
        embedding=embedding,
        words={"storm": 1.0},
        language=language,
    )


class FakeDb:
    """Issues in a dict, with the three writes of IssueDb."""

    def __init__(self) -> None:
        self.docs: dict[str, dict] = {}
        self.fail: set[str] = set()

    def create(self, doc: dict) -> bool:
        if "create" in self.fail or doc["_id"] in self.docs:
            return False
        self.docs[doc["_id"]] = {**doc, "_rev": "1-a"}
        return True

    def update(self, issue_id: str, change) -> bool:
        if "update" in self.fail or issue_id not in self.docs:
            return False
        updates = change(dict(self.docs[issue_id]))
        if updates is None:
            return False
        self.docs[issue_id].update(updates)
        return True

    def delete(self, issue: dict) -> bool:
        if "delete" in self.fail:
            return False
        return self.docs.pop(issue["_id"], None) is not None

    def issues(self) -> list[dict]:
        return [dict(doc) for doc in self.docs.values()]


def _sources(asked: list | None = None):
    def lookup(ids: list[str]) -> dict[str, Source]:
        if asked is not None:
            asked.append(list(ids))
        return {i: Source(f"https://news.example/{i}", f"Title of {i}") for i in ids}

    return lookup


def _run(db: FakeDb, window: list[Article], new: list[Article], asked=None, again=()):
    """One run as the worker will make it: load, add, sync."""
    issues = db.issues()
    groups = load_groups(window, issues, again)
    groups.add(new + [a for a in window if a.id in again])
    return sync(groups, issues, _sources(asked), db, now=NOW)


def _merged(*args, **kwargs) -> list:
    return list(_run(*args, **kwargs).merged)


# --- making an Issue ----------------------------------------------------------


def test_a_group_of_two_publishers_becomes_an_issue() -> None:
    db = FakeDb()
    a, b = _article("a", "yle.fi", 3), _article("b", "bbc.co.uk", 1)

    assert _merged(db, [a], [b]) == []

    (issue,) = db.issues()
    assert issue["_id"] == issue_id("a")
    assert issue["type"] == "issue"
    assert "userspace" not in issue
    assert issue["origin"] == ORIGIN
    assert issue["kind"] == "event"
    assert issue["status"] == "active"
    assert issue["public"] is False
    assert issue["created_at"] == NOW.isoformat()
    assert issue["closed_at"] is None
    assert issue["title"] == "Title of a"  # the earliest article names it
    assert issue["members"] == [
        {"type": "article", "id": "https://news.example/a"},
        {"type": "article", "id": "https://news.example/b"},
    ]
    assert [m["id"] for m in issue["event"]["articles"]] == ["a", "b"]
    assert issue["event"]["articles"][1] == {
        "id": "b",
        "link": "https://news.example/b",
        "title": "Title of b",
        "published": (NOW - timedelta(hours=1)).isoformat(),
        "publisher": "bbc.co.uk",
    }
    assert issue["event"]["first_published"] == (NOW - timedelta(hours=3)).isoformat()
    assert issue["event"]["last_published"] == (NOW - timedelta(hours=1)).isoformat()


def test_a_single_article_gets_no_issue() -> None:
    db = FakeDb()

    _run(db, [], [_article("a", "yle.fi"), _article("x", "hs.fi", embedding=VOTE)])

    assert db.issues() == []


def test_the_centroid_is_the_unit_mean_of_the_members() -> None:
    db = FakeDb()
    a = _article("a", "yle.fi", 3, _embedding(1.0, 0.0))
    b = _article("b", "bbc.co.uk", 1, _embedding(0.9, 0.3))

    _run(db, [a], [b])

    stored = unpack_embedding(db.issues()[0]["event"]["centroid"])
    assert stored == pytest.approx(centroid([a, b]), abs=1e-6)
    assert sum(v * v for v in stored) == pytest.approx(1, abs=1e-5)
    assert stored[0] > stored[1] > 0


def test_markup_in_a_title_does_not_reach_the_issue() -> None:
    db = FakeDb()
    groups = EventGroups()
    groups.add([_article("a", "yle.fi", 3), _article("b", "bbc.co.uk", 1)])
    title = "<script>alert(1)</script>Storm <b>closes</b> port " + "x" * 300

    def sources(ids):
        return {i: Source(f"https://news.example/{i}", title) for i in ids}

    sync(groups, [], sources, db, now=NOW)

    title = db.issues()[0]["title"]
    assert "<" not in title
    assert title.startswith("alert(1)Storm closes port")
    assert len(title) == event_issues.TITLE_CHARS


def test_a_group_whose_article_has_no_link_waits() -> None:
    db = FakeDb()
    groups = EventGroups()
    groups.add([_article("a", "yle.fi", 3), _article("b", "bbc.co.uk", 1)])

    only_a = sync(
        groups, [], lambda ids: {"a": Source("https://x/a", "A")}, db, now=NOW
    )
    assert db.issues() == []
    assert only_a.waiting == {"a", "b"}

    sync(groups, [], _sources(), db, now=NOW)
    assert len(db.issues()) == 1


# --- the next runs ------------------------------------------------------------


def test_a_run_with_nothing_new_writes_nothing() -> None:
    db = FakeDb()
    a, b = _article("a", "yle.fi", 3), _article("b", "bbc.co.uk", 1)
    _run(db, [a], [b])
    before = db.issues()
    db.fail = {"create", "update", "delete"}  # any write would be refused
    asked: list = []

    assert _run(db, [a, b], [], asked) == event_issues.Outcome()

    assert db.issues() == before
    assert asked == []  # the Issue already names its articles


def test_a_new_article_joins_the_issue_of_its_group() -> None:
    db = FakeDb()
    a, b = _article("a", "yle.fi", 3), _article("b", "bbc.co.uk", 2)
    c = _article("c", "hs.fi", 1)
    _run(db, [a], [b])
    asked: list = []

    assert _merged(db, [a, b], [c], asked) == []

    (issue,) = db.issues()
    assert issue["_id"] == issue_id("a")
    assert [m["id"] for m in issue["event"]["articles"]] == ["a", "b", "c"]
    assert [p["id"] for p in issue["members"]][-1] == "https://news.example/c"
    assert asked == [["c"]]  # only the article that no Issue names yet


def test_an_earlier_article_does_not_change_the_issue_id() -> None:
    db = FakeDb()
    a, b = _article("a", "yle.fi", 3), _article("b", "bbc.co.uk", 2)
    _run(db, [a], [b])
    early = _article("early", "hs.fi", 5)

    _run(db, [a, b], [early])

    (issue,) = db.issues()
    assert issue["_id"] == issue_id("a")  # the group id moved, the Issue not
    assert [m["id"] for m in issue["event"]["articles"]] == ["early", "a", "b"]
    assert issue["event"]["first_published"] == (NOW - timedelta(hours=5)).isoformat()


def test_what_a_person_changed_is_kept_when_articles_are_added() -> None:
    db = FakeDb()
    a, b = _article("a", "yle.fi", 3), _article("b", "bbc.co.uk", 2)
    _run(db, [a], [b])
    doc = db.docs[issue_id("a")]
    doc.update(title="The storm", description="Mine", kind="trend")
    doc["members"].append({"type": "article", "id": "https://else.example/own"})

    _run(db, [a, b], [_article("c", "hs.fi", 1)])

    (issue,) = db.issues()
    assert issue["title"] == "The storm"
    assert issue["description"] == "Mine"
    assert issue["kind"] == "trend"
    assert [p["id"] for p in issue["members"]] == [
        "https://news.example/a",
        "https://news.example/b",
        "https://else.example/own",
        "https://news.example/c",
    ]


def test_a_failed_write_is_made_again_by_the_next_run() -> None:
    db = FakeDb()
    a, b = _article("a", "yle.fi", 3), _article("b", "bbc.co.uk", 1)
    db.fail = {"create"}
    first = _run(db, [a], [b])
    assert db.issues() == []
    assert first.waiting == {"a", "b"}

    # Without the waiting articles the group would be gone: nothing is new.
    db.fail = set()
    assert _run(db, [a, b], []).waiting == frozenset()
    assert db.issues() == []
    second = _run(db, [a, b], [], again=first.waiting)

    assert second.waiting == frozenset()

    assert [m["id"] for m in db.issues()[0]["event"]["articles"]] == ["a", "b"]


# --- loading the groups -------------------------------------------------------


def test_groups_are_loaded_as_the_issues_have_them() -> None:
    db = FakeDb()
    a, b = _article("a", "yle.fi", 3), _article("b", "bbc.co.uk", 1)
    x = _article("x", "hs.fi", 2, VOTE)
    _run(db, [a, x], [b])

    groups = load_groups([a, b, x], db.issues())

    assert groups.group_of("a") == groups.group_of("b") == "a"
    assert groups.group_of("x") == "x"
    assert groups.is_flagged("a")
    assert not groups.is_flagged("x")


def test_an_issue_that_lost_an_article_from_the_window_is_closed() -> None:
    db = FakeDb()
    a, b = _article("a", "yle.fi", 3), _article("b", "bbc.co.uk", 1)
    _run(db, [a], [b])
    before = db.issues()

    # "a" has left the window; "c" would have linked to "b".
    groups = load_groups([b], db.issues())
    assert groups.group_of("b") is None
    outcome = _run(db, [b], [_article("c", "hs.fi", 0.5)])

    assert outcome == event_issues.Outcome()
    assert db.issues() == before


@pytest.mark.parametrize(
    "issue",
    [
        {"_id": "i", "origin": ORIGIN},
        {"_id": "i", "origin": ORIGIN, "event": "storm"},
        {"_id": "i", "origin": ORIGIN, "event": {"articles": "a"}},
        {"_id": "i", "origin": ORIGIN, "event": {"articles": [None, {"id": 3}]}},
        {"_id": "i", "event": {"articles": [{"id": "a"}]}},  # made by a person
    ],
)
def test_an_issue_of_another_shape_is_not_a_group(issue) -> None:
    a = _article("a", "yle.fi")

    groups = load_groups([a], [issue])

    assert groups.groups() == {"a": [a]}
    assert sync(groups, [issue], _sources(), FakeDb(), now=NOW) == (
        event_issues.Outcome()
    )


# --- two Issues become one ----------------------------------------------------


def _two_issues(db: FakeDb) -> list[Article]:
    """Two events, an Issue each, that a later article will show to be one."""
    left, right = _embedding(1.0, 0.0), _embedding(0.55, 0.835)
    a, b = _article("a", "yle.fi", 9, left), _article("b", "bbc.co.uk", 8, left)
    c, d = _article("c", "hs.fi", 7, right), _article("d", "svt.se", 6, right)
    _run(db, [a], [b])
    _run(db, [a, b, c], [d])
    assert sorted(db.docs) == sorted([issue_id("a"), issue_id("c")])
    return [a, b, c, d]


BRIDGE = _embedding(0.88, 0.47)


def test_two_issues_whose_groups_merge_become_one() -> None:
    db = FakeDb()
    window = _two_issues(db)
    db.docs[issue_id("a")]["created_at"] = (NOW - timedelta(hours=2)).isoformat()

    merged = _merged(db, window, [_article("e", "dr.dk", 1, BRIDGE)])

    assert merged == [(issue_id("c"), issue_id("a"))]
    (issue,) = db.issues()
    assert issue["_id"] == issue_id("a")  # the one made first stays
    assert [m["id"] for m in issue["event"]["articles"]] == ["a", "b", "c", "d", "e"]
    assert len(issue["members"]) == 5


def test_an_issue_a_person_took_over_stays_when_groups_merge() -> None:
    db = FakeDb()
    window = _two_issues(db)
    db.docs[issue_id("a")]["created_at"] = (NOW - timedelta(hours=2)).isoformat()
    db.docs[issue_id("c")]["status"] = "closed"  # sealed by a person

    merged = _merged(db, window, [_article("e", "dr.dk", 1, BRIDGE)])

    assert merged == [(issue_id("a"), issue_id("c"))]
    (issue,) = db.issues()
    assert issue["_id"] == issue_id("c")
    assert issue["status"] == "closed"
    assert len(issue["event"]["articles"]) == 5


def test_two_issues_that_people_took_over_both_stay() -> None:
    db = FakeDb()
    window = _two_issues(db)
    db.docs[issue_id("a")]["created_at"] = (NOW - timedelta(hours=2)).isoformat()
    db.docs[issue_id("a")]["public"] = True
    db.docs[issue_id("c")]["kind"] = "trend"
    e = _article("e", "dr.dk", 1, BRIDGE)

    merged = _merged(db, window, [e])

    assert merged == [(issue_id("c"), issue_id("a"))]
    stays, gone = db.docs[issue_id("a")], db.docs[issue_id("c")]
    assert len(stays["event"]["articles"]) == 5
    assert gone["event"]["merged_into"] == issue_id("a")
    assert gone["kind"] == "trend"
    assert len(gone["members"]) == 2
    # The merged one is no longer a group, and the next run reports nothing.
    assert load_groups(window + [e], db.issues()).group_of("c") == "a"
    assert _run(db, window + [e], []) == event_issues.Outcome()


def test_nothing_is_retired_when_the_issue_that_stays_cannot_be_written() -> None:
    db = FakeDb()
    window = _two_issues(db)
    db.fail = {"update"}

    e = _article("e", "dr.dk", 1, BRIDGE)
    outcome = _run(db, window, [e])

    assert outcome.merged == ()
    assert outcome.waiting == {"a", "b", "c", "d", "e"}
    assert len(db.issues()) == 2

    db.fail = set()
    again = _run(db, window + [e], [], again=outcome.waiting)
    assert len(again.merged) == 1
    assert again.waiting == frozenset()
    assert len(db.issues()[0]["event"]["articles"]) == 5


def test_an_issue_that_could_not_be_retired_is_retired_by_the_next_run() -> None:
    db = FakeDb()
    window = _two_issues(db)
    db.docs[issue_id("a")]["created_at"] = (NOW - timedelta(hours=2)).isoformat()
    e = _article("e", "dr.dk", 1, BRIDGE)
    db.fail = {"delete"}
    assert _run(db, window, [e]).merged == ()
    assert len(db.issues()) == 2  # both name "c" and "d" now

    db.fail = set()
    groups = load_groups(window + [e], db.issues())
    assert len(groups.members(groups.group_of("c"))) == 5  # the larger is the group
    assert _merged(db, window + [e], []) == [(issue_id("c"), issue_id("a"))]
    assert len(db.issues()) == 1


def test_a_group_that_is_not_kept_as_an_issue_waits() -> None:
    db = FakeDb()
    a, b = _article("a", "yle.fi", 3), _article("b", "", 1)  # no publisher known

    outcome = _run(db, [a], [b])

    assert db.issues() == []
    assert outcome.waiting == {"a", "b"}


def test_an_untouched_issue_is_one_the_grouping_may_delete() -> None:
    db = FakeDb()
    _run(db, [_article("a", "yle.fi", 3)], [_article("b", "bbc.co.uk", 1)])
    (issue,) = db.issues()

    assert is_untouched(issue)
    for change in (
        {"kind": "trend"},
        {"status": "closed"},
        {"public": True},
        {"origin": None},
        {"title": "The storm"},
        {"description": "What happened at the port"},
        {"members": issue["members"] + [{"type": "article", "id": "https://own"}]},
        {"members": None},
        {"members": issue["members"][:1]},  # a person took one away
        {"members": issue["members"][:1] * 2},
        {"members": []},
        {"members": [{**p, "type": "link"} for p in issue["members"]]},
        {"members": [{**p, "note": "mine"} for p in issue["members"]]},
    ):
        assert not is_untouched({**issue, **change}), change


@pytest.mark.parametrize(
    "change", [{"title": "The storm"}, {"description": "Mine"}], ids=["name", "text"]
)
def test_an_issue_a_person_only_renamed_or_described_is_not_deleted(change) -> None:
    db = FakeDb()
    window = _two_issues(db)
    db.docs[issue_id("a")]["created_at"] = (NOW - timedelta(hours=2)).isoformat()
    db.docs[issue_id("c")].update(change)  # the one that would have gone

    merged = _merged(db, window, [_article("e", "dr.dk", 1, BRIDGE)])

    assert merged == [(issue_id("a"), issue_id("c"))]
    (issue,) = db.issues()
    assert issue["_id"] == issue_id("c")
    assert {**issue, **change} == issue
    assert len(issue["event"]["articles"]) == 5


# --- a write by someone else between the read and the write -------------------


def test_an_update_does_not_drop_what_another_worker_added() -> None:
    db = FakeDb()
    a, b = _article("a", "yle.fi", 3), _article("b", "bbc.co.uk", 2)
    c, other = _article("c", "hs.fi", 1), _article("other", "svt.se", 1.5)
    _run(db, [a], [b])
    issues = db.issues()  # this run reads the Issue here
    groups = load_groups([a, b], issues)
    groups.add([c])
    _run(db, [a, b], [other])  # another worker adds an article meanwhile

    outcome = sync(groups, issues, _sources(), db, now=NOW)

    assert outcome.waiting == {"a", "b", "c"}  # left alone, to be grouped again
    (issue,) = db.issues()
    assert [m["id"] for m in issue["event"]["articles"]] == ["a", "b", "other"]

    _run(db, [a, b, other, c], [], again=outcome.waiting)
    (issue,) = db.issues()
    assert [m["id"] for m in issue["event"]["articles"]] == ["a", "b", "other", "c"]
    assert len(issue["members"]) == 4


def test_a_mark_of_a_merge_made_meanwhile_is_not_replaced() -> None:
    db = FakeDb()
    window = _two_issues(db)
    db.docs[issue_id("a")]["created_at"] = (NOW - timedelta(hours=2)).isoformat()
    db.docs[issue_id("c")]["description"] = "Mine"  # taken over: is marked
    db.docs[issue_id("a")]["description"] = "Mine too"
    issues = db.issues()  # this run reads both Issues here
    e = _article("e", "dr.dk", 1, BRIDGE)
    groups = load_groups(window, issues)
    groups.add([e])
    # Another worker retires the same Issue into a different one meanwhile.
    db.docs[issue_id("c")]["event"]["merged_into"] = "event-elsewhere"

    outcome = sync(groups, issues, _sources(), db, now=NOW)

    assert outcome.merged == ()  # nothing new to follow
    assert db.docs[issue_id("c")]["event"]["merged_into"] == "event-elsewhere"


def test_an_issue_that_gained_an_article_meanwhile_is_not_marked_as_merged() -> None:
    db = FakeDb()
    window = _two_issues(db)
    db.docs[issue_id("a")]["created_at"] = (NOW - timedelta(hours=2)).isoformat()
    db.docs[issue_id("c")]["description"] = "Mine"  # taken over: is marked
    db.docs[issue_id("a")]["description"] = "Mine too"
    issues = db.issues()  # this run reads both Issues here
    e = _article("e", "dr.dk", 1, BRIDGE)
    groups = load_groups(window, issues)
    groups.add([e])
    late = {"id": "late", "link": "https://news.example/late"}
    db.docs[issue_id("c")]["event"]["articles"].append(late)

    outcome = sync(groups, issues, _sources(), db, now=NOW)

    assert outcome.merged == ()
    gone = db.docs[issue_id("c")]
    assert "merged_into" not in gone["event"]  # still live, with its article
    assert gone["event"]["articles"][-1] == late


def test_an_update_keeps_a_premise_a_person_added_meanwhile() -> None:
    db = FakeDb()
    a, b = _article("a", "yle.fi", 3), _article("b", "bbc.co.uk", 2)
    _run(db, [a], [b])
    issues = db.issues()
    groups = load_groups([a, b], issues)
    groups.add([_article("c", "hs.fi", 1)])
    doc = db.docs[issue_id("a")]
    doc["members"] = doc["members"] + [{"type": "article", "id": "https://own"}]
    doc["title"] = "The storm"

    sync(groups, issues, _sources(), db, now=NOW)

    (issue,) = db.issues()
    assert [p["id"] for p in issue["members"]] == [
        "https://news.example/a",
        "https://news.example/b",
        "https://own",
        "https://news.example/c",
    ]
    assert issue["title"] == "The storm"
    assert issue["event"]["title"] == "Title of a"  # the grouping's own name


# --- CouchDB ------------------------------------------------------------------


def test_the_issues_of_the_window_are_asked_of_couchdb() -> None:
    since = NOW - timedelta(days=6)

    with patch("tasks.event_issues.query_couchdb", return_value=[{"_id": "i"}]) as q:
        assert event_issues.CouchIssues().find(since) == [{"_id": "i"}]

    assert q.call_args.args == ("issues",)
    selector = q.call_args.kwargs["selector"]
    assert selector["origin"] == ORIGIN
    assert selector["type"] == "issue"
    assert "userspace" not in selector
    assert selector["event.last_published"] == {"$gte": since.isoformat()}
    assert q.call_args.kwargs["raise_on_error"] is True


def test_an_answer_cut_off_at_the_limit_is_refused() -> None:
    full = [{"_id": str(n)} for n in range(event_issues.FIND_LIMIT)]

    with patch("tasks.event_issues.query_couchdb", return_value=full):
        with pytest.raises(RuntimeError, match="more than can be read"):
            event_issues.CouchIssues().find(NOW)

    with patch("tasks.event_issues.query_couchdb", return_value=full[1:]):
        found = event_issues.CouchIssues().find(NOW)
    assert len(found) == event_issues.FIND_LIMIT - 1


def test_couchdb_writes_answer_false_when_they_fail() -> None:
    couch = event_issues.CouchIssues()
    doc = {"_id": "i", "_rev": "1-a"}

    with (
        patch("tasks.event_issues.store_to_couchdb", side_effect=RuntimeError("409")),
        patch("tasks.event_issues.fetch_from_couchdb", side_effect=OSError("away")),
        patch("tasks.event_issues.delete_from_couchdb", side_effect=OSError("away")),
    ):
        created = couch.create(doc)
        updated = couch.update("i", lambda latest: {"event": {}})
        deleted = couch.delete(doc)

    assert (created, updated, deleted) == (False, False, False)


def test_couchdb_writes_go_to_the_issues_database() -> None:
    couch = event_issues.CouchIssues()
    doc = {"_id": "i", "_rev": "1-a", "title": "Storm"}

    with (
        patch("tasks.event_issues.store_to_couchdb") as store,
        patch("tasks.event_issues.fetch_from_couchdb", return_value=dict(doc)),
        patch("tasks.event_issues.update_couchdb_doc", return_value=True) as put,
        patch("tasks.event_issues.delete_from_couchdb", return_value=True) as delete,
    ):
        created = couch.create(doc)
        updated = couch.update("i", lambda latest: {"event": {"n": 1}})
        deleted = couch.delete(doc)

    assert (created, updated, deleted) == (True, True, True)
    store.assert_called_once_with("issues", doc)
    put.assert_called_once_with("issues", "i", {**doc, "event": {"n": 1}})
    delete.assert_called_once_with("issues", "i", "1-a")


def test_a_refused_couchdb_update_is_made_again_on_the_latest_version() -> None:
    couch = event_issues.CouchIssues()
    versions = [
        {"_id": "i", "_rev": "1-a", "members": ["x"]},
        {"_id": "i", "_rev": "2-b", "members": ["x", "someone's"]},
    ]

    def add(latest: dict) -> dict:
        return {"members": latest["members"] + ["mine"]}

    with (
        patch("tasks.event_issues.fetch_from_couchdb", side_effect=versions),
        patch(
            "tasks.event_issues.update_couchdb_doc", side_effect=[False, True]
        ) as put,
    ):
        updated = couch.update("i", add)

    assert updated is True
    assert put.call_args_list[1].args[2] == {
        "_id": "i",
        "_rev": "2-b",
        "members": ["x", "someone's", "mine"],
    }


def test_a_couchdb_update_gives_up_after_a_few_refusals() -> None:
    couch = event_issues.CouchIssues()
    doc = {"_id": "i", "_rev": "1-a"}

    with (
        patch("tasks.event_issues.fetch_from_couchdb", return_value=doc) as fetch,
        patch("tasks.event_issues.update_couchdb_doc", return_value=False),
    ):
        updated = couch.update("i", lambda latest: {"event": {}})

    assert updated is False
    assert fetch.call_count == event_issues.UPDATE_ATTEMPTS


@pytest.mark.parametrize("latest", [None, [], {"_id": "i"}])
def test_a_couchdb_update_of_a_missing_issue_is_not_written(latest) -> None:
    with (
        patch("tasks.event_issues.fetch_from_couchdb", return_value=latest),
        patch("tasks.event_issues.update_couchdb_doc") as put,
    ):
        updated = event_issues.CouchIssues().update("i", lambda doc: {"event": {}})

    assert updated is False
    put.assert_not_called()


def test_a_couchdb_update_that_the_change_declines_is_not_written() -> None:
    doc = {"_id": "i", "_rev": "1-a"}

    with (
        patch("tasks.event_issues.fetch_from_couchdb", return_value=doc),
        patch("tasks.event_issues.update_couchdb_doc") as put,
    ):
        updated = event_issues.CouchIssues().update("i", lambda latest: None)

    assert updated is False
    put.assert_not_called()


# --- the languages of a group's articles (#469) -------------------------------


def test_an_issue_lists_the_languages_of_its_articles() -> None:
    db = FakeDb()
    a = _article("a", "yle.fi", 3, language="fi")
    b = _article("b", "bbc.co.uk", 2, language="en")
    c = _article("c", "hs.fi", 1, language="fi")

    _run(db, [a], [b, c])

    (issue,) = db.issues()
    assert issue["event"]["languages"] == ["en", "fi"]
    # Nothing but the list: an article's entry is as it was.
    assert "language" not in issue["event"]["articles"][0]


def test_an_article_whose_language_is_not_known_adds_none() -> None:
    db = FakeDb()
    a, b = _article("a", "yle.fi", 3, language="fi"), _article("b", "bbc.co.uk", 2)

    _run(db, [a], [b])

    (issue,) = db.issues()
    assert issue["event"]["languages"] == ["fi"]


def test_a_new_article_adds_its_language_to_the_issue() -> None:
    db = FakeDb()
    a = _article("a", "yle.fi", 3, language="fi")
    b = _article("b", "hs.fi", 2, language="fi")
    _run(db, [a], [b])
    assert db.issues()[0]["event"]["languages"] == ["fi"]

    _run(db, [a, b], [_article("c", "svt.se", 1, language="sv")])

    (issue,) = db.issues()
    assert issue["event"]["languages"] == ["fi", "sv"]


def test_languages_listed_before_are_kept_when_the_window_no_longer_knows_them() -> (
    None
):
    """Articles stored before the grouping carried a language come back with
    none; what the Issue listed of them still holds."""
    db = FakeDb()
    a = _article("a", "yle.fi", 3, language="fi")
    b = _article("b", "bbc.co.uk", 2, language="en")
    _run(db, [a], [b])
    forgotten = [_article("a", "yle.fi", 3), _article("b", "bbc.co.uk", 2)]

    _run(db, forgotten, [_article("c", "svt.se", 1, language="sv")])

    (issue,) = db.issues()
    assert issue["event"]["languages"] == ["en", "fi", "sv"]


def test_an_issue_stored_before_the_list_gets_one_with_its_next_article() -> None:
    db = FakeDb()
    a, b = _article("a", "yle.fi", 3), _article("b", "bbc.co.uk", 2)
    _run(db, [a], [b])
    del db.docs[issue_id("a")]["event"]["languages"]

    _run(db, [a, b], [_article("c", "svt.se", 1, language="sv")])

    (issue,) = db.issues()
    assert issue["event"]["languages"] == ["sv"]


def test_an_issue_that_gains_no_article_is_not_written_for_its_languages() -> None:
    """Events stored before the list are not filled (#469, decision 2)."""
    db = FakeDb()
    a, b = _article("a", "yle.fi", 3), _article("b", "bbc.co.uk", 2)
    _run(db, [a], [b])
    del db.docs[issue_id("a")]["event"]["languages"]
    known = [
        _article("a", "yle.fi", 3, language="fi"),
        _article("b", "bbc.co.uk", 2, language="en"),
    ]

    outcome = _run(db, known, [])

    assert outcome.written == 0
    assert "languages" not in db.docs[issue_id("a")]["event"]


def test_issues_that_merge_bring_their_languages_along() -> None:
    db = FakeDb()
    window = _two_issues(db)
    db.docs[issue_id("a")]["created_at"] = (NOW - timedelta(hours=2)).isoformat()
    db.docs[issue_id("a")]["event"]["languages"] = ["fi"]
    db.docs[issue_id("c")]["event"]["languages"] = ["sv"]

    _run(db, window, [_article("e", "dr.dk", 1, BRIDGE, language="da")])

    (issue,) = db.issues()
    assert issue["_id"] == issue_id("a")
    assert issue["event"]["languages"] == ["da", "fi", "sv"]


def test_a_list_does_not_make_an_issue_somebody_s_own() -> None:
    """The cleanup may still delete an Event that only the grouping wrote."""
    db = FakeDb()
    a = _article("a", "yle.fi", 3, language="fi")
    _run(db, [a], [_article("b", "bbc.co.uk", 2, language="en")])

    (issue,) = db.issues()
    assert is_untouched(issue)


def test_an_issue_left_from_a_merge_gives_its_languages_before_it_goes() -> None:
    """A run moved the articles but could not retire the other Issue; the
    next run has no article to add, and still takes the languages over."""
    db = FakeDb()
    window = _two_issues(db)
    db.docs[issue_id("a")]["created_at"] = (NOW - timedelta(hours=2)).isoformat()
    bridge = _article("e", "dr.dk", 1, BRIDGE)
    db.fail.add("delete")
    _run(db, window, [bridge])
    assert sorted(db.docs) == sorted([issue_id("a"), issue_id("c")])
    db.docs[issue_id("a")]["event"]["languages"] = ["fi"]
    db.docs[issue_id("c")]["event"]["languages"] = ["fi", "sv"]
    db.fail.clear()

    merged = _merged(db, window + [bridge], [])

    assert merged == [(issue_id("c"), issue_id("a"))]
    (issue,) = db.issues()
    assert issue["_id"] == issue_id("a")
    assert issue["event"]["languages"] == ["fi", "sv"]


# --- what outlives the articles (#532) -----------------------------------------


def test_an_issue_names_its_articles_by_title() -> None:
    db = FakeDb()
    a, b = _article("a", "yle.fi", 3), _article("b", "bbc.co.uk", 2)
    _run(db, [a], [b])
    # An article that an Issue holds keeps the title stored there: only the
    # new article is looked up.
    asked: list = []
    _run(db, [a, b], [_article("c", "hs.fi", 1)], asked)

    (issue,) = db.issues()
    assert asked == [["c"]]
    assert [m.get("title") for m in issue["event"]["articles"]] == [
        "Title of a",
        "Title of b",
        "Title of c",
    ]


def test_an_article_without_a_title_is_stored_without_one() -> None:
    db = FakeDb()
    a, b = _article("a", "yle.fi", 3), _article("b", "bbc.co.uk", 2)
    issues = db.issues()
    groups = load_groups([a], issues, ())
    groups.add([b])

    def untitled(ids: list[str]) -> dict[str, Source]:
        return {i: Source(f"https://news.example/{i}") for i in ids}

    sync(groups, issues, untitled, db, now=NOW)

    (issue,) = db.issues()
    assert all("title" not in m for m in issue["event"]["articles"])


def test_a_new_issue_records_when_it_was_made() -> None:
    db = FakeDb()
    _run(db, [_article("a", "yle.fi", 3)], [_article("b", "bbc.co.uk", 2)])

    (issue,) = db.issues()
    assert issue["history"] == [{"at": NOW.isoformat(), "what": "created"}]
    assert is_untouched(issue)  # a history does not make it somebody's own


def test_a_merge_is_recorded_on_the_issue_that_stays() -> None:
    db = FakeDb()
    window = _two_issues(db)
    db.docs[issue_id("a")]["created_at"] = (NOW - timedelta(hours=2)).isoformat()

    _merged(db, window, [_article("e", "dr.dk", 1, BRIDGE)])

    (issue,) = db.issues()
    assert issue["history"][-1] == {
        "at": NOW.isoformat(),
        "what": "merged",
        "from": issue_id("c"),
    }
    assert is_untouched(issue)


def test_a_merge_is_recorded_once_when_the_other_issue_goes_a_run_later() -> None:
    db = FakeDb()
    window = _two_issues(db)
    db.docs[issue_id("a")]["created_at"] = (NOW - timedelta(hours=2)).isoformat()
    bridge = _article("e", "dr.dk", 1, BRIDGE)
    db.fail.add("delete")
    _merged(db, window, [bridge])
    assert len(db.docs) == 2  # the other could not be removed

    db.fail.clear()
    _run(db, window + [bridge], [])

    (issue,) = db.issues()
    merges = [entry for entry in issue["history"] if entry["what"] == "merged"]
    assert [entry["from"] for entry in merges] == [issue_id("c")]


def test_an_issue_a_person_took_over_records_where_it_went() -> None:
    db = FakeDb()
    window = _two_issues(db)
    db.docs[issue_id("a")]["created_at"] = (NOW - timedelta(hours=2)).isoformat()
    db.docs[issue_id("a")]["description"] = "Mine"
    db.docs[issue_id("c")]["description"] = "Mine too"

    _merged(db, window, [_article("e", "dr.dk", 1, BRIDGE)])

    gone = db.docs[issue_id("c")]
    assert gone["event"]["merged_into"] == issue_id("a")
    assert gone["history"][-1] == {
        "at": NOW.isoformat(),
        "what": "merged_into",
        "into": issue_id("a"),
    }
    assert db.docs[issue_id("a")]["history"][-1]["from"] == issue_id("c")


def test_the_issue_that_goes_in_a_merge_is_told_under_its_own_id(
    history_entries,
) -> None:
    db = FakeDb()
    window = _two_issues(db)
    db.docs[issue_id("a")]["created_at"] = (NOW - timedelta(hours=2)).isoformat()
    # Reported in two languages, so it is part of the History.
    db.docs[issue_id("c")]["event"]["languages"] = ["da", "fi"]

    _merged(db, window, [_article("e", "dr.dk", 1, BRIDGE)])

    (gone,) = [e for e in history_entries if e["what"] == "deleted"]
    assert gone["subject"]["id"] == issue_id("c")
    assert gone["reason"] == "merged"
    assert gone["into"] == issue_id("a")
    assert gone["by"] == {"source": "event_grouping"}


# --- one text on several sites ------------------------------------------------


def test_a_copy_is_marked_in_the_issue_and_one_text_alone_makes_none() -> None:
    from dataclasses import replace

    text = {f"word{i}": 1 / 3 for i in range(9)}
    a = replace(_article("a", "hs.fi", 3), words=text)
    b = replace(_article("b", "aamulehti.fi", 2), words=text)
    c = _article("c", "yle.fi", 1)

    db = FakeDb()
    _merged(db, [a], [b])
    assert db.issues() == []  # one text on two sites is one source

    _merged(db, [a, b], [c])
    (issue,) = db.issues()
    by_id = {m["id"]: m for m in issue["event"]["articles"]}
    assert by_id["b"]["copy_of"] == "a"
    assert "copy_of" not in by_id["a"] and "copy_of" not in by_id["c"]
