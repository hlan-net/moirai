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

SPACE = "11111111-1111-4111-8111-111111111111"
NOW = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)


def _embedding(*head: float) -> tuple[float, ...]:
    return normalise(list(head) + [0.0] * (EMBEDDING_DIMENSIONS - len(head)))


STORM = _embedding(1.0, 0.1)
VOTE = _embedding(0.0, 0.1, 1.0)


def _article(doc_id, source, hours_ago=1.0, embedding=STORM) -> Article:
    return Article(
        id=doc_id,
        published=NOW - timedelta(hours=hours_ago),
        publisher=source,
        embedding=embedding,
        words={"storm": 1.0},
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

    def update(self, issue_id: str, updates: dict) -> bool:
        if "update" in self.fail or issue_id not in self.docs:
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
    return sync(SPACE, groups, issues, _sources(asked), db, now=NOW)


def _merged(*args, **kwargs) -> list:
    return list(_run(*args, **kwargs).merged)


# --- making an Issue ----------------------------------------------------------


def test_a_group_of_two_publishers_becomes_an_issue() -> None:
    db = FakeDb()
    a, b = _article("a", "yle.fi", 3), _article("b", "bbc.co.uk", 1)

    assert _merged(db, [a], [b]) == []

    (issue,) = db.issues()
    assert issue["_id"] == issue_id(SPACE, "a")
    assert issue["type"] == "issue" and issue["userspace"] == SPACE
    assert issue["origin"] == ORIGIN
    assert issue["longevity"] == "transient" and issue["status"] == "active"
    assert issue["public"] is False
    assert issue["born_at"] == NOW.isoformat() and issue["passed_at"] is None
    assert issue["logos"] == "Title of a"  # the earliest article names it
    assert issue["premises"] == [
        {"type": "article", "id": "https://news.example/a"},
        {"type": "article", "id": "https://news.example/b"},
    ]
    assert [m["id"] for m in issue["event"]["articles"]] == ["a", "b"]
    assert issue["event"]["articles"][1] == {
        "id": "b",
        "link": "https://news.example/b",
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

    sync(SPACE, groups, [], sources, db, now=NOW)

    logos = db.issues()[0]["logos"]
    assert "<" not in logos and logos.startswith("alert(1)Storm closes port")
    assert len(logos) == event_issues.LOGOS_CHARS


def test_the_issue_id_is_fixed_by_userspace_and_first_article() -> None:
    assert issue_id(SPACE, "a") == issue_id(SPACE, "a")
    assert issue_id(SPACE, "a") != issue_id(SPACE, "b")
    assert issue_id(SPACE, "a") != issue_id("other", "a")
    assert issue_id(SPACE, "a/b c").replace("-", "").isalnum()


def test_a_group_whose_article_has_no_link_waits() -> None:
    db = FakeDb()
    groups = EventGroups()
    groups.add([_article("a", "yle.fi", 3), _article("b", "bbc.co.uk", 1)])

    only_a = sync(
        SPACE, groups, [], lambda ids: {"a": Source("https://x/a", "A")}, db, now=NOW
    )
    assert db.issues() == [] and only_a.waiting == {"a", "b"}

    sync(SPACE, groups, [], _sources(), db, now=NOW)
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
    assert issue["_id"] == issue_id(SPACE, "a")
    assert [m["id"] for m in issue["event"]["articles"]] == ["a", "b", "c"]
    assert [p["id"] for p in issue["premises"]][-1] == "https://news.example/c"
    assert asked == [["c"]]  # only the article that no Issue names yet


def test_an_earlier_article_does_not_change_the_issue_id() -> None:
    db = FakeDb()
    a, b = _article("a", "yle.fi", 3), _article("b", "bbc.co.uk", 2)
    _run(db, [a], [b])
    early = _article("early", "hs.fi", 5)

    _run(db, [a, b], [early])

    (issue,) = db.issues()
    assert issue["_id"] == issue_id(SPACE, "a")  # the group id moved, the Issue not
    assert [m["id"] for m in issue["event"]["articles"]] == ["early", "a", "b"]
    assert issue["event"]["first_published"] == (NOW - timedelta(hours=5)).isoformat()


def test_what_a_person_changed_is_kept_when_articles_are_added() -> None:
    db = FakeDb()
    a, b = _article("a", "yle.fi", 3), _article("b", "bbc.co.uk", 2)
    _run(db, [a], [b])
    doc = db.docs[issue_id(SPACE, "a")]
    doc.update(logos="The storm", description="Mine", longevity="temporal")
    doc["premises"].append({"type": "message", "id": "https://else.example/own"})

    _run(db, [a, b], [_article("c", "hs.fi", 1)])

    (issue,) = db.issues()
    assert issue["logos"] == "The storm" and issue["description"] == "Mine"
    assert issue["longevity"] == "temporal"
    assert [p["id"] for p in issue["premises"]] == [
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
    assert db.issues() == [] and first.waiting == {"a", "b"}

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
    assert groups.is_flagged("a") and not groups.is_flagged("x")


def test_an_issue_that_lost_an_article_from_the_window_is_closed() -> None:
    db = FakeDb()
    a, b = _article("a", "yle.fi", 3), _article("b", "bbc.co.uk", 1)
    _run(db, [a], [b])
    before = db.issues()

    # "a" has left the window; "c" would have linked to "b".
    groups = load_groups([b], db.issues())
    assert groups.group_of("b") is None
    outcome = _run(db, [b], [_article("c", "hs.fi", 0.5)])

    assert outcome == event_issues.Outcome() and db.issues() == before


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
    assert sync(SPACE, groups, [issue], _sources(), FakeDb(), now=NOW) == (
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
    assert sorted(db.docs) == sorted([issue_id(SPACE, "a"), issue_id(SPACE, "c")])
    return [a, b, c, d]


BRIDGE = _embedding(0.88, 0.47)


def test_two_issues_whose_groups_merge_become_one() -> None:
    db = FakeDb()
    window = _two_issues(db)
    db.docs[issue_id(SPACE, "a")]["born_at"] = (NOW - timedelta(hours=2)).isoformat()

    merged = _merged(db, window, [_article("e", "dr.dk", 1, BRIDGE)])

    assert merged == [(issue_id(SPACE, "c"), issue_id(SPACE, "a"))]
    (issue,) = db.issues()
    assert issue["_id"] == issue_id(SPACE, "a")  # the one made first stays
    assert [m["id"] for m in issue["event"]["articles"]] == ["a", "b", "c", "d", "e"]
    assert len(issue["premises"]) == 5


def test_an_issue_a_person_took_over_stays_when_groups_merge() -> None:
    db = FakeDb()
    window = _two_issues(db)
    db.docs[issue_id(SPACE, "a")]["born_at"] = (NOW - timedelta(hours=2)).isoformat()
    db.docs[issue_id(SPACE, "c")]["status"] = "eternal"  # sealed by a person

    merged = _merged(db, window, [_article("e", "dr.dk", 1, BRIDGE)])

    assert merged == [(issue_id(SPACE, "a"), issue_id(SPACE, "c"))]
    (issue,) = db.issues()
    assert issue["_id"] == issue_id(SPACE, "c") and issue["status"] == "eternal"
    assert len(issue["event"]["articles"]) == 5


def test_two_issues_that_people_took_over_both_stay() -> None:
    db = FakeDb()
    window = _two_issues(db)
    db.docs[issue_id(SPACE, "a")]["born_at"] = (NOW - timedelta(hours=2)).isoformat()
    db.docs[issue_id(SPACE, "a")]["public"] = True
    db.docs[issue_id(SPACE, "c")]["longevity"] = "temporal"
    e = _article("e", "dr.dk", 1, BRIDGE)

    merged = _merged(db, window, [e])

    assert merged == [(issue_id(SPACE, "c"), issue_id(SPACE, "a"))]
    stays, gone = db.docs[issue_id(SPACE, "a")], db.docs[issue_id(SPACE, "c")]
    assert len(stays["event"]["articles"]) == 5
    assert gone["event"]["merged_into"] == issue_id(SPACE, "a")
    assert gone["longevity"] == "temporal" and len(gone["premises"]) == 2
    # The merged one is no longer a group, and the next run reports nothing.
    assert load_groups(window + [e], db.issues()).group_of("c") == "a"
    assert _run(db, window + [e], []) == event_issues.Outcome()


def test_nothing_is_retired_when_the_issue_that_stays_cannot_be_written() -> None:
    db = FakeDb()
    window = _two_issues(db)
    db.fail = {"update"}

    e = _article("e", "dr.dk", 1, BRIDGE)
    outcome = _run(db, window, [e])

    assert outcome.merged == () and outcome.waiting == {"a", "b", "c", "d", "e"}
    assert len(db.issues()) == 2

    db.fail = set()
    again = _run(db, window + [e], [], again=outcome.waiting)
    assert len(again.merged) == 1 and again.waiting == frozenset()
    assert len(db.issues()[0]["event"]["articles"]) == 5


def test_an_issue_that_could_not_be_retired_is_retired_by_the_next_run() -> None:
    db = FakeDb()
    window = _two_issues(db)
    db.docs[issue_id(SPACE, "a")]["born_at"] = (NOW - timedelta(hours=2)).isoformat()
    e = _article("e", "dr.dk", 1, BRIDGE)
    db.fail = {"delete"}
    assert _run(db, window, [e]).merged == ()
    assert len(db.issues()) == 2  # both name "c" and "d" now

    db.fail = set()
    groups = load_groups(window + [e], db.issues())
    assert len(groups.members(groups.group_of("c"))) == 5  # the larger is the group
    assert _merged(db, window + [e], []) == [
        (issue_id(SPACE, "c"), issue_id(SPACE, "a"))
    ]
    assert len(db.issues()) == 1


def test_a_group_that_is_not_kept_as_an_issue_waits() -> None:
    db = FakeDb()
    a, b = _article("a", "yle.fi", 3), _article("b", "", 1)  # no publisher known

    outcome = _run(db, [a], [b])

    assert db.issues() == [] and outcome.waiting == {"a", "b"}


def test_an_untouched_issue_is_one_the_grouping_may_delete() -> None:
    issue = {
        "origin": ORIGIN,
        "event": {},
        "longevity": "transient",
        "status": "active",
        "public": False,
    }

    assert is_untouched(issue)
    for change in (
        {"longevity": "temporal"},
        {"status": "eternal"},
        {"public": True},
        {"origin": None},
    ):
        assert not is_untouched({**issue, **change})


# --- CouchDB ------------------------------------------------------------------


def test_the_issues_of_the_window_are_asked_of_couchdb() -> None:
    since = NOW - timedelta(days=6)

    with patch("tasks.event_issues.query_couchdb", return_value=[{"_id": "i"}]) as q:
        assert event_issues.CouchIssues().find(SPACE, since) == [{"_id": "i"}]

    assert q.call_args.args == ("issues",)
    selector = q.call_args.kwargs["selector"]
    assert selector["origin"] == ORIGIN and selector["type"] == "issue"
    assert {"userspace": SPACE} in selector["$or"]
    assert selector["event.last_published"] == {"$gte": since.isoformat()}
    assert q.call_args.kwargs["raise_on_error"] is True


def test_couchdb_writes_answer_false_when_they_fail() -> None:
    couch = event_issues.CouchIssues()
    doc = {"_id": "i", "_rev": "1-a"}

    with (
        patch("tasks.event_issues.store_to_couchdb", side_effect=RuntimeError("409")),
        patch("tasks.event_issues.update_couchdb_doc_safe", return_value=False),
        patch("tasks.event_issues.delete_from_couchdb", side_effect=OSError("away")),
    ):
        assert couch.create(doc) is False
        assert couch.update("i", {"event": {}}) is False
        assert couch.delete(doc) is False


def test_couchdb_writes_go_to_the_issues_database() -> None:
    couch = event_issues.CouchIssues()
    doc = {"_id": "i", "_rev": "1-a"}

    with (
        patch("tasks.event_issues.store_to_couchdb") as store,
        patch("tasks.event_issues.update_couchdb_doc_safe", return_value=True) as upd,
        patch("tasks.event_issues.delete_from_couchdb", return_value=True) as delete,
    ):
        assert couch.create(doc) and couch.update("i", {"event": {}})
        assert couch.delete(doc)

    store.assert_called_once_with("issues", doc)
    upd.assert_called_once_with("issues", "i", {"event": {}})
    delete.assert_called_once_with("issues", "i", "1-a")
