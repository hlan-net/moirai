"""The members view of the Issues against a real CouchDB (#378).

The unit tests hand the stream ready-made rows. These run the view itself,
which is JavaScript that only CouchDB executes: what it emits for an Issue,
and that the stream gets the same answer from it as from reading the Issues.

Needs a throwaway CouchDB, named by ``EVENT_ISSUES_TEST_COUCHDB_URI`` (see
``test_event_issues_integration.py``). The tests write Issues with ids of
their own and delete them afterwards. Without the variable they are
skipped; CI sets it for the CouchDB service of the ``test`` job.
"""

import os
import uuid
from unittest.mock import patch

import pytest
import requests

from api import enrichment
from api.db import query_view_keys
from api.db_constants import (
    ISSUE_MEMBERS_DESIGN_DOC,
    ISSUE_MEMBERS_VIEW,
    ISSUE_MEMBERS_VIEWS,
)
from tasks import init

COUCHDB = os.environ.get("EVENT_ISSUES_TEST_COUCHDB_URI", "")

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not COUCHDB, reason="EVENT_ISSUES_TEST_COUCHDB_URI is not set"),
]


@pytest.fixture
def issues():
    """Writes Issues with ids of this test's own; yields the writer and a tag."""
    requests.get(f"{COUCHDB}_up", timeout=3).raise_for_status()
    requests.put(f"{COUCHDB}issues", timeout=10)
    tag = uuid.uuid4().hex[:12]
    written = []

    def write(name: str, **fields) -> str:
        doc_id = f"{tag}-{name}"
        requests.put(
            f"{COUCHDB}issues/{doc_id}", json=fields, timeout=10
        ).raise_for_status()
        written.append(doc_id)
        return doc_id

    with (
        patch("api.db.get_couchdb_uri", return_value=COUCHDB),
        patch("tasks.init.get_couchdb_uri", return_value=COUCHDB),
    ):
        init.ensure_design_doc("issues", ISSUE_MEMBERS_DESIGN_DOC, ISSUE_MEMBERS_VIEWS)
        yield write, tag
    for doc_id in written:
        doc = requests.get(f"{COUCHDB}issues/{doc_id}", timeout=10).json()
        requests.delete(
            f"{COUCHDB}issues/{doc_id}", params={"rev": doc["_rev"]}, timeout=10
        )


def _message(link: str) -> dict:
    return {"type": "article", "id": link}


def test_the_view_emits_each_member_of_an_issue_once(issues) -> None:
    write, tag = issues
    a, b = f"https://example.com/{tag}/a", f"https://example.com/{tag}/b"
    event = write(
        "event",
        type="issue",
        title="Storm",
        kind="event",
        status="active",
        members=[
            _message(a),
            _message(a),  # named twice
            _message(b),
            {"type": "issue", "id": f"{tag}-child"},
            {"type": "link", "id": f"https://example.com/{tag}/other-type"},
            {"type": "article"},  # no id
            {"type": "article", "id": 7},
            None,
            "text",
        ],
    )
    write("no-members", title="Empty")
    write("odd-members", title="Odd", members="none")

    rows = query_view_keys(
        "issues",
        ISSUE_MEMBERS_DESIGN_DOC,
        ISSUE_MEMBERS_VIEW,
        [
            ["article", a],
            ["article", b],
            ["issue", f"{tag}-child"],
            ["link", f"https://example.com/{tag}/other-type"],
            ["article", f"https://example.com/{tag}/nobody"],
        ],
    )

    assert [(row["id"], row["key"]) for row in rows] == [
        (event, ["article", a]),
        (event, ["article", b]),
        (event, ["issue", f"{tag}-child"]),
    ]
    assert rows[0]["value"] == {
        "title": "Storm",
        "kind": "event",
        "status": "active",
        "origin": None,
        "sources": None,
        "languages": None,
    }


def test_the_stream_gets_the_same_answer_from_the_view_as_from_the_issues(
    issues,
) -> None:
    write, tag = issues
    a, b, c, d = (f"https://example.com/{tag}/{name}" for name in "abcd")
    event = write(
        "event",
        title="Storm",
        kind="event",
        status="active",
        members=[_message(a), _message(b)],
    )
    write(
        "other",
        title="Vote",
        kind="event",
        origin="event_group",
        members=[_message(c)],
        event={"articles": [{"id": "1", "publisher": "x.example"}]},
    )
    write("unnamed", title="", kind="event", members=[_message(b)])
    write(
        "trend",
        title="Weather",
        kind="trend",
        status="active",
        members=[{"type": "issue", "id": event}, _message(a)],
    )
    links = [a, b, c, d]

    from_view = enrichment._article_issue_map_from_index(links)
    found = enrichment._fetch_issues_of(links)
    from_issues = enrichment._build_article_issue_map(
        found, enrichment._fetch_parent_issues(found)
    )

    def ids(mapping: dict) -> dict:
        return {link: sorted(i["id"] for i in mapping.get(link, [])) for link in links}

    assert ids(from_view) == ids(from_issues)
    assert ids(from_view) == {
        a: [f"{tag}-event", f"{tag}-trend"],
        b: [f"{tag}-event", f"{tag}-trend"],
        c: [f"{tag}-other"],
        d: [],
    }
    (shown,) = [i for i in from_view[c]]
    assert shown == {
        "id": f"{tag}-other",
        "title": "Vote",
        "kind": "event",
        "status": None,
        "origin": "event_group",
        "sources": 1,
        "languages": None,
    }
    # The fallback shows the same of every Issue as the view does.
    assert {
        link: sorted(i.items() for i in from_view.get(link, [])) for link in links
    } == {link: sorted(i.items() for i in from_issues.get(link, [])) for link in links}


def test_an_issue_written_after_the_view_was_built_is_found(issues) -> None:
    write, tag = issues
    a = f"https://example.com/{tag}/late"
    assert enrichment._article_issue_map_from_index([a]) == {}

    write("late", title="Late", kind="event", members=[_message(a)])

    assert [i["id"] for i in enrichment._article_issue_map_from_index([a])[a]] == [
        f"{tag}-late"
    ]


def test_the_view_counts_the_publishers_of_an_automatic_event(issues) -> None:
    """The count the flag shows, made by the view's JavaScript (#378)."""
    write, tag = issues
    a, b = f"https://example.com/{tag}/a", f"https://news.example/{tag}/b"
    automatic = write(
        "automatic",
        type="issue",
        title="Storm",
        kind="event",
        status="active",
        origin="event_group",
        members=[_message(a), _message(b)],
        event={
            "articles": [
                {"id": "1", "publisher": "example.com"},
                {"id": "2", "publisher": "news.example"},
                {"id": "3", "publisher": "news.example"},
                # Another publisher's text again is not a source (copy_of).
                {"id": "6", "publisher": "copy.example", "copy_of": "1"},
                {"id": "4"},
                {"id": "5", "publisher": ""},
                None,
            ]
        },
    )
    # Somebody's Issue with an `event` field of its own gets no count.
    made = write(
        "made",
        type="issue",
        title="Storm",
        kind="event",
        members=[_message(a)],
        event={"articles": [{"id": "1", "publisher": "example.com"}]},
    )

    rows = query_view_keys(
        "issues", ISSUE_MEMBERS_DESIGN_DOC, ISSUE_MEMBERS_VIEW, [["article", a]]
    )

    values = {row["id"]: row["value"] for row in rows}
    assert values[automatic]["origin"] == "event_group"
    assert values[automatic]["sources"] == 2
    assert values[made]["origin"] is None
    assert values[made]["sources"] is None


def test_the_view_counts_the_languages_of_an_automatic_event(issues) -> None:
    """The count behind the flag's ring, made by the view's JavaScript (#469),
    and the same from the Issue documents."""
    write, tag = issues
    a, b, c = (f"https://example.com/{tag}/lang-{name}" for name in "abc")
    listed = write(
        "listed",
        type="issue",
        title="Storm",
        kind="event",
        status="active",
        origin="event_group",
        members=[_message(a)],
        event={"articles": [], "languages": ["en", "fi", "fi", "", None, 7]},
    )
    before = write(
        "before",
        type="issue",
        title="Vote",
        kind="event",
        status="active",
        origin="event_group",
        members=[_message(b)],
        event={"articles": []},
    )
    made = write(
        "made",
        type="issue",
        title="Derby",
        kind="event",
        status="active",
        members=[_message(c)],
        event={"languages": ["en", "fi"]},
    )
    links = [a, b, c]

    from_view = enrichment._article_issue_map_from_index(links)
    from_issues = enrichment._build_article_issue_map(
        enrichment._fetch_issues_of(links)
    )

    for mapping in (from_view, from_issues):
        values = {i["id"]: i["languages"] for link in links for i in mapping[link]}
        assert values == {listed: 2, before: None, made: None}
