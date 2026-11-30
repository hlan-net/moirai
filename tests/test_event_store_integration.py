"""The grouping store against a real Redis (#378).

The unit tests run against a stand-in that repeats the clean-up script in
Python. These run the script itself, in Redis: that it is valid, that it
removes the ids of missing and damaged records from the index, and that an
article saved again while the window is read keeps its place.

Needs a throwaway Redis, named by ``EVENT_STORE_TEST_REDIS_URL``::

    docker run -d --rm -p 127.0.0.1:16379:6379 redis:8-alpine
    EVENT_STORE_TEST_REDIS_URL=redis://127.0.0.1:16379/0 \\
        pytest -m integration tests/test_event_store_integration.py

The tests write only keys of a userspace of their own and delete them
afterwards. Without the variable they are skipped; CI sets it for the Redis
service of the ``test`` job.
"""

import os
import uuid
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

    def __init__(self, client: redis_library.Redis, space: str) -> None:
        self._client = client
        self._space = space
        self.save_after_read: Article | None = None

    def __getattr__(self, name: str):
        return getattr(self._client, name)

    def mget(self, keys):
        records = self._client.mget(keys)
        if self.save_after_read is not None:
            article, self.save_after_read = self.save_after_read, None
            assert event_store.save_article(self._space, article, now=NOW)
        return records


@pytest.fixture
def store():
    client = redis_library.Redis.from_url(REDIS_URL, decode_responses=True)
    space = f"test-{uuid.uuid4()}"
    wrapped = SavingMeanwhile(client, space)
    with patch("tasks.event_store.get_redis_client", return_value=wrapped):
        yield wrapped, client, space
    leftovers = list(client.scan_iter(match=f"events:*:{space}*"))
    if leftovers:
        client.delete(*leftovers)


def _article(doc_id: str) -> Article:
    return Article(
        id=doc_id,
        published=NOW - timedelta(hours=1),
        publisher="yle.fi",
        embedding=normalise([1.0] * event_store.EMBEDDING_DIMENSIONS),
        words={"storm": 0.6, "port": 0.8},
    )


def _ids(space: str) -> list[str]:
    return sorted(a.id for a in event_store.load_window(space, now=NOW))


def _index(client: redis_library.Redis, space: str) -> list[str]:
    return sorted(client.zrange(f"events:window:{space}", 0, -1))


def _damage(client: redis_library.Redis, space: str, doc_id: str) -> None:
    client.set(f"events:article:{space}:{doc_id}", "{not json", keepttl=True)


def test_an_article_and_the_weights_come_back_from_redis(store) -> None:
    _wrapped, client, space = store
    article = _article("a")

    assert event_store.save_article(space, article, now=NOW)
    assert event_store.save_weights(space, WordWeights.fit(["storm closes port"]), NOW)

    (loaded,) = event_store.load_window(space, now=NOW)
    assert loaded.publisher == "yle.fi"
    assert loaded.embedding == pytest.approx(article.embedding)
    assert loaded.words == article.words
    weights, fitted_at = event_store.load_weights(space)
    assert weights.document_count == 1 and fitted_at == NOW
    lifetime = client.ttl(f"events:article:{space}:a")
    assert 0 < lifetime <= event_store.ARTICLE_TTL.total_seconds() - 3600


def test_missing_and_damaged_records_leave_the_index(store) -> None:
    _wrapped, client, space = store
    for name in ("gone", "broken", "fine"):
        event_store.save_article(space, _article(name), now=NOW)
    client.delete(f"events:article:{space}:gone")
    _damage(client, space, "broken")

    assert _ids(space) == ["fine"]
    assert _index(client, space) == ["fine"]


def test_a_missing_record_saved_again_during_the_read_stays(store) -> None:
    wrapped, client, space = store
    event_store.save_article(space, _article("a"), now=NOW)
    client.delete(f"events:article:{space}:a")
    wrapped.save_after_read = _article("a")

    assert _ids(space) == []  # this read came too early to see it
    assert _index(client, space) == ["a"]
    assert _ids(space) == ["a"]


def test_a_damaged_record_replaced_during_the_read_stays(store) -> None:
    wrapped, client, space = store
    event_store.save_article(space, _article("a"), now=NOW)
    _damage(client, space, "a")
    wrapped.save_after_read = _article("a")

    assert _ids(space) == []
    assert _index(client, space) == ["a"]
    assert _ids(space) == ["a"]


def test_an_index_entry_older_than_the_window_is_dropped(store) -> None:
    _wrapped, client, space = store
    event_store.save_article(space, _article("a"), now=NOW)
    old = (NOW - event_store.ARTICLE_TTL - timedelta(hours=1)).timestamp()
    client.zadd(f"events:window:{space}", {"long-gone": old})

    assert _ids(space) == ["a"]
    assert _index(client, space) == ["a"]


def test_stored_ids_and_waiting_articles_in_redis(store) -> None:
    _wrapped, client, space = store
    event_store.save_article(space, _article("a"), now=NOW)

    assert event_store.stored_ids(space, ["a", "b"]) == {"a"}
    assert event_store.save_waiting(space, ["a", "x"])
    assert event_store.load_waiting(space) == {"a", "x"}
    assert 0 < client.ttl(f"events:waiting:{space}")
    event_store.save_waiting(space, [])
    assert event_store.load_waiting(space) == set()


def test_only_one_run_holds_the_lock_of_a_userspace(store, monkeypatch) -> None:
    _wrapped, client, space = store
    monkeypatch.setattr(event_store, "LOCK_WAIT", 0.2)

    with event_store.grouping_lock(space) as first:
        with event_store.grouping_lock(space) as second:
            with event_store.grouping_lock(f"{space}-other") as elsewhere:
                held = (first, second, elsewhere)
        lifetime = client.ttl(f"events:lock:{space}")
    with event_store.grouping_lock(space) as afterwards:
        again = afterwards

    assert held == (True, False, True)
    assert 0 < lifetime <= event_store.LOCK_SECONDS  # it frees itself
    assert again is True
    assert client.exists(f"events:lock:{space}") == 0
