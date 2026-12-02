"""The grouping store against a real Redis (#378).

The unit tests run against a stand-in that repeats the clean-up script in
Python. These run the script itself, in Redis: that it is valid, that it
removes the ids of missing and damaged records from the index, and that an
article saved again while the window is read keeps its place.

Needs a throwaway Redis, named by ``EVENT_STORE_TEST_REDIS_URL``::

    docker run -d --rm -p 127.0.0.1:16379:6379 redis:8-alpine
    EVENT_STORE_TEST_REDIS_URL=redis://127.0.0.1:16379/0 \\
        pytest -m integration tests/test_event_store_integration.py

The store has one set of keys (#438), so the tests delete every
``events:*`` key before and after each test: the Redis must be one of its
own. Without the variable they are skipped; CI sets it for the Redis
service of the ``test`` job.
"""

import os
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest
import redis as redis_library

from tasks import event_store
from tasks.event_groups import Article, WordWeights, normalise

REDIS_URL = os.environ.get("EVENT_STORE_TEST_REDIS_URL", "")

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not REDIS_URL, reason="EVENT_STORE_TEST_REDIS_URL is not set"),
]

NOW = datetime.now(timezone.utc)


class SavingMeanwhile:
    """The real client, except that an article can be saved right after a read."""

    def __init__(self, client: redis_library.Redis) -> None:
        self._client = client
        self.save_after_read: Article | None = None

    def __getattr__(self, name: str):
        return getattr(self._client, name)

    def mget(self, keys):
        records = self._client.mget(keys)
        if self.save_after_read is not None:
            article, self.save_after_read = self.save_after_read, None
            assert event_store.save_article(article, now=NOW)
        return records


def _clear(client: redis_library.Redis) -> None:
    keys = list(client.scan_iter(match="events:*"))
    if keys:
        client.delete(*keys)


@pytest.fixture
def store():
    client = redis_library.Redis.from_url(REDIS_URL, decode_responses=True)
    _clear(client)
    wrapped = SavingMeanwhile(client)
    with patch("tasks.event_store.get_redis_client", return_value=wrapped):
        yield wrapped, client
    _clear(client)


def _article(doc_id: str) -> Article:
    return Article(
        id=doc_id,
        published=NOW - timedelta(hours=1),
        publisher="yle.fi",
        embedding=normalise([1.0] * event_store.EMBEDDING_DIMENSIONS),
        words={"storm": 0.6, "port": 0.8},
    )


def _ids() -> list[str]:
    return sorted(a.id for a in event_store.load_window(now=NOW))


def _index(client: redis_library.Redis) -> list[str]:
    return sorted(client.zrange("events:window", 0, -1))


def _damage(client: redis_library.Redis, doc_id: str) -> None:
    client.set(f"events:article:{doc_id}", "{not json", keepttl=True)


def test_an_article_and_the_weights_come_back_from_redis(store) -> None:
    _wrapped, client = store
    article = _article("a")

    assert event_store.save_article(article, now=NOW)
    assert event_store.save_weights(WordWeights.fit(["storm closes port"]), NOW)

    (loaded,) = event_store.load_window(now=NOW)
    assert loaded.publisher == "yle.fi"
    assert loaded.embedding == pytest.approx(article.embedding)
    assert loaded.words == article.words
    weights, fitted_at = event_store.load_weights()
    assert weights.document_count == 1 and fitted_at == NOW
    lifetime = client.ttl("events:article:a")
    assert 0 < lifetime <= event_store.ARTICLE_TTL.total_seconds() - 3600


def test_missing_and_damaged_records_leave_the_index(store) -> None:
    _wrapped, client = store
    for name in ("gone", "broken", "fine"):
        event_store.save_article(_article(name), now=NOW)
    client.delete("events:article:gone")
    _damage(client, "broken")

    assert _ids() == ["fine"]
    assert _index(client) == ["fine"]


def test_a_missing_record_saved_again_during_the_read_stays(store) -> None:
    wrapped, client = store
    event_store.save_article(_article("a"), now=NOW)
    client.delete("events:article:a")
    wrapped.save_after_read = _article("a")

    assert _ids() == []  # this read came too early to see it
    assert _index(client) == ["a"]
    assert _ids() == ["a"]


def test_a_damaged_record_replaced_during_the_read_stays(store) -> None:
    wrapped, client = store
    event_store.save_article(_article("a"), now=NOW)
    _damage(client, "a")
    wrapped.save_after_read = _article("a")

    assert _ids() == []
    assert _index(client) == ["a"]
    assert _ids() == ["a"]


def test_an_index_entry_older_than_the_window_is_dropped(store) -> None:
    _wrapped, client = store
    event_store.save_article(_article("a"), now=NOW)
    old = (NOW - event_store.ARTICLE_TTL - timedelta(hours=1)).timestamp()
    client.zadd("events:window", {"long-gone": old})

    assert _ids() == ["a"]
    assert _index(client) == ["a"]


def test_stored_ids_and_waiting_articles_in_redis(store) -> None:
    _wrapped, client = store
    event_store.save_article(_article("a"), now=NOW)

    assert event_store.stored_ids(["a", "b"]) == {"a"}
    assert event_store.save_waiting(["a", "x"])
    assert event_store.load_waiting() == {"a", "x"}
    assert 0 < client.ttl("events:waiting")
    event_store.save_waiting([])
    assert event_store.load_waiting() == set()


def test_only_one_run_holds_the_lock(store, monkeypatch) -> None:
    _wrapped, client = store
    monkeypatch.setattr(event_store, "LOCK_WAIT", 0.2)

    with event_store.grouping_lock() as first:
        with event_store.grouping_lock() as second:
            held = (first, second)
        lifetime = client.ttl("events:lock")
    with event_store.grouping_lock() as afterwards:
        again = afterwards

    assert held == (True, False)
    assert 0 < lifetime <= event_store.LOCK_SECONDS  # it frees itself
    assert again is True
    assert client.exists("events:lock") == 0
