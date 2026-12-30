"""One share of an Issue at a time (#506), for the route
``POST /api/issues/<id>/share`` and the MCP tool ``publish_to_bluesky``.

The check of ``social_posts.bluesky`` and the record of the post are seconds
apart; two shares that overlapped both posted. A share now claims the Issue
with a write that only one of them can make. CouchDB is a store in memory
that refuses a write with a stale ``_rev``, as CouchDB does; the model's
provider and Bluesky are mocked.
"""

import os
import threading
import time
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

os.environ.setdefault("ADMIN_PASSWORD", "test_password")
os.environ.setdefault(
    "JWT_SECRET_KEY", "super_secret_test_key_that_is_at_least_32_chars_long"
)

import pytest  # noqa: E402
from atproto import exceptions as bluesky_errors  # noqa: E402
from flask import g  # noqa: E402

from api import bluesky_ops  # noqa: E402
from api.bluesky_ops import (  # noqa: E402
    SHARE_CLAIM_MINUTES,
    SHARE_PENDING,
    claim_issue_share,
    issue_share_state,
    post_was_refused,
    record_issue_share,
    release_issue_share,
    renew_issue_share,
)
from mcp_service import main  # noqa: E402,F401  (imports the tool modules)
from mcp_service.core import mcp  # noqa: E402
from mcp_service.local_client import InProcessMCPClient  # noqa: E402
from mcp_service.tools import social_export  # noqa: E402

URI = "at://did:plc:xyz/app.bsky.feed.post/3knew"
EARLIER = "at://did:plc:xyz/app.bsky.feed.post/3kold"
WRITTEN = "A storm hits the coast tonight."
REVIEWED = "A storm hits the coast. Reviewed."


class Store:
    """The ``issues`` database: one Issue, written only at its current rev."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.doc: dict | None = {
            "_id": "i1",
            "_rev": "1-a",
            "title": "Storm",
            "description": "A storm hits the coast.",
            "members": [],
        }
        self.put_answer: str | None = None

    def fetch(self, db_name: str, doc_id: str) -> dict | None:
        with self.lock:
            return dict(self.doc) if self.doc else None

    def _write(self, doc: dict) -> str:
        number = int(self.doc["_rev"].split("-")[0]) + 1
        self.doc = {**doc, "_rev": f"{number}-a"}
        return self.doc["_rev"]

    def put_if_current(self, db_name: str, doc: dict) -> tuple[str, str | None]:
        with self.lock:
            if self.put_answer:
                return self.put_answer, None
            if self.doc is None or doc.get("_rev") != self.doc["_rev"]:
                return "conflict", None
            return "ok", self._write(doc)

    def update_safe(self, db_name: str, doc_id: str, updates: dict) -> bool:
        with self.lock:
            self._write({**self.doc, **updates})
            return True

    def touch(self) -> None:
        """A write by something else, such as the grouping."""
        with self.lock:
            self._write(dict(self.doc))

    def age_claim(self, minutes: float) -> None:
        with self.lock:
            at = datetime.now(timezone.utc) - timedelta(minutes=minutes)
            self.doc["social_posts"][SHARE_PENDING]["at"] = at.isoformat()

    @property
    def posts(self) -> dict:
        return (self.doc or {}).get("social_posts") or {}


def _answer(content: str) -> MagicMock:
    response = MagicMock()
    response.choices = [MagicMock(message=MagicMock(content=content))]
    return response


def _as_admin():
    g.user_id = "admin-1"
    g.user_role = "admin"
    return True, ""


@pytest.fixture(autouse=True)
def no_rate_limit():
    from api.extensions import limiter

    before = limiter.enabled
    limiter.enabled = False
    yield
    limiter.enabled = before


@pytest.fixture
def store(monkeypatch) -> Store:
    store = Store()
    monkeypatch.setattr(bluesky_ops, "put_couchdb_doc_if_current", store.put_if_current)
    monkeypatch.setattr(bluesky_ops, "fetch_from_couchdb", store.fetch)
    return store


@pytest.fixture
def world(monkeypatch, store):
    """Both paths on the one store; ``world.post`` is Bluesky, for both."""
    monkeypatch.setenv("BLUESKY_HANDLE", "moirai.bsky.social")
    monkeypatch.setenv("BLUESKY_APP_PASSWORD", "app-pass")
    provider = MagicMock()
    provider.create_chat_completion.return_value = _answer(WRITTEN)
    post = MagicMock(return_value=URI)
    llm = {"provider": "ollama"}
    with (
        patch("api.llm.factory.LLMProviderFactory.get_provider", return_value=provider),
        patch("api.auth.verify_request_auth", side_effect=_as_admin),
        patch("api.routes.fetch_from_couchdb", side_effect=store.fetch),
        patch("api.routes.articles_of_issue", return_value=[]),
        patch("api.routes.resolve_llm_config", return_value=llm),
        patch("api.routes.post_to_bluesky", post),
        patch.object(social_export, "fetch_from_couchdb", side_effect=store.fetch),
        patch.object(social_export, "articles_of_issue", return_value=[]),
        patch.object(social_export, "resolve_llm_config", return_value=llm),
        patch.object(social_export, "post_to_bluesky", post),
    ):
        store.provider = provider
        store.post = post
        yield store


def _share(text: str | None = None, repost_of: str | None = None, **extra):
    from main import app

    body = {"platform": "bluesky", **extra}
    if repost_of is not None:
        body["repost_of"] = repost_of
    if text is not None:
        body["text"] = text
    return app.test_client().post("/api/issues/i1/share", json=body)


def _preview(**body):
    from main import app

    return app.test_client().post(
        "/api/issues/i1/share/preview", json={"platform": "bluesky", **body}
    )


def _publish() -> dict:
    return InProcessMCPClient(mcp).call_tool("publish_to_bluesky", issue_id="i1")


def _together(*calls):
    """Run the calls at once and return what each answered, in order."""
    answers: list = [None] * len(calls)
    start = threading.Barrier(len(calls))

    def run(index: int, call) -> None:
        start.wait()
        answers[index] = call()

    threads = [
        threading.Thread(target=run, args=(index, call))
        for index, call in enumerate(calls)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)
    return answers


def _slow_model(world: Store, seconds: float = 0.5) -> None:
    def write(*args, **kwargs):
        time.sleep(seconds)
        return _answer(WRITTEN)

    world.provider.create_chat_completion.side_effect = write


# --- Where an Issue stands ---


def _claimed(minutes_ago: float) -> dict:
    at = datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)
    return {"social_posts": {SHARE_PENDING: {"at": at.isoformat()}}}


@pytest.mark.parametrize(
    "issue, expected",
    [
        ({}, "free"),
        ({"social_posts": "x"}, "free"),
        ({"social_posts": {"mastodon": "m"}}, "free"),
        ({"social_posts": {"bluesky": EARLIER}}, "shared"),
        # The post is what counts, whatever claim is left beside it.
        (
            {"social_posts": {"bluesky": EARLIER, **_claimed(1)["social_posts"]}},
            "shared",
        ),
        (_claimed(0), "in_progress"),
        (_claimed(SHARE_CLAIM_MINUTES - 1), "in_progress"),
        (_claimed(SHARE_CLAIM_MINUTES + 1), "unfinished"),
        ({"social_posts": {SHARE_PENDING: {"at": "soon"}}}, "unfinished"),
        ({"social_posts": {SHARE_PENDING: {}}}, "unfinished"),
    ],
)
def test_where_an_issue_stands(issue: dict, expected: str) -> None:
    assert issue_share_state(issue) == expected


@pytest.mark.parametrize(
    "limit, minutes",
    [(None, 10), ("300", 10), ("60", 10), ("600", 20), ("0", 10), ("x", 10)],
)
def test_the_claim_outlasts_the_longest_request(monkeypatch, limit, minutes) -> None:
    monkeypatch.delenv("GUNICORN_TIMEOUT", raising=False)
    if limit is not None:
        monkeypatch.setenv("GUNICORN_TIMEOUT", limit)

    assert bluesky_ops._share_claim_minutes() == minutes


# --- The claim ---


def test_a_claim_marks_the_issue_and_keeps_its_other_posts(store) -> None:
    store.doc["social_posts"] = {"mastodon": "m"}

    claim = claim_issue_share(store.fetch("issues", "i1"), take_over=False)

    assert claim.state == "claimed"
    assert store.posts["mastodon"] == "m"
    assert issue_share_state(store.doc) == "in_progress"
    assert claim.doc["_rev"] == store.doc["_rev"]


def test_a_second_claim_finds_the_first(store) -> None:
    read = store.fetch("issues", "i1")
    first = claim_issue_share(dict(read), take_over=True)
    # Read before the first claim was written: the stale _rev is refused.
    second = claim_issue_share(dict(read), take_over=True)

    assert (first.state, second.state) == ("claimed", "in_progress")


def test_a_write_by_something_else_does_not_refuse_the_claim(store) -> None:
    read = store.fetch("issues", "i1")
    store.touch()

    assert claim_issue_share(read, take_over=False).state == "claimed"


def test_a_claim_on_an_issue_shared_meanwhile_names_its_post(store) -> None:
    read = store.fetch("issues", "i1")
    store.update_safe("issues", "i1", {"social_posts": {"bluesky": EARLIER}})

    claim = claim_issue_share(read, take_over=True)

    assert claim.state == "shared"
    assert claim.issue["social_posts"]["bluesky"] == EARLIER


def test_a_claim_that_cannot_be_written_is_not_a_claim(store) -> None:
    store.put_answer = "failed"

    assert claim_issue_share(store.fetch("issues", "i1"), False).state == "failed"


def test_an_issue_deleted_meanwhile_is_missing(store) -> None:
    read = store.fetch("issues", "i1")
    store.touch()
    current, store.doc = store.doc, None

    assert claim_issue_share(read, False).state == "missing"
    assert current


def test_an_unfinished_share_is_taken_over_only_on_purpose(store) -> None:
    claim_issue_share(store.fetch("issues", "i1"), take_over=False)
    store.age_claim(SHARE_CLAIM_MINUTES + 1)

    unseen = claim_issue_share(store.fetch("issues", "i1"), take_over=False)
    reviewed = claim_issue_share(store.fetch("issues", "i1"), take_over=True)

    assert (unseen.state, reviewed.state) == ("unfinished", "claimed")
    assert issue_share_state(store.doc) == "in_progress"


def test_a_released_claim_frees_the_issue_and_keeps_later_writes(store) -> None:
    store.doc["social_posts"] = {"mastodon": "m"}
    claim = claim_issue_share(store.fetch("issues", "i1"), take_over=False)
    store.update_safe("issues", "i1", {"title": "Storm at sea"})

    release_issue_share(claim)

    assert store.posts == {"mastodon": "m"}
    assert store.doc["title"] == "Storm at sea"
    assert issue_share_state(store.doc) == "free"


@pytest.mark.parametrize(
    "error, refused",
    [
        (bluesky_errors.UnauthorizedError(), True),
        (bluesky_errors.BadRequestError(), True),
        (bluesky_errors.RateLimitExceededError(), True),
        (bluesky_errors.NetworkError(), False),
        (bluesky_errors.InvokeTimeoutError(), False),
        (bluesky_errors.RequestException(), False),
        (RuntimeError("boom"), False),
    ],
)
def test_only_a_refusal_says_the_post_is_not_out(error, refused) -> None:
    assert post_was_refused(error) is refused


# --- Two shares at once ---


def test_two_calls_of_the_tool_at_once_post_once(world) -> None:
    _slow_model(world)

    answers = _together(_publish, _publish)

    assert world.post.call_count == 1
    assert sorted(answer["status"] for answer in answers) == ["error", "success"]
    refused = next(answer for answer in answers if answer["status"] == "error")
    assert refused["data"]["reason"] == "in_progress"
    assert "right now" in refused["message"]
    assert world.posts == {"bluesky": URI}


def test_two_calls_of_the_route_at_once_post_once(world) -> None:
    _slow_model(world)

    answers = _together(_share, _share)

    assert world.post.call_count == 1
    assert sorted(answer.status_code for answer in answers) == [200, 409]
    refused = next(answer for answer in answers if answer.status_code == 409)
    assert refused.get_json()["reason"] == "in_progress"
    assert "url" not in refused.get_json()
    assert world.posts == {"bluesky": URI}


def test_the_tool_and_the_route_at_once_post_once(world) -> None:
    _slow_model(world)

    _together(_publish, lambda: _share(REVIEWED), _share, _publish)

    assert world.post.call_count == 1
    assert world.posts == {"bluesky": URI}


def test_a_share_after_the_other_ended_names_its_post(world) -> None:
    assert _share().status_code == 200

    second = _share()

    assert second.status_code == 409
    assert second.get_json()["reason"] == "shared"
    assert second.get_json()["uri"] == URI
    assert world.post.call_count == 1


def test_the_preview_is_refused_while_a_share_is_under_way(world) -> None:
    claim_issue_share(world.fetch("issues", "i1"), take_over=True)

    res = _preview()

    assert res.status_code == 409
    assert res.get_json()["reason"] == "in_progress"
    world.provider.create_chat_completion.assert_not_called()


# --- A share slower than its claim (the request limit can be raised) ---


def _taken_over(store: Store) -> None:
    """The claim grows old and a reviewed share takes the Issue over."""
    store.age_claim(SHARE_CLAIM_MINUTES + 1)
    assert claim_issue_share(store.fetch("issues", "i1"), True).state == "claimed"


@pytest.mark.parametrize("call", [_share, _publish])
def test_a_share_that_was_taken_over_does_not_post(world, call) -> None:
    def write(*args, **kwargs):
        _taken_over(world)
        return _answer(WRITTEN)

    world.provider.create_chat_completion.side_effect = write
    answer = call()

    world.post.assert_not_called()
    if call is _share:
        assert answer.status_code == 409
        assert answer.get_json()["reason"] == "in_progress"
    else:
        assert answer["data"]["reason"] == "in_progress"
    # The other share's claim is still there.
    assert issue_share_state(world.doc) == "in_progress"


def test_a_slow_share_that_nobody_took_over_posts(world) -> None:
    def write(*args, **kwargs):
        world.age_claim(SHARE_CLAIM_MINUTES + 1)
        return _answer(WRITTEN)

    def post(*args, **kwargs):
        # Renewed: nobody can take the Issue over while the post goes out.
        assert issue_share_state(world.doc) == "in_progress"
        return URI

    world.provider.create_chat_completion.side_effect = write
    world.post.side_effect = post

    assert _share().status_code == 200
    assert world.posts == {"bluesky": URI}


def test_a_late_share_leaves_the_claim_of_another(store) -> None:
    late = claim_issue_share(store.fetch("issues", "i1"), take_over=False)
    _taken_over(store)
    held = store.posts[SHARE_PENDING]

    release_issue_share(late)
    assert record_issue_share(late, URI) is False

    assert store.posts == {SHARE_PENDING: held}


def test_a_late_share_does_not_overwrite_the_post_of_another(store) -> None:
    late = claim_issue_share(store.fetch("issues", "i1"), take_over=False)
    store.age_claim(SHARE_CLAIM_MINUTES + 1)
    other = claim_issue_share(store.fetch("issues", "i1"), take_over=True)
    assert record_issue_share(other, EARLIER) is True

    assert record_issue_share(late, URI) is False
    assert renew_issue_share(late).state == "shared"
    assert store.posts == {"bluesky": EARLIER}


def test_the_record_keeps_what_was_written_during_the_share(store) -> None:
    claim = claim_issue_share(store.fetch("issues", "i1"), take_over=False)
    store.update_safe("issues", "i1", {"title": "Storm at sea"})

    assert record_issue_share(claim, URI) is True
    assert store.doc["title"] == "Storm at sea"
    assert store.posts == {"bluesky": URI}


def test_a_claim_that_cannot_be_renewed_posts_nothing(world) -> None:
    def write(*args, **kwargs):
        world.put_answer = "failed"
        return _answer(WRITTEN)

    world.provider.create_chat_completion.side_effect = write

    assert _share().status_code == 503
    world.post.assert_not_called()


# --- A share that ends without a post gives the Issue back ---


def test_when_the_model_fails_the_issue_can_be_shared_at_once(world) -> None:
    world.provider.create_chat_completion.side_effect = RuntimeError("down")
    assert _share().status_code == 502
    assert _publish()["status"] == "error"
    assert world.posts == {}

    world.provider.create_chat_completion.side_effect = None
    assert _share().status_code == 200
    assert world.post.call_count == 1


@pytest.mark.parametrize("call", [_share, _publish])
def test_when_bluesky_refuses_the_issue_can_be_shared_at_once(world, call) -> None:
    # A wrong app password, say: nothing was posted, and the next try must
    # not wait for the claim to grow old.
    world.post.side_effect = bluesky_errors.UnauthorizedError()
    call()
    assert world.posts == {}

    world.post.side_effect = None
    assert _share().status_code == 200


# --- A share whose post may be out keeps the Issue ---


@pytest.mark.parametrize("call", [_share, _publish])
def test_a_post_that_may_be_out_is_not_repeated_unseen(world, call) -> None:
    world.post.side_effect = bluesky_errors.InvokeTimeoutError()
    call()
    world.post.side_effect = None
    world.post.reset_mock()

    # At once: the share still reads as under way.
    assert _share().status_code == 409
    assert _publish()["data"]["reason"] == "in_progress"

    # Later: it did not finish, and its post may be out.
    world.age_claim(SHARE_CLAIM_MINUTES + 1)
    unseen = _share()
    tool = _publish()

    assert unseen.status_code == 409
    assert unseen.get_json()["reason"] == "unfinished"
    assert "Check the account" in unseen.get_json()["error"]
    assert tool["status"] == "error"
    assert tool["data"]["reason"] == "unfinished"
    world.post.assert_not_called()


def test_a_post_that_could_not_be_recorded_is_not_repeated_unseen(world) -> None:
    with patch("api.routes.record_issue_share", return_value=False):
        first = _share()
    assert first.status_code == 200
    assert "Do not post it again" in first.get_json()["warning"]
    world.age_claim(SHARE_CLAIM_MINUTES + 1)

    assert _share().status_code == 409
    assert _publish()["status"] == "error"
    assert world.post.call_count == 1


def test_a_reader_is_warned_and_may_share_an_unfinished_issue(world) -> None:
    # A share that crashed must not keep the Issue forever: a person who
    # has looked at the account posts a reviewed text.
    world.post.side_effect = bluesky_errors.NetworkError()
    _share()
    world.post.side_effect = None
    world.post.reset_mock()
    world.age_claim(SHARE_CLAIM_MINUTES + 1)

    preview = _preview()
    assert preview.status_code == 200
    assert preview.get_json()["unfinished"] is True
    assert "may have been published" in preview.get_json()["warning"]

    # A text alone does not say that its reader was told (one brought from
    # the conversation has had no preview).
    untold = _share(REVIEWED)
    assert (untold.status_code, untold.get_json()["reason"]) == (409, "unfinished")
    assert "Check the account before you post" in untold.get_json()["error"]
    assert _share(after_unfinished=True).status_code == 400
    world.post.assert_not_called()

    shared = _share(REVIEWED, after_unfinished=True)
    assert shared.status_code == 200
    world.post.assert_called_once()
    assert world.posts == {"bluesky": URI}


def test_a_preview_of_a_free_issue_has_no_warning(world) -> None:
    body = _preview().get_json()

    assert "warning" not in body
    assert "unfinished" not in body
    # A preview posts nothing and claims nothing.
    assert world.posts == {}


def test_a_claim_that_cannot_be_written_posts_nothing(world) -> None:
    world.put_answer = "failed"

    assert _share(REVIEWED).status_code == 503
    assert _publish()["status"] == "error"
    world.post.assert_not_called()


# --- A deliberate second post (#494) ---


def test_a_repost_is_made_and_both_posts_are_kept(world) -> None:
    world.doc["social_posts"] = {"bluesky": EARLIER, "mastodon": "m"}

    res = _share("Once more", repost_of=EARLIER)

    assert res.status_code == 200
    assert world.post.call_args.args[2] == "Once more"
    assert world.posts == {
        "bluesky": URI,
        "bluesky_earlier": [EARLIER],
        "mastodon": "m",
    }


def test_the_earlier_posts_are_kept_oldest_first(world) -> None:
    world.doc["social_posts"] = {"bluesky": EARLIER, "bluesky_earlier": ["at://0"]}

    assert _share("Third", repost_of=EARLIER).status_code == 200
    assert world.posts["bluesky_earlier"] == ["at://0", EARLIER]


def test_the_same_repost_sent_twice_posts_once(world) -> None:
    world.doc["social_posts"] = {"bluesky": EARLIER}

    first = _share("Again", repost_of=EARLIER)
    second = _share("Again", repost_of=EARLIER)

    assert (first.status_code, second.status_code) == (200, 409)
    assert second.get_json()["reason"] == "shared"
    assert second.get_json()["uri"] == URI
    world.post.assert_called_once()


def test_two_reposts_at_once_post_once(world) -> None:
    world.doc["social_posts"] = {"bluesky": EARLIER}

    def post(*args, **kwargs):
        time.sleep(0.3)
        return URI

    world.post.side_effect = post
    answers = _together(
        lambda: _share("One", repost_of=EARLIER),
        lambda: _share("Two", repost_of=EARLIER),
    )

    assert sorted(res.status_code for res in answers) == [200, 409]
    world.post.assert_called_once()
    assert world.posts == {"bluesky": URI, "bluesky_earlier": [EARLIER]}


def test_a_repost_without_a_reviewed_text_is_refused(world) -> None:
    world.doc["social_posts"] = {"bluesky": EARLIER}

    assert _share(repost_of=EARLIER).status_code == 400
    world.post.assert_not_called()


def test_a_repost_that_names_another_post_is_refused(world) -> None:
    world.doc["social_posts"] = {"bluesky": EARLIER}

    res = _share("Again", repost_of="at://did:plc:xyz/app.bsky.feed.post/other")

    assert (res.status_code, res.get_json()["uri"]) == (409, EARLIER)
    world.post.assert_not_called()


def test_a_repost_of_an_issue_that_was_never_shared_is_refused(world) -> None:
    for res in (_preview(repost_of=EARLIER), _share("Again", repost_of=EARLIER)):
        assert (res.status_code, res.get_json()["reason"]) == (409, "not_shared")
    world.provider.create_chat_completion.assert_not_called()
    world.post.assert_not_called()
    assert world.posts == {}


def test_the_preview_of_a_repost_proposes_and_posts_nothing(world) -> None:
    world.doc["social_posts"] = {"bluesky": EARLIER}

    assert _preview().status_code == 409
    res = _preview(repost_of=EARLIER)

    assert (res.status_code, res.get_json()["text"]) == (200, WRITTEN)
    world.post.assert_not_called()
    assert world.posts == {"bluesky": EARLIER}


def test_a_repost_that_did_not_finish_is_said_and_is_not_posted_unseen(world) -> None:
    old = datetime.now(timezone.utc) - timedelta(days=1)
    world.doc["social_posts"] = {
        "bluesky": EARLIER,
        SHARE_PENDING: {"at": old.isoformat(), "id": "x"},
    }

    assert _preview(repost_of=EARLIER).get_json()["unfinished"] is True
    assert _publish()["status"] == "error"
    assert _share().status_code == 409
    world.post.assert_not_called()


def test_a_refused_repost_leaves_the_earlier_post(world) -> None:
    world.doc["social_posts"] = {"bluesky": EARLIER}
    world.post.side_effect = bluesky_errors.UnauthorizedError()

    assert _share("Again", repost_of=EARLIER).status_code == 502
    assert world.posts == {"bluesky": EARLIER}


def test_a_repost_that_lost_its_claim_is_told_another_is_under_way(store) -> None:
    store.doc["social_posts"] = {"bluesky": EARLIER}
    claim = claim_issue_share(store.fetch("issues", "i1"), True, repost_of=EARLIER)
    now = datetime.now(timezone.utc).isoformat()
    posts = {"bluesky": EARLIER, SHARE_PENDING: {"at": now, "id": "other"}}
    store.update_safe("issues", "i1", {"social_posts": posts})

    assert bluesky_ops.renew_issue_share(claim).state == "in_progress"
