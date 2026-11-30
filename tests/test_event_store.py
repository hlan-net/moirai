"""Unit tests for tasks/event_store.py (#378), on a stand-in for Redis."""

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest

from tasks import event_store
from tasks.event_groups import Article, EventGroups, WordWeights, normalise

NOW = datetime(2026, 11, 30, 12, tzinfo=timezone.utc)
SPACE = "23452b08-0000-4000-8000-000000000001"
DIMENSIONS = event_store.EMBEDDING_DIMENSIONS


def _embedding(*head: float) -> tuple[float, ...]:
    """A unit embedding of the model's length that starts with the given numbers."""
    return normalise(list(head) + [0.0] * (DIMENSIONS - len(head)))


def _packed(*head: float) -> str:
    import base64
    import struct

    values = list(head) + [0.0] * (DIMENSIONS - len(head))
    return base64.b64encode(struct.pack(f"<{DIMENSIONS}f", *values)).decode()


class FakeLock:
    """A lock that is free unless the stand-in says someone holds it."""

    def __init__(self, redis, name, timeout, blocking_timeout) -> None:
        self.redis, self.name = redis, name
        redis.lock_settings = (timeout, blocking_timeout)

    def acquire(self) -> bool:
        if self.name in self.redis.held:
            return False
        self.redis.held.add(self.name)
        return True

    def release(self) -> None:
        if self.redis.release_fails:
            raise RuntimeError("the lock had run out")
        self.redis.held.discard(self.name)


class FakeRedis:
    """The few Redis commands the store uses, with string values."""

    def __init__(self) -> None:
        self.values: dict[str, str] = {}
        self.ttl: dict[str, int] = {}
        self.sorted: dict[str, dict[str, float]] = {}
        self.held: set[str] = set()
        self.release_fails = False
        self.lock_settings = None

    def set(self, key, value, ex):
        self.values[key] = value
        self.ttl[key] = ex

    def get(self, key):
        return self.values.get(key)

    def mget(self, keys):
        return [self.values.get(key) for key in keys]

    def zadd(self, key, mapping):
        self.sorted.setdefault(key, {}).update(mapping)

    @staticmethod
    def _bound(value):
        text = str(value)
        if text == "-inf":
            return float("-inf"), False
        if text == "+inf":
            return float("inf"), False
        if text.startswith("("):
            return float(text[1:]), True
        return float(text), False

    def zrangebyscore(self, key, low, high):
        (lo, lo_open), (hi, hi_open) = self._bound(low), self._bound(high)
        members = self.sorted.get(key, {})
        return [
            m
            for m, s in sorted(members.items(), key=lambda item: item[1])
            if (s > lo if lo_open else s >= lo) and (s < hi if hi_open else s <= hi)
        ]

    def zmscore(self, key, members):
        return [self.sorted.get(key, {}).get(member) for member in members]

    def delete(self, *keys):
        for key in keys:
            self.values.pop(key, None)

    def lock(self, name, timeout, blocking_timeout):
        return FakeLock(self, name, timeout, blocking_timeout)

    def zrem(self, key, *members):
        for member in members:
            self.sorted.get(key, {}).pop(member, None)

    def eval(self, script, numkeys, *rest):
        """The one script of the store, in Python; Redis runs it as one step."""
        assert script == event_store._REMOVE_STALE
        keys, arguments = rest[:numkeys], rest[numkeys:]
        removed = 0
        for position, key in enumerate(keys[1:]):
            member, seen = arguments[2 * position], arguments[2 * position + 1]
            current = self.values.get(key)
            if current is None or (seen != "" and current == seen):
                removed += self.sorted.get(keys[0], {}).pop(member, None) is not None
        return removed

    def zremrangebyscore(self, key, low, high):
        for member in self.zrangebyscore(key, low, high):
            del self.sorted[key][member]


@pytest.fixture
def redis():
    fake = FakeRedis()
    with patch("tasks.event_store.get_redis_client", return_value=fake):
        yield fake


def _article(doc_id: str, hours_ago: float = 0, source: str = "yle.fi") -> Article:
    return Article(
        id=doc_id,
        published=NOW - timedelta(hours=hours_ago),
        publisher=source,
        embedding=_embedding(1.0, 2.0, 3.0),
        words={"storm": 0.6, "port": 0.8},
    )


def test_an_article_comes_back_as_it_was_stored(redis) -> None:
    article = _article("a", hours_ago=2)

    assert event_store.save_article(SPACE, article, now=NOW)
    (loaded,) = event_store.load_window(SPACE, now=NOW)

    assert loaded.id == "a"
    assert loaded.published == article.published
    assert loaded.publisher == "yle.fi"
    assert loaded.words == {"storm": 0.6, "port": 0.8}
    # Stored as 32-bit floats: equal to about seven digits.
    assert loaded.embedding == pytest.approx(article.embedding, abs=1e-6)


def test_the_window_is_ordered_by_time_and_kept_per_userspace(redis) -> None:
    event_store.save_article(SPACE, _article("new", hours_ago=1), now=NOW)
    event_store.save_article(SPACE, _article("old", hours_ago=30), now=NOW)
    event_store.save_article("another-userspace", _article("theirs"), now=NOW)

    assert [a.id for a in event_store.load_window(SPACE, now=NOW)] == ["old", "new"]


def test_an_article_expires_when_it_can_no_longer_link_or_merge(redis) -> None:
    lifetime = event_store.ARTICLE_TTL
    event_store.save_article(SPACE, _article("a"), now=NOW)
    event_store.save_article(SPACE, _article("too-old", hours_ago=1), now=NOW)

    assert redis.ttl[f"events:article:{SPACE}:a"] == int(lifetime.total_seconds())
    later = NOW + lifetime - timedelta(minutes=30)
    assert [a.id for a in event_store.load_window(SPACE, now=later)] == ["a"]
    # The index is cleaned as it is read.
    assert "too-old" not in redis.sorted[f"events:window:{SPACE}"]


def test_a_record_that_has_expired_or_is_damaged_is_skipped(redis) -> None:
    for name in ("gone", "broken", "fine"):
        event_store.save_article(SPACE, _article(name), now=NOW)
    del redis.values[f"events:article:{SPACE}:gone"]
    redis.values[f"events:article:{SPACE}:broken"] = "{not json"

    assert [a.id for a in event_store.load_window(SPACE, now=NOW)] == ["fine"]


def test_a_naive_time_is_taken_as_utc(redis) -> None:
    naive = Article("a", NOW.replace(tzinfo=None), "yle.fi", _embedding(1.0), {})

    event_store.save_article(SPACE, naive, now=NOW)

    assert event_store.load_window(SPACE, now=NOW)[0].published == NOW


def test_stored_articles_can_be_grouped(redis) -> None:
    event_store.save_article(
        SPACE, _article("a", hours_ago=3, source="yle.fi"), now=NOW
    )
    event_store.save_article(
        SPACE, _article("b", hours_ago=1, source="bbc.co.uk"), now=NOW
    )

    groups = EventGroups()
    groups.add(event_store.load_window(SPACE, now=NOW))

    assert groups.group_of("a") == groups.group_of("b")
    assert groups.is_flagged("a")


def test_word_weights_come_back_with_the_time_they_were_fitted(redis) -> None:
    weights = WordWeights.fit(["storm closes port", "election debate"])

    assert event_store.save_weights(SPACE, weights, fitted_at=NOW)
    loaded, fitted_at = event_store.load_weights(SPACE)

    assert fitted_at == NOW
    assert loaded.vector("storm closes port") == weights.vector("storm closes port")


def test_no_weights_stored_yet(redis) -> None:
    assert event_store.load_weights(SPACE) is None


def test_without_redis_nothing_is_stored_and_nothing_fails() -> None:
    with patch("tasks.event_store.get_redis_client", return_value=None):
        assert event_store.save_article(SPACE, _article("a")) is False
        assert event_store.load_window(SPACE, now=NOW) == []
        assert event_store.save_weights(SPACE, WordWeights.fit([])) is False
        assert event_store.load_weights(SPACE) is None


def test_a_failing_redis_is_logged_not_raised() -> None:
    broken = MagicMock()
    for command in (
        "set",
        "zadd",
        "get",
        "mget",
        "zrangebyscore",
        "zremrangebyscore",
    ):
        getattr(broken, command).side_effect = ConnectionError("redis is away")

    with patch("tasks.event_store.get_redis_client", return_value=broken):
        assert event_store.save_article(SPACE, _article("a")) is False
        assert event_store.load_window(SPACE, now=NOW) == []
        assert event_store.save_weights(SPACE, WordWeights.fit([])) is False
        assert event_store.load_weights(SPACE) is None


def test_no_userspace_means_nothing_to_store_under(redis) -> None:
    assert event_store.save_article("", _article("a")) is False
    assert event_store.load_window("", now=NOW) == []
    assert redis.values == {}


def test_the_lifetime_counts_from_publication_not_from_storing(redis) -> None:
    lifetime = int(event_store.ARTICLE_TTL.total_seconds())

    assert event_store.save_article(SPACE, _article("late", hours_ago=48), now=NOW)

    assert redis.ttl[f"events:article:{SPACE}:late"] == lifetime - 48 * 3600


def test_an_article_already_too_old_is_not_stored(redis) -> None:
    hours = event_store.ARTICLE_TTL.total_seconds() / 3600 + 1

    assert (
        event_store.save_article(SPACE, _article("old", hours_ago=hours), now=NOW)
        is False
    )
    assert redis.values == {} and redis.sorted == {}


def test_an_article_dated_in_the_future_gets_the_full_lifetime_at_most(redis) -> None:
    event_store.save_article(SPACE, _article("ahead", hours_ago=-5), now=NOW)

    assert redis.ttl[f"events:article:{SPACE}:ahead"] == int(
        event_store.ARTICLE_TTL.total_seconds()
    )


def test_a_missing_record_is_removed_from_the_index(redis) -> None:
    event_store.save_article(SPACE, _article("evicted"), now=NOW)
    event_store.save_article(SPACE, _article("kept"), now=NOW)
    del redis.values[f"events:article:{SPACE}:evicted"]

    event_store.load_window(SPACE, now=NOW)

    assert list(redis.sorted[f"events:window:{SPACE}"]) == ["kept"]


@pytest.mark.parametrize(
    "field, value",
    [
        ("words", []),
        ("words", "storm"),
        ("words", {"storm": "heavy"}),
        ("words", {"storm": True}),
        ("embedding", "!!!"),
        ("embedding", ""),
        ("embedding", "AAAAAAA="),  # five bytes: not whole 32-bit floats
        ("embedding", _packed(float("nan"), 1.0)),
        ("embedding", _packed(float("inf"), 1.0)),
        ("embedding", "AACAPwAAAEA="),  # two numbers: another model's length
        ("words", {"storm": float("nan")}),
        ("words", {"storm": float("inf")}),
        ("published", "yesterday"),
        ("published", 20261130),
        ("publisher", {}),
        ("publisher", None),
    ],
)
def test_a_record_with_a_damaged_field_is_skipped(redis, field, value) -> None:
    import json

    event_store.save_article(SPACE, _article("bad"), now=NOW)
    event_store.save_article(SPACE, _article("good"), now=NOW)
    key = f"events:article:{SPACE}:bad"
    record = json.loads(redis.values[key])
    record[field] = value
    redis.values[key] = json.dumps(record)

    loaded = event_store.load_window(SPACE, now=NOW)

    assert [a.id for a in loaded] == ["good"]
    groups = EventGroups()
    groups.add(loaded)  # what is returned can always be grouped
    assert groups.publishers("good") == {"yle.fi"}
    # The damaged record is not read and logged again on the next read.
    assert list(redis.sorted[f"events:window:{SPACE}"]) == ["good"]


def test_a_record_without_words_is_an_article_without_words(redis) -> None:
    import json

    event_store.save_article(SPACE, _article("a"), now=NOW)
    key = f"events:article:{SPACE}:a"
    record = json.loads(redis.values[key])
    del record["words"]
    redis.values[key] = json.dumps(record)

    assert event_store.load_window(SPACE, now=NOW)[0].words == {}


def test_a_stored_time_without_an_offset_is_taken_as_utc(redis) -> None:
    import json

    event_store.save_article(SPACE, _article("a", source="yle.fi"), now=NOW)
    event_store.save_article(SPACE, _article("b", source="hs.fi"), now=NOW)
    key = f"events:article:{SPACE}:a"
    record = json.loads(redis.values[key])
    record["published"] = "2026-11-30T12:00:00"
    redis.values[key] = json.dumps(record)

    loaded = event_store.load_window(SPACE, now=NOW)

    assert {a.id: a.published for a in loaded} == {"a": NOW, "b": NOW}
    EventGroups().add(loaded)  # aware and naive times would not compare


@pytest.mark.parametrize(
    "change",
    [
        {"document_frequency": []},
        {"document_frequency": {"storm": "often"}},
        {"document_frequency": {"storm": 1.5}},
        {"document_frequency": {"storm": -1}},
        {"document_frequency": {"storm": True}},
        {"document_frequency": {"storm": 2}},  # of one article
        {"document_count": 0},
        {"document_count": "many"},
        {"document_count": None},
        {"document_count": -3},
        {"fitted_at": "last week"},
        {"fitted_at": None},
    ],
)
def test_damaged_word_weights_are_refused_when_read(redis, change) -> None:
    import json

    event_store.save_weights(SPACE, WordWeights.fit(["storm closes port"]), NOW)
    key = f"events:weights:{SPACE}"
    redis.values[key] = json.dumps({**json.loads(redis.values[key]), **change})

    assert event_store.load_weights(SPACE) is None


@pytest.mark.parametrize("record", ["[]", '"weights"', "{not json", "null"])
def test_a_weights_record_of_the_wrong_shape_is_refused(redis, record) -> None:
    redis.values[f"events:weights:{SPACE}"] = record

    assert event_store.load_weights(SPACE) is None


def test_weights_that_are_read_can_always_weight_a_text(redis) -> None:
    import json

    event_store.save_weights(SPACE, WordWeights.fit(["storm closes port"]), NOW)
    key = f"events:weights:{SPACE}"
    record = json.loads(redis.values[key])
    record["fitted_at"] = "2026-11-30T12:00:00"  # no offset
    redis.values[key] = json.dumps(record)

    weights, fitted_at = event_store.load_weights(SPACE)

    assert fitted_at == NOW
    assert weights.vector("Storm closes the port, new word")


def test_an_embedding_of_another_length_is_not_stored(redis) -> None:
    short = Article("a", NOW, "yle.fi", normalise([1.0, 2.0, 3.0]), {})

    assert event_store.save_article(SPACE, short, now=NOW) is False
    assert redis.values == {} and redis.sorted == {}


def test_a_stored_embedding_keeps_the_models_length(redis) -> None:
    event_store.save_article(SPACE, _article("a"), now=NOW)

    assert len(event_store.load_window(SPACE, now=NOW)[0].embedding) == DIMENSIONS


# --- a save that lands while the window is being read -------------------------


class SavedMeanwhile(FakeRedis):
    """A stand-in where an article is saved again just after the read."""

    def __init__(self, article: Article) -> None:
        super().__init__()
        self.article = article
        self.racing = False

    def mget(self, keys):
        records = super().mget(keys)
        if self.racing:
            self.racing = False
            event_store.save_article(SPACE, self.article, now=NOW)
        return records


@pytest.mark.parametrize("state", ["missing", "damaged"])
def test_an_article_saved_again_during_the_read_stays_in_the_index(state) -> None:
    article = _article("a")
    fake = SavedMeanwhile(article)
    key = f"events:article:{SPACE}:a"
    with patch("tasks.event_store.get_redis_client", return_value=fake):
        event_store.save_article(SPACE, article, now=NOW)
        if state == "missing":
            del fake.values[key]
        else:
            fake.values[key] = "{not json"
        fake.racing = True

        assert event_store.load_window(SPACE, now=NOW) == []  # read too early
        # The clean-up saw the new record and left the id alone.
        assert [a.id for a in event_store.load_window(SPACE, now=NOW)] == ["a"]


def test_the_clean_up_names_the_index_and_each_record_as_it_was_read(redis) -> None:
    event_store.save_article(SPACE, _article("gone"), now=NOW)
    event_store.save_article(SPACE, _article("broken"), now=NOW)
    del redis.values[f"events:article:{SPACE}:gone"]
    redis.values[f"events:article:{SPACE}:broken"] = "{not json"

    with patch.object(redis, "eval", wraps=redis.eval) as script:
        event_store.load_window(SPACE, now=NOW)

    (call,) = script.call_args_list
    assert call.args[1] == 3
    assert set(call.args[2:5]) == {
        f"events:window:{SPACE}",
        f"events:article:{SPACE}:gone",
        f"events:article:{SPACE}:broken",
    }
    assert call.args[2] == f"events:window:{SPACE}"
    pairs = dict(zip(call.args[5::2], call.args[6::2]))
    assert pairs == {"gone": "", "broken": "{not json"}


def test_a_failing_clean_up_does_not_fail_the_read(redis) -> None:
    event_store.save_article(SPACE, _article("gone"), now=NOW)
    event_store.save_article(SPACE, _article("fine"), now=NOW)
    del redis.values[f"events:article:{SPACE}:gone"]

    with patch.object(redis, "eval", side_effect=ConnectionError("redis is away")):
        assert [a.id for a in event_store.load_window(SPACE, now=NOW)] == ["fine"]


# --- which articles are stored ------------------------------------------------


def test_stored_ids_are_the_ones_in_the_index(redis) -> None:
    event_store.save_article(SPACE, _article("a"), now=NOW)

    assert event_store.stored_ids(SPACE, ["a", "b"]) == {"a"}
    assert event_store.stored_ids(SPACE, []) == set()


def test_stored_ids_are_unknown_without_redis_or_when_it_fails() -> None:
    with patch("tasks.event_store.get_redis_client", return_value=None):
        assert event_store.stored_ids(SPACE, ["a"]) is None

    broken = MagicMock()
    broken.zmscore.side_effect = ConnectionError("redis is away")
    with patch("tasks.event_store.get_redis_client", return_value=broken):
        assert event_store.stored_ids(SPACE, ["a"]) is None


# --- articles that wait for an Issue ------------------------------------------


def test_waiting_articles_come_back_and_are_replaced_by_the_next_ones(redis) -> None:
    assert event_store.load_waiting(SPACE) == set()

    assert event_store.save_waiting(SPACE, {"b", "a"})
    assert event_store.load_waiting(SPACE) == {"a", "b"}
    assert redis.ttl[f"events:waiting:{SPACE}"] == int(
        event_store.ARTICLE_TTL.total_seconds()
    )

    event_store.save_waiting(SPACE, ["c"])
    assert event_store.load_waiting(SPACE) == {"c"}

    event_store.save_waiting(SPACE, [])
    assert f"events:waiting:{SPACE}" not in redis.values


@pytest.mark.parametrize("record", ["{not json", '"a"', '{"a": 1}', "[1, null]"])
def test_a_damaged_waiting_record_is_no_articles(redis, record) -> None:
    redis.values[f"events:waiting:{SPACE}"] = record

    assert event_store.load_waiting(SPACE) == set()


def test_waiting_without_redis() -> None:
    with patch("tasks.event_store.get_redis_client", return_value=None):
        assert event_store.save_waiting(SPACE, ["a"]) is False
        assert event_store.load_waiting(SPACE) == set()


# --- the lock -----------------------------------------------------------------


def test_the_lock_is_held_inside_and_free_after(redis) -> None:
    with event_store.grouping_lock(SPACE) as held:
        assert held is True
        assert redis.held == {f"events:lock:{SPACE}"}
        with event_store.grouping_lock(SPACE) as second:
            assert second is False  # another run has it

    assert redis.held == set()
    assert redis.lock_settings == (event_store.LOCK_SECONDS, event_store.LOCK_WAIT)


def test_the_lock_is_freed_when_the_run_fails(redis) -> None:
    def run() -> None:
        with event_store.grouping_lock(SPACE):
            raise ValueError("the run broke")

    with pytest.raises(ValueError):
        run()

    assert redis.held == set()


def test_a_lock_that_cannot_be_released_does_not_fail_the_run(redis) -> None:
    redis.release_fails = True

    with event_store.grouping_lock(SPACE) as held:
        assert held is True


def test_no_lock_without_redis_or_when_it_fails() -> None:
    with patch("tasks.event_store.get_redis_client", return_value=None):
        with event_store.grouping_lock(SPACE) as held:
            assert held is False

    broken = MagicMock()
    broken.lock.side_effect = ConnectionError("redis is away")
    with patch("tasks.event_store.get_redis_client", return_value=broken):
        with event_store.grouping_lock(SPACE) as held:
            assert held is False


# --- telling "unknown" from "nothing" -----------------------------------------


def test_strict_reads_answer_as_usual_when_redis_works(redis) -> None:
    event_store.save_article(SPACE, _article("a"), now=NOW)
    event_store.save_waiting(SPACE, ["a"])

    assert [a.id for a in event_store.load_window(SPACE, NOW, strict=True)] == ["a"]
    assert event_store.load_waiting(SPACE, strict=True) == {"a"}
    assert event_store.load_window("empty", NOW, strict=True) == []
    assert event_store.load_waiting("empty", strict=True) == set()


def test_strict_reads_raise_without_redis() -> None:
    with patch("tasks.event_store.get_redis_client", return_value=None):
        with pytest.raises(event_store.StoreUnavailable):
            event_store.load_window(SPACE, NOW, strict=True)
        with pytest.raises(event_store.StoreUnavailable):
            event_store.load_waiting(SPACE, strict=True)


@pytest.mark.parametrize("command", ["zremrangebyscore", "zrangebyscore", "mget"])
def test_a_strict_read_of_the_window_raises_when_redis_fails(redis, command) -> None:
    event_store.save_article(SPACE, _article("a"), now=NOW)

    with patch.object(redis, command, side_effect=ConnectionError("away")):
        with pytest.raises(event_store.StoreUnavailable):
            event_store.load_window(SPACE, NOW, strict=True)
        relaxed = event_store.load_window(SPACE, NOW)

    assert relaxed == []


def test_a_strict_read_of_the_waiting_list_raises_when_redis_fails(redis) -> None:
    with patch.object(redis, "get", side_effect=ConnectionError("away")):
        with pytest.raises(event_store.StoreUnavailable):
            event_store.load_waiting(SPACE, strict=True)


def test_a_damaged_waiting_record_is_empty_even_when_strict(redis) -> None:
    redis.values[f"events:waiting:{SPACE}"] = "{not json"

    assert event_store.load_waiting(SPACE, strict=True) == set()
