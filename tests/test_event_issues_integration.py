"""Event Issues against a real CouchDB (#378).

The unit tests hand the rules a stand-in database. These run ``CouchIssues``
itself: that an Issue id is taken only once, that a write refused for its
revision is made again on the latest version, that a delete names the
version that was read, and that the query finds the event Issues of the window.

Needs a throwaway CouchDB, named by ``EVENT_ISSUES_TEST_COUCHDB_URI`` (with
credentials, ending in ``/``)::

    docker run -d --rm -p 127.0.0.1:15984:5984 \\
        -e COUCHDB_USER=admin -e COUCHDB_PASSWORD=test couchdb:3.5.3
    EVENT_ISSUES_TEST_COUCHDB_URI=http://admin:test@127.0.0.1:15984/ \\
        pytest -m integration tests/test_event_issues_integration.py

The Issues have no userspace to keep tests apart (#438): each test deletes
every event Issue (an id starting ``event-``) before and after, so the
CouchDB must be one of its own. Without the variable they are skipped; CI
sets it for the CouchDB service of the ``test`` job.
"""

import os
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest
import requests

from tasks.event_groups import Article, normalise
from tasks.event_issues import (
    ORIGIN,
    CouchIssues,
    Source,
    issue_id,
    load_groups,
    sync,
)
from tasks.event_store import EMBEDDING_DIMENSIONS

COUCHDB = os.environ.get("EVENT_ISSUES_TEST_COUCHDB_URI", "")

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not COUCHDB, reason="EVENT_ISSUES_TEST_COUCHDB_URI is not set"),
]

NOW = datetime.now(timezone.utc)
SINCE = NOW - timedelta(days=6)


def _embedding(*head: float) -> tuple[float, ...]:
    return normalise(list(head) + [0.0] * (EMBEDDING_DIMENSIONS - len(head)))


def _article(doc_id: str, source: str, hours_ago: float, embedding=None) -> Article:
    return Article(
        id=doc_id,
        published=NOW - timedelta(hours=hours_ago),
        publisher=source,
        embedding=embedding or _embedding(1.0, 0.1),
        words={"storm": 1.0},
    )


def _sources(ids: list[str]) -> dict[str, Source]:
    return {i: Source(f"https://news.example/{i}", f"Title of {i}") for i in ids}


def _clear() -> None:
    found = requests.post(
        f"{COUCHDB}issues/_find",
        json={
            "selector": {"_id": {"$gt": "event-", "$lt": "event-\ufff0"}},
            "limit": 200,
        },
        timeout=10,
    ).json()["docs"]
    for doc in found:
        requests.delete(
            f"{COUCHDB}issues/{doc['_id']}", params={"rev": doc["_rev"]}, timeout=10
        )


@pytest.fixture
def couchdb():
    """No event Issues, in a CouchDB the helpers are pointed at."""
    requests.get(f"{COUCHDB}_up", timeout=3).raise_for_status()
    requests.put(f"{COUCHDB}issues", timeout=10)
    _clear()
    with patch("api.db.get_couchdb_uri", return_value=COUCHDB):
        yield
    _clear()


def _stored(doc_id: str) -> dict:
    return requests.get(f"{COUCHDB}issues/{doc_id}", timeout=10).json()


def _run(window: list[Article], new: list[Article], again=()):
    couch = CouchIssues()
    issues = couch.find(SINCE)
    groups = load_groups(window, issues, again)
    groups.add(new + [a for a in window if a.id in again])
    return sync(groups, issues, _sources, couch, now=NOW)


def test_a_group_is_stored_found_and_grown(couchdb) -> None:
    a, b, c = (
        _article("a", "yle.fi", 3),
        _article("b", "bbc.co.uk", 2),
        _article("c", "hs.fi", 1),
    )

    first = _run([a], [b])
    second = _run([a, b], [c])
    third = _run([a, b, c], [])

    assert first.waiting == second.waiting == third.waiting == frozenset()
    (issue,) = CouchIssues().find(SINCE)
    assert issue["_id"] == issue_id("a")
    assert issue["origin"] == ORIGIN
    assert issue["title"] == "Title of a"
    assert [m["id"] for m in issue["event"]["articles"]] == ["a", "b", "c"]
    assert issue["members"] == [
        {"type": "article", "id": f"https://news.example/{i}"} for i in "abc"
    ]
    assert issue["_rev"].startswith("2-")  # the run with nothing new wrote nothing


def test_an_issue_id_is_taken_only_once(couchdb) -> None:
    couch = CouchIssues()
    doc = {"_id": issue_id("a"), "title": "first"}

    first = couch.create(dict(doc))
    second = couch.create({**doc, "title": "second"})

    assert (first, second) == (True, False)
    assert _stored(doc["_id"])["title"] == "first"


def test_a_write_refused_for_its_revision_is_made_on_the_latest_version(
    couchdb,
) -> None:
    couch = CouchIssues()
    doc_id = issue_id("a")
    couch.create({"_id": doc_id, "members": ["x"]})
    seen = []

    def add(latest: dict) -> dict:
        seen.append(latest["_rev"])
        if len(seen) == 1:
            # Someone else writes between this read and this write.
            other = {**latest, "members": latest["members"] + ["someone's"]}
            requests.put(
                f"{COUCHDB}issues/{doc_id}", json=other, timeout=10
            ).raise_for_status()
        return {"members": latest["members"] + ["mine"]}

    updated = couch.update(doc_id, add)

    assert updated is True
    assert len(seen) == 2
    assert _stored(doc_id)["members"] == ["x", "someone's", "mine"]


def test_a_delete_names_the_version_that_was_read(couchdb) -> None:
    couch = CouchIssues()
    doc_id = issue_id("a")
    couch.create({"_id": doc_id, "title": "made"})
    read = _stored(doc_id)
    couch.update(doc_id, lambda latest: {"title": "renamed by a person"})

    stale = couch.delete(read)
    still_there = _stored(doc_id).get("title")
    current = couch.delete(_stored(doc_id))

    assert (stale, still_there, current) == (False, "renamed by a person", True)
    assert requests.get(f"{COUCHDB}issues/{doc_id}", timeout=10).status_code == 404


def test_only_the_event_issues_of_the_window_are_found(couchdb) -> None:
    def issue(name: str, **fields) -> dict:
        return {
            "_id": issue_id(name),
            "type": "issue",
            "origin": ORIGIN,
            "event": {"last_published": NOW.isoformat()},
            **fields,
        }

    old = (SINCE - timedelta(hours=1)).isoformat()
    docs = [
        issue("found"),
        issue("too-old", event={"last_published": old}),
        issue("by-a-person", origin=None),
        # Stored with a userspace by a release before #438: found the same.
        issue("of-a-userspace", userspace="33333333-3333-4333-8333-333333333333"),
    ]
    couch = CouchIssues()
    for doc in docs:
        couch.create(doc)

    found = couch.find(SINCE)

    assert sorted(d["_id"] for d in found) == sorted(
        [issue_id("found"), issue_id("of-a-userspace")]
    )


def test_two_issues_whose_groups_merge_become_one_in_couchdb(couchdb) -> None:
    left, right = _embedding(1.0, 0.0), _embedding(0.55, 0.835)
    a, b = _article("a", "yle.fi", 9, left), _article("b", "bbc.co.uk", 8, left)
    c, d = _article("c", "hs.fi", 7, right), _article("d", "svt.se", 6, right)
    e = _article("e", "dr.dk", 1, _embedding(0.88, 0.47))
    _run([a], [b])
    _run([a, b, c], [d])
    CouchIssues().update(
        issue_id("a"),
        lambda latest: {"created_at": (NOW - timedelta(hours=2)).isoformat()},
    )

    outcome = _run([a, b, c, d], [e])

    assert outcome.merged == ((issue_id("c"), issue_id("a")),)
    (issue,) = CouchIssues().find(SINCE)
    assert issue["_id"] == issue_id("a")
    assert [m["id"] for m in issue["event"]["articles"]] == ["a", "b", "c", "d", "e"]
