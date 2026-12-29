"""Unit tests for tasks/event_worker.py (#378): new articles become groups.

Redis and CouchDB are stand-ins and the model is replaced by a table of
embeddings; the rules, the store and the Issues are the real modules.
"""

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest

from tasks import event_issues, event_store, event_worker
from tasks.event_groups import WordWeights, normalise
from tests.test_event_issues import FakeDb
from tests.test_event_store import FakeRedis

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)


def _embedding(*head: float) -> tuple[float, ...]:
    return normalise(
        list(head) + [0.0] * (event_store.EMBEDDING_DIMENSIONS - len(head))
    )


STORM, VOTE = _embedding(1.0, 0.1), _embedding(0.0, 0.1, 1.0)


def _doc(doc_id: str, host: str, hours_ago: float = 1.0, title="Storm", **fields):
    return {
        "_id": doc_id,
        "title": title,
        "summary": "<p>The port is closed.</p>",
        "link": f"https://www.{host}/{doc_id}",
        "feed_url": f"https://www.{host}/rss",
        "published": (NOW - timedelta(hours=hours_ago)).isoformat(),
        **fields,
    }


class Couch(FakeDb):
    """Event Issues in a dict, asked for as CouchIssues is."""

    find_fails = False

    def find(self, since: datetime) -> list[dict]:
        if self.find_fails:
            raise RuntimeError("CouchDB is away")
        return self.issues()


@pytest.fixture
def world():
    """Redis, CouchDB and the model as stand-ins; returns what tests poke at."""
    redis, couch, articles = FakeRedis(), Couch(), {}
    embeddings = {"Storm": STORM, "Vote": VOTE}

    def embed(title, summary):
        return embeddings.get(title)

    def by_ids(db_name, ids, raise_on_error=False):
        return [articles[i] for i in ids if i in articles]

    with (
        patch("tasks.event_store.get_redis_client", return_value=redis),
        patch("tasks.event_worker.get_redis_client", return_value=redis),
        patch("tasks.event_worker.embed_article", side_effect=embed) as model,
        patch("tasks.event_worker.fetch_docs_by_ids", side_effect=by_ids),
        patch(
            "tasks.event_worker.query_couchdb",
            side_effect=lambda db, **query: list(articles.values()),
        ) as pages,
        patch("tasks.event_issues.CouchIssues", return_value=couch),
    ):
        world = MagicMock()
        world.redis, world.couch, world.articles = redis, couch, articles
        world.model, world.pages, world.embeddings = model, pages, embeddings
        yield world


def _arrive(world, *docs: dict, now: datetime = NOW) -> bool:
    """The articles are stored in CouchDB, and the feed shows them."""
    for doc in docs:
        world.articles[doc["_id"]] = doc
    return event_worker.group_articles(docs, now)


# --- from article to Issue ----------------------------------------------------


def test_two_publishers_on_one_event_become_an_issue(world) -> None:
    assert _arrive(world, _doc("a", "yle.fi", 3)) is True
    assert world.couch.issues() == []

    assert _arrive(world, _doc("b", "bbc.co.uk", 1)) is True

    (issue,) = world.couch.issues()
    assert "userspace" not in issue
    assert issue["title"] == "Storm"
    publishers = [m["publisher"] for m in issue["event"]["articles"]]
    assert publishers == ["yle.fi", "bbc.co.uk"]
    assert [p["id"] for p in issue["members"]] == [
        "https://www.yle.fi/a",
        "https://www.bbc.co.uk/b",
    ]
    assert event_store.load_waiting() == set()


def test_articles_of_one_batch_are_grouped_together(world) -> None:
    done = _arrive(
        world,
        _doc("a", "yle.fi", 3),
        _doc("b", "bbc.co.uk", 2),
        _doc("x", "hs.fi", 1, title="Vote"),
    )

    assert done is True
    (issue,) = world.couch.issues()
    assert [m["id"] for m in issue["event"]["articles"]] == ["a", "b"]


def test_a_later_article_joins_the_issue(world) -> None:
    _arrive(world, _doc("a", "yle.fi", 3), _doc("b", "bbc.co.uk", 2))

    _arrive(world, _doc("c", "hs.fi", 1))

    (issue,) = world.couch.issues()
    assert [m["id"] for m in issue["event"]["articles"]] == ["a", "b", "c"]


def test_articles_of_one_publisher_are_not_an_event(world) -> None:
    _arrive(world, _doc("a", "yle.fi", 3), _doc("b", "yle.fi", 2))

    assert world.couch.issues() == []


def test_the_stream_cache_is_invalidated_when_an_issue_is_written(world) -> None:
    world.redis.values["articles_default_json"] = "cached"
    _arrive(world, _doc("a", "yle.fi", 3))
    assert "articles_default_json" in world.redis.values  # nothing was written

    _arrive(world, _doc("b", "bbc.co.uk", 2))

    assert "articles_default_json" not in world.redis.values


def test_nothing_is_written_to_an_article(world) -> None:
    a, b = _doc("a", "yle.fi", 3), _doc("b", "bbc.co.uk", 2)
    before = (dict(a), dict(b))

    _arrive(world, a, b)

    assert (world.articles["a"], world.articles["b"]) == before


# --- what is passed over ------------------------------------------------------


def test_an_article_the_feed_shows_again_is_not_grouped_again(world) -> None:
    a, b = _doc("a", "yle.fi", 3), _doc("b", "bbc.co.uk", 2)
    _arrive(world, a, b)
    world.model.reset_mock()
    before = world.couch.issues()

    # The annotation worker wrote to the articles: the feed shows them again.
    assert _arrive(world, {**a, "annotations": {}}, {**b, "annotations": {}}) is True

    world.model.assert_not_called()
    assert world.couch.issues() == before


@pytest.mark.parametrize(
    "change",
    [
        {"_deleted": True},
        {"_id": "_design/search"},
        {"title": None},
        {"link": None},
        {"published": "yesterday"},
        {"published": None},
        {"published": (NOW - event_store.ARTICLE_TTL).isoformat()},  # too old
    ],
)
def test_what_is_not_an_article_to_group_is_passed_over(world, change) -> None:
    done = _arrive(world, {**_doc("a", "yle.fi", 3), **change})

    assert done is True
    world.model.assert_not_called()
    assert world.redis.sorted == {}


def test_a_time_without_an_offset_is_taken_as_utc(world) -> None:
    naive = (NOW - timedelta(hours=3)).replace(tzinfo=None).isoformat()

    _arrive(world, _doc("a", "yle.fi", published=naive), _doc("b", "bbc.co.uk", 2))

    (issue,) = world.couch.issues()
    assert issue["event"]["first_published"] == (NOW - timedelta(hours=3)).isoformat()


def test_an_article_that_cannot_be_embedded_is_left_out(world) -> None:
    done = _arrive(
        world,
        _doc("a", "yle.fi", 3),
        _doc("odd", "hs.fi", 2, title="Unknown to the model"),
    )

    assert done is True
    assert event_store.stored_ids(["a", "odd"]) == {"a"}


# --- trying again -------------------------------------------------------------


def test_without_the_model_the_batch_is_tried_again(world) -> None:
    world.embeddings.clear()

    assert _arrive(world, _doc("a", "yle.fi", 3)) is False
    assert world.redis.sorted == {}


def test_a_model_that_failed_to_load_makes_the_round_wait(world) -> None:
    world.embeddings.clear()
    doc = _doc("a", "yle.fi", 3)
    world.articles[doc["_id"]] = doc

    with (
        patch("tasks.event_worker.model_failed", return_value=True),
        pytest.raises(event_worker.ModelUnavailable),
    ):
        event_worker.group_articles([doc], NOW)
    assert world.redis.sorted == {}


def test_redis_away_is_not_taken_for_the_model_though_it_failed_before(
    world,
) -> None:
    with (
        patch("tasks.event_store.get_redis_client", return_value=None),
        patch("tasks.event_worker.model_failed", return_value=True),
    ):
        assert _arrive(world, _doc("a", "yle.fi", 3)) is False


def test_articles_without_text_are_passed_over_without_the_model(world) -> None:
    """Nothing to embed is nothing to group: no wait, and no call that could
    let the model be tried again."""
    doc = _doc("a", "yle.fi", 3, title="", summary="")

    with patch("tasks.event_worker.model_failed", return_value=True):
        assert _arrive(world, doc) is True
    world.model.assert_not_called()


def test_without_redis_the_batch_is_tried_again(world) -> None:
    with patch("tasks.event_store.get_redis_client", return_value=None):
        assert _arrive(world, _doc("a", "yle.fi", 3)) is False

    world.model.assert_not_called()


def test_while_another_run_holds_the_lock_the_batch_is_tried_again(world) -> None:
    world.redis.held.add("events:lock")

    assert _arrive(world, _doc("a", "yle.fi", 3)) is False
    assert event_store.stored_ids(["a"]) == set()

    world.redis.held.clear()
    assert _arrive(world, _doc("a", "yle.fi", 3)) is True
    assert event_store.stored_ids(["a"]) == {"a"}


def test_articles_whose_grouping_failed_are_grouped_when_tried_again(world) -> None:
    a, b = _doc("a", "yle.fi", 3), _doc("b", "bbc.co.uk", 2)
    world.couch.find_fails = True
    assert _arrive(world, a, b) is False
    assert world.couch.issues() == []
    # Stored, so no longer new; on the list, so not forgotten.
    assert event_store.stored_ids(["a", "b"]) == {"a", "b"}
    assert event_store.load_waiting() == {"a", "b"}

    world.couch.find_fails = False
    assert _arrive(world, a, b) is True  # the same batch, tried again

    (issue,) = world.couch.issues()
    assert [m["id"] for m in issue["event"]["articles"]] == ["a", "b"]
    assert event_store.load_waiting() == set()


def test_articles_of_a_batch_that_was_passed_over_are_grouped_later(world) -> None:
    world.couch.find_fails = True
    _arrive(world, _doc("a", "yle.fi", 3), _doc("b", "bbc.co.uk", 2))

    world.couch.find_fails = False
    _arrive(world, _doc("x", "hs.fi", 1, title="Vote"))  # the feed has moved on

    (issue,) = world.couch.issues()
    assert [m["id"] for m in issue["event"]["articles"]] == ["a", "b"]


class Flaky(FakeRedis):
    """A Redis whose named command fails while the test says so."""

    failing = ""

    def __getattribute__(self, name):
        attribute = object.__getattribute__(self, name)
        if name != object.__getattribute__(self, "failing"):
            return attribute

        def fail(*args, **kwargs):
            raise ConnectionError(f"redis is away at {name}")

        return fail


@pytest.mark.parametrize("command", ["mget", "zrangebyscore", "get", "set"])
def test_a_redis_that_fails_in_the_middle_loses_nothing(world, command) -> None:
    flaky = Flaky()
    with (
        patch("tasks.event_store.get_redis_client", return_value=flaky),
        patch("tasks.event_worker.get_redis_client", return_value=flaky),
    ):
        _arrive(world, _doc("a", "yle.fi", 3))  # weights fitted, one article in
        b = _doc("b", "bbc.co.uk", 2)
        flaky.failing = command

        assert _arrive(world, b) is False
        assert world.couch.issues() == []  # no Issue from a half-read window

        flaky.failing = ""
        assert _arrive(world, b) is True

    (issue,) = world.couch.issues()
    assert [m["id"] for m in issue["event"]["articles"]] == ["a", "b"]


def test_a_waiting_list_that_cannot_be_read_is_not_written_over(world) -> None:
    event_store.save_waiting(["earlier"])
    flaky = Flaky()
    flaky.values, flaky.ttl, flaky.sorted = (
        world.redis.values,
        world.redis.ttl,
        world.redis.sorted,
    )
    flaky.failing = "get"

    with patch("tasks.event_store.get_redis_client", return_value=flaky):
        # Weights cannot be read either, so they are fitted; then the list fails.
        assert _arrive(world, _doc("a", "yle.fi", 3)) is False

    assert event_store.load_waiting() == {"earlier"}


def test_the_list_that_stays_when_it_cannot_be_shortened_is_the_longer_one(
    world,
) -> None:
    saves = []
    real = event_store.save_waiting

    def save(ids):
        saves.append(set(ids))
        return real(ids) if len(saves) == 1 else False

    with patch("tasks.event_store.save_waiting", side_effect=save):
        done = _arrive(world, _doc("a", "yle.fi", 3), _doc("b", "bbc.co.uk", 2))

    assert done is True
    assert saves == [{"a", "b"}, set()]
    assert len(world.couch.issues()) == 1
    assert event_store.load_waiting() == {"a", "b"}  # grouped once more, no harm

    _arrive(world, _doc("x", "hs.fi", 1, title="Vote"))
    assert len(world.couch.issues()) == 1
    assert event_store.load_waiting() == set()


def test_a_group_whose_issue_could_not_be_written_waits(world) -> None:
    world.couch.fail = {"create"}
    _arrive(world, _doc("a", "yle.fi", 3), _doc("b", "bbc.co.uk", 2))
    assert event_store.load_waiting() == {"a", "b"}

    world.couch.fail = set()
    _arrive(world, _doc("x", "hs.fi", 1, title="Vote"))

    assert len(world.couch.issues()) == 1
    assert event_store.load_waiting() == set()


# --- word weights -------------------------------------------------------------


def test_weights_are_fitted_once_and_then_read_from_the_store(world) -> None:
    _arrive(world, _doc("a", "yle.fi", 3))
    _arrive(world, _doc("b", "bbc.co.uk", 2))

    assert world.pages.call_count == 1
    weights, fitted_at = event_store.load_weights()
    assert fitted_at == NOW
    assert weights.document_count == 1  # "a" was the only article then
    assert "a" in world.articles


def test_weights_from_many_articles_are_kept_for_a_day(world) -> None:
    many = WordWeights(event_worker.WEIGHTS_FEW_ARTICLES, {"storm": 3})
    event_store.save_weights(many, NOW)
    almost = NOW + event_worker.WEIGHTS_MAX_AGE - timedelta(minutes=1)

    kept = event_worker.current_weights(almost)
    world.articles["a"] = _doc("a", "yle.fi", 3)
    fitted = event_worker.current_weights(almost + timedelta(minutes=2))

    assert kept.document_count == event_worker.WEIGHTS_FEW_ARTICLES
    assert fitted.document_count == 1
    assert world.pages.call_count == 1


def test_weights_from_few_articles_are_fitted_again_within_the_hour(world) -> None:
    _arrive(world, _doc("a", "yle.fi", 3))  # fitted from one article
    soon = NOW + event_worker.WEIGHTS_MAX_AGE_WHEN_FEW + timedelta(minutes=1)

    _arrive(world, _doc("b", "bbc.co.uk", -1), now=soon)

    assert world.pages.call_count == 2
    assert event_store.load_weights()[0].document_count == 2


def test_weights_are_fitted_again_when_a_day_old(world) -> None:
    _arrive(world, _doc("a", "yle.fi", 3))
    later = NOW + event_worker.WEIGHTS_MAX_AGE + timedelta(minutes=1)

    _arrive(world, _doc("b", "bbc.co.uk", -25), now=later)

    assert world.pages.call_count == 2
    assert event_store.load_weights()[0].document_count == 2


def test_weights_are_fitted_from_a_bounded_read_of_the_search_index(world) -> None:
    _arrive(world, _doc("a", "yle.fi", 3))

    (call,) = world.pages.call_args_list
    assert call.args == ("articles",)
    query = call.kwargs
    since = (NOW - event_worker.WEIGHTS_CORPUS_AGE).isoformat()
    assert query["selector"] == {"published": {"$gte": since}}
    assert query["fields"] == ["title", "summary"]  # both are in the index
    assert query["use_index"] == "idx_search_text"
    assert query["limit"] == event_worker.WEIGHTS_CORPUS_ARTICLES
    assert query["raise_on_error"] is True


def test_a_failed_read_gives_no_new_weights(world) -> None:
    world.pages.side_effect = RuntimeError("CouchDB is away")

    assert event_worker.fit_weights(NOW) is None


def test_old_weights_are_used_when_a_new_fit_cannot_be_made(world) -> None:
    old = WordWeights.fit(["storm closes port"])
    event_store.save_weights(old, NOW - timedelta(days=3))
    world.pages.side_effect = lambda db, **query: []

    weights = event_worker.current_weights(NOW)

    assert weights.to_dict() == old.to_dict()


def test_without_any_weights_the_batch_is_tried_again(world) -> None:
    world.pages.side_effect = lambda db, **query: []

    assert event_worker.group_articles([_doc("a", "yle.fi", 3)], NOW) is False


# --- the thread ---------------------------------------------------------------


def _feed(results: list, last_seq: str = "7-x") -> MagicMock:
    response = MagicMock(status_code=200)
    response.json.return_value = {"results": results, "last_seq": last_seq}
    return response


def test_the_worker_makes_sure_the_issues_database_is_there(monkeypatch) -> None:
    monkeypatch.setenv("EVENT_EMBEDDING_ENABLED", "true")
    worker = event_worker.EventGroupWorker()

    def one_round() -> None:
        worker.running = False

    with (
        patch("tasks.event_worker.ensure_db") as ensure,
        patch.object(worker, "_load_seq", return_value="5-x"),
        patch.object(worker, "process_changes", side_effect=one_round) as rounds,
    ):
        worker.run()

    ensure.assert_called_once_with("issues")
    rounds.assert_called_once()
    assert worker.last_seq == "5-x"


def test_the_worker_ends_at_once_when_event_groups_are_off(monkeypatch) -> None:
    monkeypatch.delenv("EVENT_EMBEDDING_ENABLED", raising=False)
    worker = event_worker.EventGroupWorker()

    with (
        patch("tasks.event_worker.requests") as http,
        patch("tasks.event_worker.event_store.drop_old_windows") as drop,
    ):
        worker.run()

    http.get.assert_not_called()
    drop.assert_called_once()  # the old windows go even with event groups off


def test_a_round_groups_the_changes_and_moves_on() -> None:
    worker = event_worker.EventGroupWorker()
    docs = [{"_id": "a"}, {"_id": "b"}]
    changes = [{"doc": docs[0]}, {"id": "gone"}, {"doc": docs[1]}]

    with (
        patch("tasks.event_worker.requests.get", return_value=_feed(changes)) as get,
        patch.object(worker, "_save_seq") as save,
        patch("tasks.event_worker.group_articles", return_value=True) as group,
    ):
        worker.process_changes()

    assert get.call_args.kwargs["params"]["since"] == "now"
    assert get.call_args.kwargs["params"]["limit"] == event_worker.BATCH
    group.assert_called_once_with(docs)
    assert worker.last_seq == "7-x"
    save.assert_called_once_with("7-x")


def test_the_place_in_the_feed_is_saved_over_the_one_before() -> None:
    worker = event_worker.EventGroupWorker()
    stored = MagicMock(status_code=200)
    stored.json.return_value = {"_rev": "1-a", "value": "3-x"}

    with (
        patch("tasks.event_worker.requests.get", return_value=stored),
        patch("tasks.event_worker.requests.put") as put,
    ):
        put.return_value.status_code = 201
        worker._save_seq("7-x")

    assert put.call_args.kwargs["json"] == {
        "_id": event_worker.SEQ_DOC,
        "_rev": "1-a",
        "value": "7-x",
    }


def test_a_round_that_could_not_be_completed_is_made_again() -> None:
    worker = event_worker.EventGroupWorker()

    with (
        patch("tasks.event_worker.requests.get", return_value=_feed([{"doc": {}}])),
        patch("tasks.event_worker.requests.put") as put,
        patch("tasks.event_worker.group_articles", return_value=False),
        patch("tasks.event_worker.time.sleep") as sleep,
    ):
        worker.process_changes()

    assert worker.last_seq == "now"
    put.assert_not_called()
    sleep.assert_called_once_with(event_worker.RETRY_SECONDS)


def test_a_batch_that_never_completes_is_passed_over_in_the_end() -> None:
    worker = event_worker.EventGroupWorker()

    with (
        patch("tasks.event_worker.requests.get", return_value=_feed([{"doc": {}}])),
        patch.object(worker, "_save_seq"),
        patch("tasks.event_worker.group_articles", side_effect=RuntimeError("bug")),
        patch("tasks.event_worker.time.sleep"),
    ):
        for _ in range(event_worker.MAX_ATTEMPTS - 1):
            worker.process_changes()
        stuck = worker.last_seq
        worker.process_changes()

    assert stuck == "now"
    assert worker.last_seq == "7-x"
    assert worker.attempts == 0


def test_a_batch_waits_for_as_long_as_the_model_cannot_be_loaded() -> None:
    """Without the model no batch can be grouped; passing one over loses it."""
    worker = event_worker.EventGroupWorker()

    with (
        patch("tasks.event_worker.requests.get", return_value=_feed([{"doc": {}}])),
        patch.object(worker, "_save_seq") as save,
        patch(
            "tasks.event_worker.group_articles",
            side_effect=event_worker.ModelUnavailable("1 article(s)"),
        ),
        patch("tasks.event_worker.time.sleep") as sleep,
    ):
        for _ in range(event_worker.MAX_ATTEMPTS * 3):
            worker.process_changes()
        waiting = (worker.last_seq, worker.attempts)
        with patch("tasks.event_worker.group_articles", return_value=True):
            worker.process_changes()

    assert waiting == ("now", 0)
    sleep.assert_called_with(event_worker.RETRY_SECONDS)
    assert worker.last_seq == "7-x"
    save.assert_called_once_with("7-x")


def test_another_failure_is_passed_over_though_the_model_failed_before() -> None:
    """The model's failed state lasts; it must not keep a batch that failed
    for another reason (Redis away, say) from being passed over."""
    worker = event_worker.EventGroupWorker()

    with (
        patch("tasks.event_worker.requests.get", return_value=_feed([{"doc": {}}])),
        patch.object(worker, "_save_seq") as save,
        patch("tasks.event_worker.group_articles", return_value=False),
        patch("tasks.event_worker.model_failed", return_value=True),
        patch("tasks.event_worker.time.sleep"),
    ):
        for _ in range(event_worker.MAX_ATTEMPTS):
            worker.process_changes()

    save.assert_called_once_with("7-x")


def test_a_feed_that_fails_is_asked_again_later() -> None:
    worker = event_worker.EventGroupWorker()
    import requests as real

    with (
        patch(
            "tasks.event_worker.requests.get",
            side_effect=real.exceptions.ConnectionError("away"),
        ),
        patch("tasks.event_worker.group_articles") as group,
        patch("tasks.event_worker.time.sleep") as sleep,
    ):
        worker.process_changes()

    group.assert_not_called()
    sleep.assert_called_once()
    assert worker.last_seq == "now"


def test_the_place_in_the_feed_is_remembered_over_a_restart() -> None:
    worker = event_worker.EventGroupWorker()
    stored = MagicMock(status_code=200)
    stored.json.return_value = {"_rev": "1-a", "value": "42-y"}
    missing = MagicMock(status_code=404)

    with patch("tasks.event_worker.requests.get", return_value=stored):
        remembered = worker._load_seq()
    with patch("tasks.event_worker.requests.get", return_value=missing):
        first_time = worker._load_seq()

    assert (remembered, first_time) == ("42-y", "now")


def test_a_place_that_cannot_be_read_is_asked_for_again() -> None:
    """Only a missing document is the first time: starting from "now" after
    a failed read would pass over what arrived while the worker was away."""
    import requests as real

    worker = event_worker.EventGroupWorker()
    stored = MagicMock(status_code=200)
    stored.json.return_value = {"_rev": "1-a", "value": "42-y"}
    answers = [
        MagicMock(status_code=503),
        real.exceptions.ConnectionError("away"),
        stored,
    ]

    with (
        patch("tasks.event_worker.requests.get", side_effect=answers) as get,
        patch("tasks.event_worker.time.sleep") as sleep,
    ):
        place = worker._load_seq()

    assert place == "42-y"
    assert get.call_count == 3
    assert sleep.call_count == 2


@pytest.mark.parametrize(
    "body",
    [None, [], "7-x", {}, {"value": None}, {"value": ""}, {"value": True}],
    ids=["null", "array", "string", "no-value", "value-null", "empty", "bool"],
)
def test_a_saved_place_that_holds_no_place_is_asked_for_again(body) -> None:
    """A document that is there but holds no place is not the first time
    either, and must not end the worker or reach the feed as `since`."""
    worker = event_worker.EventGroupWorker()
    broken = MagicMock(status_code=200)
    broken.json.return_value = body
    stored = MagicMock(status_code=200)
    stored.json.return_value = {"_rev": "1-a", "value": "42-y"}

    with (
        patch("tasks.event_worker.requests.get", side_effect=[broken, stored]),
        patch("tasks.event_worker.time.sleep") as sleep,
    ):
        place = worker._load_seq()

    assert place == "42-y"
    sleep.assert_called_once_with(event_worker.SEQ_RETRY_SECONDS)


def test_a_numeric_place_of_an_older_couchdb_is_kept() -> None:
    worker = event_worker.EventGroupWorker()
    stored = MagicMock(status_code=200)
    stored.json.return_value = {"_rev": "1-a", "value": 42}

    with patch("tasks.event_worker.requests.get", return_value=stored):
        assert worker._load_seq() == "42"


def test_a_worker_that_is_stopped_stops_asking_for_the_place() -> None:
    worker = event_worker.EventGroupWorker()

    def stop(_seconds: float) -> None:
        worker.running = False

    with (
        patch(
            "tasks.event_worker.requests.get", return_value=MagicMock(status_code=503)
        ) as get,
        patch("tasks.event_worker.time.sleep", side_effect=stop),
    ):
        worker._load_seq()

    get.assert_called_once()


def test_the_issue_module_is_the_one_the_worker_writes_through() -> None:
    assert event_issues.ORIGIN == "event_group"


# --- the languages of the articles (#469) -------------------------------------


def test_the_issue_lists_the_languages_of_the_article_documents(world) -> None:
    _arrive(
        world,
        _doc("a", "yle.fi", 3, language="fi"),
        _doc("b", "bbc.co.uk", 2, language="en"),
        _doc("c", "hs.fi", 1, language="FI"),
    )

    (issue,) = world.couch.issues()
    assert issue["event"]["languages"] == ["en", "fi"]


def test_a_language_that_could_not_be_told_is_not_listed(world) -> None:
    _arrive(
        world,
        _doc("a", "yle.fi", 3, language="xx"),
        _doc("b", "bbc.co.uk", 2),
        _doc("c", "hs.fi", 1, language="fi"),
    )

    (issue,) = world.couch.issues()
    assert issue["event"]["languages"] == ["fi"]


def test_a_failure_of_the_trend_linking_is_not_the_groupings() -> None:
    with patch.object(
        event_worker.trend_issues, "run", side_effect=RuntimeError("couch")
    ) as run:
        event_worker._link_trends(datetime(2026, 12, 26, tzinfo=timezone.utc))

    run.assert_called_once()
