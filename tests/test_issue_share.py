"""Sharing an Issue to Bluesky, reviewed before posting (#474).

Two routes, both for an admin: ``POST /api/issues/<id>/share/preview``
proposes a text and posts nothing; ``POST /api/issues/<id>/share`` posts
exactly the text it is given, or, without one, the text the model writes
(owner's decision of 2026-12-11). An Issue already shared is refused with 409
(#494); a text the model did not write is marked in the preview and never
posted unseen (#495).
"""

import os
from unittest.mock import patch

import pytest

os.environ.setdefault("ADMIN_PASSWORD", "test_password")
os.environ.setdefault(
    "JWT_SECRET_KEY", "super_secret_test_key_that_is_at_least_32_chars_long"
)

from flask import g  # noqa: E402

from api.bluesky_ops import _with_post_recorded  # noqa: E402
from api.bluesky_ops import (  # noqa: E402
    BLUESKY_MAX_CHARS,
    existing_bluesky_post,
    propose_issue_post_text,
)

ISSUE = {
    "_id": "i1",
    "kind": "event",
    "title": "Storm",
    "description": "A storm hits the coast.",
    "members": [],
}
PREVIEW = "/api/issues/i1/share/preview"
SHARE = "/api/issues/i1/share"
URI = "at://did:plc:xyz/app.bsky.feed.post/3kabc"
EARLIER = "at://did:plc:xyz/app.bsky.feed.post/3kold"
WRITTEN = "A storm hits the coast tonight."
FALLBACK = "Storm: A storm hits the coast."


def _as(user_id: str | None, role: str = "admin"):
    def verify():
        if user_id is None:
            return False, "Token is missing"
        g.user_id = user_id
        g.user_role = role
        return True, ""

    return verify


@pytest.fixture
def app():
    from main import app

    return app


@pytest.fixture(autouse=True)
def fresh_rate_limit():
    """The routes allow 10 requests a minute; this file makes more."""
    from api.extensions import limiter

    before = limiter.enabled
    limiter.enabled = False
    yield
    limiter.enabled = before


@pytest.fixture
def account(monkeypatch):
    monkeypatch.setenv("BLUESKY_HANDLE", "moirai.bsky.social")
    monkeypatch.setenv("BLUESKY_APP_PASSWORD", "app-pass")


class Calls:
    def __init__(self, post, model, update):
        self.post = post
        self.model = model
        self.update = update


def _answer(value) -> dict:
    """A mock's keyword for a value it returns or an exception it raises."""
    if isinstance(value, Exception):
        return {"side_effect": value}
    return {"return_value": value}


def _call(
    app, path, body, who=None, issue=ISSUE, model=WRITTEN, posted=URI, recorded=True
):
    """Call a route with the model, Bluesky and CouchDB mocked. ``model`` and
    ``posted`` are what the model and Bluesky answer, or what they raise."""
    with (
        patch("api.auth.verify_request_auth", side_effect=who or _as("admin-1")),
        patch(
            "api.routes.fetch_from_couchdb",
            return_value=dict(issue) if issue else None,
        ),
        patch("api.routes.query_couchdb", return_value=[]),
        patch("api.routes.resolve_llm_config", return_value={}),
        patch("api.bluesky_ops._complete_post_text", **_answer(model)) as complete,
        patch("api.routes.post_to_bluesky", **_answer(posted)) as post,
        patch("api.routes.record_issue_share", return_value=recorded) as update,
    ):
        res = app.test_client().post(path, json=body)
    return res, Calls(post, complete, update)


def _recorded_posts(record) -> dict:
    """The ``social_posts`` that the one call of ``record_issue_share`` stores."""
    record.assert_called_once()
    claim, uri = record.call_args.args
    return _with_post_recorded(claim.doc, uri)["social_posts"]


# Access


@pytest.mark.parametrize("path", [PREVIEW, SHARE])
def test_no_token_is_refused(app, account, path) -> None:
    res, calls = _call(app, path, {"platform": "bluesky"}, who=_as(None))

    assert res.status_code == 401
    calls.post.assert_not_called()
    calls.model.assert_not_called()


@pytest.mark.parametrize("path", [PREVIEW, SHARE])
def test_a_user_who_is_not_an_admin_is_refused(app, account, path) -> None:
    body = {"platform": "bluesky", "text": "x"}
    res, calls = _call(app, path, body, who=_as("user-1", "user"))

    assert res.status_code == 403
    calls.post.assert_not_called()
    calls.model.assert_not_called()


@pytest.mark.parametrize("path", [PREVIEW, SHARE])
def test_an_unknown_issue_is_404(app, account, path) -> None:
    res, calls = _call(app, path, {"platform": "bluesky", "text": "x"}, issue=None)

    assert res.status_code == 404
    calls.post.assert_not_called()


@pytest.mark.parametrize("path", [PREVIEW, SHARE])
def test_without_the_credentials_it_is_400(app, monkeypatch, path) -> None:
    monkeypatch.setenv("BLUESKY_HANDLE", "")
    monkeypatch.setenv("BLUESKY_APP_PASSWORD", "")
    res, calls = _call(app, path, {"platform": "bluesky", "text": "x"})

    assert res.status_code == 400
    assert res.get_json()["error"] == "Bluesky credentials not configured"
    calls.post.assert_not_called()
    calls.model.assert_not_called()


@pytest.mark.parametrize("path", [PREVIEW, SHARE])
def test_an_unknown_platform_is_400(app, account, path) -> None:
    res, calls = _call(app, path, {"platform": "mastodon", "text": "x"})

    assert res.status_code == 400
    calls.post.assert_not_called()


# The preview


def test_the_preview_proposes_the_models_text_and_posts_nothing(app, account) -> None:
    res, calls = _call(app, PREVIEW, {"platform": "bluesky"})

    assert res.status_code == 200
    assert res.get_json() == {
        "text": WRITTEN,
        "generated": True,
        "max_chars": BLUESKY_MAX_CHARS,
    }
    calls.post.assert_not_called()
    calls.update.assert_not_called()


def test_the_preview_does_not_cut_a_long_answer(app, account) -> None:
    long_text = "word " * 80
    res, _ = _call(app, PREVIEW, {"platform": "bluesky"}, model=long_text)

    assert res.get_json()["text"] == long_text
    assert len(res.get_json()["text"]) > BLUESKY_MAX_CHARS


@pytest.mark.parametrize("model", [RuntimeError("provider down"), ""])
def test_the_preview_says_when_the_model_did_not_write_the_text(
    app, account, model
) -> None:
    res, calls = _call(app, PREVIEW, {"platform": "bluesky"}, model=model)

    assert res.status_code == 200
    body = res.get_json()
    assert body["generated"] is False
    assert body["text"] == FALLBACK
    assert "could not write" in body["warning"]
    calls.post.assert_not_called()


# The share, with the reviewed text


def test_the_share_posts_exactly_the_text_sent_and_records_it(app, account) -> None:
    text = "Fish & chips <b>after</b> the storm"
    res, calls = _call(app, SHARE, {"platform": "bluesky", "text": text})

    assert res.status_code == 200
    assert res.get_json() == {
        "status": "shared",
        "uri": URI,
        "url": "https://bsky.app/profile/moirai.bsky.social/post/3kabc",
    }
    # Markup dropped, the ampersand kept, and no link added.
    calls.post.assert_called_once_with(
        "moirai.bsky.social", "app-pass", "Fish & chips after the storm"
    )
    calls.model.assert_not_called()
    assert _recorded_posts(calls.update) == {"bluesky": URI}


@pytest.mark.parametrize("text", ["", "   ", "<b></b>", "x" * 301])
def test_an_empty_or_oversize_text_is_refused_and_nothing_posted(
    app, account, text
) -> None:
    res, calls = _call(app, SHARE, {"platform": "bluesky", "text": text})

    assert res.status_code == 400
    calls.post.assert_not_called()
    calls.model.assert_not_called()
    calls.update.assert_not_called()


def test_a_text_of_300_characters_is_posted(app, account) -> None:
    res, calls = _call(app, SHARE, {"platform": "bluesky", "text": "x" * 300})

    assert res.status_code == 200
    calls.post.assert_called_once_with("moirai.bsky.social", "app-pass", "x" * 300)


def test_502_when_bluesky_refuses_and_nothing_is_recorded(app, account) -> None:
    body = {"platform": "bluesky", "text": "Storm"}
    res, calls = _call(app, SHARE, body, posted=RuntimeError("401"))

    assert res.status_code == 502
    assert "Bluesky post failed" in res.get_json()["error"]
    calls.update.assert_not_called()


def test_a_post_that_could_not_be_recorded_says_so(app, account) -> None:
    res, calls = _call(
        app, SHARE, {"platform": "bluesky", "text": "Storm"}, recorded=False
    )

    assert res.status_code == 200
    assert res.get_json()["url"].endswith("/post/3kabc")
    assert "Do not post it again" in res.get_json()["warning"]


@pytest.mark.parametrize("stored", ["at://not-an-object", ["x"], 7])
def test_social_posts_that_is_not_an_object_does_not_fail_the_record(
    app, account, stored
) -> None:
    """The post is out by then: the record replaces what was stored."""
    issue = {**ISSUE, "social_posts": stored}
    res, calls = _call(
        app, SHARE, {"platform": "bluesky", "text": "Storm"}, issue=issue
    )

    assert res.status_code == 200
    assert _recorded_posts(calls.update) == {"bluesky": URI}


def test_other_social_posts_are_kept_and_the_issue_read_is_not_changed(
    app, account
) -> None:
    issue = {**ISSUE, "social_posts": {"mastodon": "https://m.example/1"}}
    res, calls = _call(
        app, SHARE, {"platform": "bluesky", "text": "Storm"}, issue=issue
    )

    assert res.status_code == 200
    assert _recorded_posts(calls.update) == {
        "mastodon": "https://m.example/1",
        "bluesky": URI,
    }
    assert issue["social_posts"] == {"mastodon": "https://m.example/1"}


# The share without a text (the owner's decision: it keeps working)


def test_without_a_text_the_models_text_is_posted(app, account) -> None:
    res, calls = _call(app, SHARE, {"platform": "bluesky"})

    assert res.status_code == 200
    calls.post.assert_called_once_with("moirai.bsky.social", "app-pass", WRITTEN)
    calls.update.assert_called_once()


def test_without_a_text_a_long_answer_is_cut_to_the_limit(app, account) -> None:
    res, calls = _call(app, SHARE, {"platform": "bluesky"}, model="y" * 400)

    assert res.status_code == 200
    calls.post.assert_called_once_with("moirai.bsky.social", "app-pass", "y" * 300)


@pytest.mark.parametrize("model", [RuntimeError("provider down"), ""])
def test_without_a_text_nothing_is_posted_when_the_model_fails(
    app, account, model
) -> None:
    res, calls = _call(app, SHARE, {"platform": "bluesky"}, model=model)

    assert res.status_code == 502
    assert "nothing was posted" in res.get_json()["error"]
    calls.post.assert_not_called()
    calls.update.assert_not_called()


# An Issue already shared (#494)


@pytest.mark.parametrize(
    "path,body",
    [
        (PREVIEW, {"platform": "bluesky"}),
        (SHARE, {"platform": "bluesky", "text": "Again"}),
        (SHARE, {"platform": "bluesky"}),
    ],
)
def test_an_issue_already_shared_is_409_with_the_existing_post(
    app, account, path, body
) -> None:
    shared = {**ISSUE, "social_posts": {"bluesky": EARLIER}}
    res, calls = _call(app, path, body, issue=shared)

    assert res.status_code == 409
    assert res.get_json() == {
        "error": "This Issue was already shared to Bluesky",
        "reason": "shared",
        "uri": EARLIER,
        "url": "https://bsky.app/profile/moirai.bsky.social/post/3kold",
    }
    calls.model.assert_not_called()
    calls.post.assert_not_called()
    calls.update.assert_not_called()


# The helpers


@pytest.mark.parametrize(
    "issue,expected",
    [
        ({}, None),
        ({"social_posts": None}, None),
        ({"social_posts": {}}, None),
        ({"social_posts": {"bluesky": ""}}, None),
        ({"social_posts": {"mastodon": "x"}}, None),
        ({"social_posts": "at://x"}, None),
        ({"social_posts": {"bluesky": EARLIER}}, EARLIER),
    ],
)
def test_existing_bluesky_post(issue, expected) -> None:
    assert existing_bluesky_post(issue) == expected


def test_the_proposal_names_the_articles_and_marks_the_models_text() -> None:
    with patch("api.bluesky_ops._complete_post_text", return_value=WRITTEN) as llm:
        proposal = propose_issue_post_text(ISSUE, [{"title": "Coast flooded"}], {})

    assert proposal == (WRITTEN, True)
    assert "- Coast flooded" in llm.call_args.args[0]
