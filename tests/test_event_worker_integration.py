"""The event group worker against a real CouchDB and a real Redis (#378).

Only the embedding model is replaced, by a table of embeddings. Articles are
written to CouchDB, the worker reads them from the changes feed, and the
Issue is read back from CouchDB.

Needs a throwaway CouchDB and a throwaway Redis, named by
``EVENT_ISSUES_TEST_COUCHDB_URI`` and ``EVENT_STORE_TEST_REDIS_URL`` (see
``test_event_issues_integration.py`` and ``test_event_store_integration.py``).
The tests write articles whose ids start with a prefix of their own, and
delete them and every event Issue and ``events:*`` key afterwards: the store
and the Issues have no userspace to keep tests apart (#438), so both must be
throwaway. Without the variables they are skipped; CI sets both.
"""

import os
import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest
import redis as redis_library
import requests

from api.db_constants import ARTICLE_SEARCH_INDEX, ARTICLE_SEARCH_INDEX_FIELDS
from tasks import event_store, event_worker, init
from tasks.event_groups import normalise

COUCHDB = os.environ.get("EVENT_ISSUES_TEST_COUCHDB_URI", "")
REDIS_URL = os.environ.get("EVENT_STORE_TEST_REDIS_URL", "")

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not (COUCHDB and REDIS_URL),
        reason="EVENT_ISSUES_TEST_COUCHDB_URI and EVENT_STORE_TEST_REDIS_URL are not set",
    ),
]

NOW = datetime.now(timezone.utc)
STORM = normalise([1.0, 0.1] + [0.0] * (event_store.EMBEDDING_DIMENSIONS - 2))


def _find(db: str, selector: dict) -> list[dict]:
    return requests.post(
        f"{COUCHDB}{db}/_find",
        json={"selector": selector, "limit": 100},
        timeout=10,
    ).json()["docs"]


def _event_issues() -> list[dict]:
    return _find("issues", {"origin": "event_group"})


def _articles_of(prefix: str) -> list[dict]:
    return _find("articles", {"_id": {"$gt": prefix, "$lt": f"{prefix}\ufff0"}})


def _clear(client: redis_library.Redis, prefix: str) -> None:
    for db, docs in (("articles", _articles_of(prefix)), ("issues", _event_issues())):
        for doc in docs:
            requests.delete(
                f"{COUCHDB}{db}/{doc['_id']}", params={"rev": doc["_rev"]}, timeout=10
            )
    keys = list(client.scan_iter(match="events:*"))
    if keys:
        client.delete(*keys)


@pytest.fixture
def space():
    requests.get(f"{COUCHDB}_up", timeout=3).raise_for_status()
    for name in ("articles", "issues", "config"):
        requests.put(f"{COUCHDB}{name}", timeout=10)
    client = redis_library.Redis.from_url(REDIS_URL, decode_responses=True)
    prefix = f"test-{uuid.uuid4()}"
    _clear(client, prefix)
    with (
        patch("api.db.get_couchdb_uri", return_value=COUCHDB),
        patch("tasks.event_worker.get_couchdb_uri", return_value=COUCHDB),
        patch("tasks.init.get_couchdb_uri", return_value=COUCHDB),
        patch("tasks.init.ensure_db"),
        patch("tasks.event_store.get_redis_client", return_value=client),
        patch("tasks.event_worker.get_redis_client", return_value=client),
        patch("tasks.event_worker.embed_article", return_value=STORM),
    ):
        # The word weights are read from the search index, as start-up makes it.
        init.create_index(
            "articles",
            ARTICLE_SEARCH_INDEX_FIELDS,
            ARTICLE_SEARCH_INDEX,
            ddoc=ARTICLE_SEARCH_INDEX,
        )
        yield prefix
    _clear(client, prefix)


def _store_article(prefix: str, name: str, host: str, hours_ago: float) -> str:
    doc = {
        "_id": f"{prefix}-{name}",
        "title": f"Storm closes the port ({host})",
        "summary": "<p>Ships wait at sea.</p>",
        "content": "",
        "link": f"https://www.{host}/{name}",
        "feed_url": f"https://www.{host}/rss",
        "published": (NOW - timedelta(hours=hours_ago)).isoformat(),
    }
    requests.put(
        f"{COUCHDB}articles/{doc['_id']}", json=doc, timeout=10
    ).raise_for_status()
    return doc["_id"]


def _seq() -> str:
    return requests.get(f"{COUCHDB}articles", timeout=10).json()["update_seq"]


def test_articles_from_the_feed_become_an_issue_in_couchdb(space) -> None:
    worker = event_worker.EventGroupWorker()
    worker.last_seq = _seq()
    first = _store_article(space, "a", "yle.fi", 3)
    second = _store_article(space, "b", "bbc.co.uk", 1)

    with patch.object(worker, "_save_seq") as save:
        worker.process_changes()

    save.assert_called_once()
    (issue,) = _event_issues()
    assert issue["origin"] == "event_group"
    assert issue["title"] == "Storm closes the port (yle.fi)"
    assert [m["id"] for m in issue["event"]["articles"]] == [first, second]
    assert [p["id"] for p in issue["members"]] == [
        "https://www.yle.fi/a",
        "https://www.bbc.co.uk/b",
    ]
    assert event_store.stored_ids([first, second]) == {first, second}
    weights, _fitted_at = event_store.load_weights()
    assert weights.document_count >= 2  # read from the search index
    assert weights.document_frequency["storm"] >= 2
    assert event_store.load_waiting() == set()

    # A third article, and the first one written to again (as an annotation is).
    third = _store_article(space, "c", "hs.fi", 0.5)
    doc = requests.get(f"{COUCHDB}articles/{first}", timeout=10).json()
    requests.put(
        f"{COUCHDB}articles/{first}", json={**doc, "annotations": {}}, timeout=10
    ).raise_for_status()

    with patch.object(worker, "_save_seq"):
        worker.process_changes()

    (issue,) = _event_issues()
    assert [m["id"] for m in issue["event"]["articles"]] == [first, second, third]
    assert issue["_rev"].startswith("2-")  # one write for the one new article
