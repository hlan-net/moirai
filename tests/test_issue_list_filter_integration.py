"""Leaving the automatic Events out of the Issue lists, against a real CouchDB (#378).

The lists narrow their selector with ``without_automatic_events``. Whether
that selector keeps an Issue that has no ``origin`` at all, which is every
Issue a person or an agent made, is decided by how CouchDB matches a
missing field (neither ``$ne`` nor ``$not`` matches one) and cannot be shown
with a mock. These run the selectors the lists use.

Needs a throwaway CouchDB, named by ``EVENT_ISSUES_TEST_COUCHDB_URI`` (see
``test_event_issues_integration.py``). The tests write Issues in a userspace
of their own and delete them afterwards. Without the variable they are
skipped; CI sets it for the CouchDB service of the ``test`` job.
"""

import os
import uuid
from unittest.mock import patch

import pytest
import requests

from api.db import query_couchdb
from api.db_constants import (
    EVENT_GROUP_ORIGIN,
    TREND_LINK_ORIGIN,
    MONGO_OR,
    MONGO_REGEX,
    without_automatic_events,
)

COUCHDB = os.environ.get("EVENT_ISSUES_TEST_COUCHDB_URI", "")

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not COUCHDB, reason="EVENT_ISSUES_TEST_COUCHDB_URI is not set"),
]


@pytest.fixture
def userspace():
    """A userspace with a hand-made Event, an automatic Event and a Trend."""
    requests.get(f"{COUCHDB}_up", timeout=3).raise_for_status()
    requests.put(f"{COUCHDB}issues", timeout=10)
    name = str(uuid.uuid4())
    docs = {
        "made": {"kind": "event", "title": "Storm hits the coast"},
        "automatic": {
            "kind": "event",
            "title": "Storm closes the harbour",
            "origin": EVENT_GROUP_ORIGIN,
        },
        "trend": {"kind": "trend", "title": "Storm season"},
        "linked": {
            "kind": "trend",
            "title": "Storm after storm",
            "origin": TREND_LINK_ORIGIN,
        },
        "imported": {
            "kind": "event",
            "title": "Storm of another origin",
            "origin": "import",
        },
    }
    written = []
    for key, fields in docs.items():
        doc_id = f"{name}-{key}"
        requests.put(
            f"{COUCHDB}issues/{doc_id}",
            json={"type": "issue", "userspace": name, "status": "active", **fields},
            timeout=10,
        ).raise_for_status()
        written.append(doc_id)

    with patch("api.db.get_couchdb_uri", return_value=COUCHDB):
        yield name
    for doc_id in written:
        doc = requests.get(f"{COUCHDB}issues/{doc_id}", timeout=10).json()
        requests.delete(
            f"{COUCHDB}issues/{doc_id}", params={"rev": doc["_rev"]}, timeout=10
        )


def test_the_api_list_reads_past_a_page(userspace) -> None:
    """The pages follow `_id` and together hold the whole list."""
    from api import routes

    selector = {"userspace": userspace}
    with patch("api.routes.ISSUE_LIST_PAGE", 2):
        found = routes._all_issues(without_automatic_events(selector))
        everything = routes._all_issues({})

    ids = [d["_id"] for d in found if d["_id"].startswith(userspace)]
    assert sorted(ids) == ids
    assert {i[len(userspace) + 1 :] for i in ids} == {"made", "trend", "imported"}
    assert not [d for d in everything if d["_id"].startswith("_design/")]


def _found(userspace: str, selector: dict) -> set[str]:
    docs = query_couchdb("issues", selector, limit=1000, raise_on_error=True)
    prefix = f"{userspace}-"
    return {d["_id"][len(prefix) :] for d in docs if d["_id"].startswith(prefix)}


def test_an_issue_without_an_origin_stays_in_the_list(userspace) -> None:
    selector = {"userspace": userspace}

    assert _found(userspace, selector) == {
        "made",
        "automatic",
        "trend",
        "linked",
        "imported",
    }
    assert _found(userspace, without_automatic_events(selector)) == {
        "made",
        "trend",
        "imported",
    }


def test_the_selector_of_the_whole_list_keeps_the_others(userspace) -> None:
    """`GET /api/issues` without filters narrows an empty selector."""
    found = _found(userspace, without_automatic_events({}))

    assert found == {"made", "trend", "imported"}


def test_the_selector_of_the_event_list(userspace) -> None:
    """As the MCP tools build it: type, userspace, kind."""
    selector = {
        "type": "issue",
        "userspace": userspace,
        "kind": "event",
    }

    assert _found(userspace, selector) == {"made", "automatic", "imported"}
    assert _found(userspace, without_automatic_events(selector)) == {"made", "imported"}


def test_the_selector_of_the_search(userspace) -> None:
    """As the search builds it: an `$and` of the userspace and the text."""
    selector = {
        "$and": [
            {"userspace": userspace},
            {
                MONGO_OR: [
                    {"title": {MONGO_REGEX: "(?i)storm"}},
                    {"description": {MONGO_REGEX: "(?i)storm"}},
                ]
            },
        ]
    }

    assert _found(userspace, without_automatic_events(selector)) == {
        "made",
        "trend",
        "imported",
    }
