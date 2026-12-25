"""The History against a real CouchDB (#532).

The unit tests keep the entries in a list. These write them: that an entry
is stored under an id that sorts by time, that a read by time answers in
order and within its span, and that an event Issue the grouping stores
leaves an entry.

Needs the throwaway CouchDB of ``tests/test_event_issues_integration.py``
(``EVENT_ISSUES_TEST_COUCHDB_URI``). Each test empties the ``history``
database of that CouchDB before and after.
"""

import os
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest
import requests

from api import history
from tasks.event_issues import CouchIssues

COUCHDB = os.environ.get("EVENT_ISSUES_TEST_COUCHDB_URI", "")

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not COUCHDB, reason="EVENT_ISSUES_TEST_COUCHDB_URI is not set"),
]

NOW = datetime(2026, 12, 25, 8, 0, tzinfo=timezone.utc)
EVENT_ID = "event-history-integration"


def _clear() -> None:
    rows = requests.get(f"{COUCHDB}history/_all_docs", timeout=10).json()["rows"]
    for row in rows:
        requests.delete(
            f"{COUCHDB}history/{row['id']}",
            params={"rev": row["value"]["rev"]},
            timeout=10,
        )
    doc = requests.get(f"{COUCHDB}issues/{EVENT_ID}", timeout=10)
    if doc.status_code == 200:
        requests.delete(
            f"{COUCHDB}issues/{EVENT_ID}",
            params={"rev": doc.json()["_rev"]},
            timeout=10,
        )


@pytest.fixture
def couchdb():
    requests.get(f"{COUCHDB}_up", timeout=3).raise_for_status()
    requests.put(f"{COUCHDB}history", timeout=10)
    requests.put(f"{COUCHDB}issues", timeout=10)
    _clear()
    with patch("api.db.get_couchdb_uri", return_value=COUCHDB):
        yield
    _clear()


def _subject(n: int) -> dict:
    return {"type": "issue", "id": f"i{n}", "kind": "event", "title": f"Event {n}"}


def test_entries_are_read_back_in_the_order_of_time(couchdb) -> None:
    # Written out of order: the order is that of their times, not of arrival.
    for hours in (2, 0, 1):
        assert history.record("created", _subject(hours), NOW + timedelta(hours=hours))

    newest_first = history.read()
    oldest_first = history.read(newest_first=False)

    assert [e["subject"]["id"] for e in newest_first] == ["i2", "i1", "i0"]
    assert [e["subject"]["id"] for e in oldest_first] == ["i0", "i1", "i2"]


def test_a_read_keeps_to_its_span_and_its_limit(couchdb) -> None:
    for hours in range(4):
        history.record("created", _subject(hours), NOW + timedelta(hours=hours))

    span = history.read(NOW + timedelta(hours=1), NOW + timedelta(hours=2))
    one = history.read(limit=1)

    # Both ends are part of the span.
    assert [e["subject"]["id"] for e in span] == ["i2", "i1"]
    assert [e["subject"]["id"] for e in one] == ["i3"]


def test_a_read_leaves_the_feasts_out_unless_asked(couchdb) -> None:
    history.record("created", _subject(0), NOW)
    history.record("created", _subject(1), NOW + timedelta(hours=1), recurring=["jul"])

    assert [e["subject"]["id"] for e in history.read()] == ["i0"]
    assert [e["subject"]["id"] for e in history.read(include_recurring=True)] == [
        "i1",
        "i0",
    ]


def test_an_event_the_grouping_stores_leaves_an_entry(couchdb) -> None:
    issue = {
        "_id": EVENT_ID,
        "type": "issue",
        "origin": "event_group",
        "title": "Storm",
        "kind": "event",
        "status": "active",
        "members": [{"type": "article", "id": "https://news.example/a"}],
        "history": [{"at": NOW.isoformat(), "what": "created"}],
        "event": {
            "title": "Storm",
            "languages": ["en", "fi"],
            "articles": [
                {"id": "a", "link": "https://news.example/a", "title": "Title of a"}
            ],
        },
    }

    assert CouchIssues().create(issue)

    (entry,) = history.read()
    assert entry["what"] == "created"
    assert entry["subject"]["id"] == EVENT_ID
    assert entry["refs"] == [
        {"type": "article", "id": "https://news.example/a", "title": "Title of a"}
    ]
