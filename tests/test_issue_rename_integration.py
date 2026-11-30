"""The rename of the Issue fields against a real CouchDB (#408).

The unit tests mock the database. These show what only CouchDB can: that
the partial index lists exactly the Issues with an old name, so the run at
every start reads nothing once they are renamed, and that the stream and
the members view find a renamed Issue as before.

Needs a throwaway CouchDB, named by ``EVENT_ISSUES_TEST_COUCHDB_URI`` (see
``test_event_issues_integration.py``). The tests use an ``issues`` database
of their own, made and dropped by each test, since the rename reads every
Issue. Without the variable they are skipped; CI sets it for the CouchDB
service of the ``test`` job.
"""

import os
import uuid
from unittest.mock import patch

import pytest
import requests

from api import enrichment
from api.db_constants import ISSUE_MEMBERS_DESIGN_DOC, ISSUE_MEMBERS_VIEWS
from tasks import init

COUCHDB = os.environ.get("EVENT_ISSUES_TEST_COUCHDB_URI", "")

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not COUCHDB, reason="EVENT_ISSUES_TEST_COUCHDB_URI is not set"),
]

LINK = "https://example.com/storm"


@pytest.fixture
def db():
    """A CouchDB of this test's own, as ``get_couchdb_uri`` names it."""
    requests.get(f"{COUCHDB}_up", timeout=3).raise_for_status()
    prefix = f"rename_{uuid.uuid4().hex[:8]}_"
    # The code names databases as ``<uri><name>``; a prefix in the "uri"
    # gives this test databases of its own.
    uri = f"{COUCHDB}{prefix}"
    requests.put(f"{uri}issues", timeout=10).raise_for_status()

    def put(doc_id: str, **fields) -> None:
        requests.put(
            f"{uri}issues/{doc_id}", json=fields, timeout=10
        ).raise_for_status()

    def get(doc_id: str) -> dict:
        return requests.get(f"{uri}issues/{doc_id}", timeout=10).json()

    with (
        patch("api.db.get_couchdb_uri", return_value=uri),
        patch("tasks.init.get_couchdb_uri", return_value=uri),
    ):
        yield put, get
    requests.delete(f"{uri}issues", timeout=10)


def test_old_issues_are_renamed_and_the_stream_finds_them(db) -> None:
    put, get = db
    put(
        "old-event",
        type="issue",
        logos="Storm",
        premises=[{"type": "message", "id": LINK}],
        longevity="transient",
        status="active",
        born_at="2026-11-01T00:00:00+00:00",
        passed_at=None,
    )
    put(
        "old-trend",
        type="issue",
        logos="Storm season",
        premises=[{"type": "issue", "id": "old-event"}],
        longevity="temporal",
        status="eternal",
    )
    put(
        "new",
        type="issue",
        title="Already new",
        members=[{"type": "article", "id": LINK}],
        kind="event",
        status="active",
    )
    rev_of_new = get("new")["_rev"]

    assert init.rename_issue_fields() == 2

    event = get("old-event")
    assert event["title"] == "Storm"
    assert event["members"] == [{"type": "article", "id": LINK}]
    assert event["kind"] == "event"
    assert event["created_at"] == "2026-11-01T00:00:00+00:00"
    assert not {"logos", "premises", "longevity", "born_at", "passed_at"} & set(event)
    trend = get("old-trend")
    assert (trend["kind"], trend["status"]) == ("trend", "closed")
    assert get("new")["_rev"] == rev_of_new  # not written again

    # A second start finds nothing to rename.
    assert init.rename_issue_fields() == 0

    init.ensure_design_doc("issues", ISSUE_MEMBERS_DESIGN_DOC, ISSUE_MEMBERS_VIEWS)
    shown = enrichment._article_issue_map_from_index([LINK])[LINK]
    assert sorted((i["id"], i["title"], i["kind"]) for i in shown) == [
        ("new", "Already new", "event"),
        ("old-event", "Storm", "event"),
        ("old-trend", "Storm season", "trend"),
    ]


def test_an_issue_written_with_old_names_later_is_renamed_at_the_next_start(
    db,
) -> None:
    put, get = db
    assert init.rename_issue_fields() == 0

    put("late", type="issue", logos="Late", premises=[], longevity="epic")

    assert init.rename_issue_fields() == 1
    assert get("late")["kind"] == "epic"
