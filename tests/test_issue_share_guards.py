"""Two guards on sharing an Issue to Bluesky, for the MCP tool
``publish_to_bluesky`` and the route ``POST /api/issues/<id>/share``.

- Once only (#494): an Issue whose ``social_posts.bluesky`` is set is refused,
  with the URL of the earlier post; the model and Bluesky are not called.
- No text the model did not write (#495): when the model fails or answers
  with nothing, nothing is posted and the caller is told so; the Issue's
  title and description are not published in its place.

The model's provider and Bluesky are mocked: nothing leaves the process.
"""

import os
from unittest.mock import MagicMock, patch

os.environ.setdefault("ADMIN_PASSWORD", "test_password")
os.environ.setdefault(
    "JWT_SECRET_KEY", "super_secret_test_key_that_is_at_least_32_chars_long"
)

import pytest  # noqa: E402
from flask import g  # noqa: E402

from api.bluesky_ops import (  # noqa: E402
    _with_post_recorded,
    existing_bluesky_post,
)
from mcp_service import main  # noqa: E402,F401  (imports the tool modules)
from mcp_service.core import mcp  # noqa: E402
from mcp_service.local_client import InProcessMCPClient  # noqa: E402
from mcp_service.tools import social_export  # noqa: E402

ISSUE = {
    "_id": "i1",
    "title": "Storm",
    "description": "A storm hits the coast.",
    "members": [],
}
EARLIER = "at://did:plc:xyz/app.bsky.feed.post/3kold"
EARLIER_URL = "https://bsky.app/profile/moirai.bsky.social/post/3kold"
URI = "at://did:plc:xyz/app.bsky.feed.post/3knew"
WRITTEN = "A storm hits the coast tonight."


def _answer(content):
    response = MagicMock()
    response.choices = [MagicMock(message=MagicMock(content=content))]
    return response


@pytest.fixture(autouse=True)
def no_rate_limit():
    """The route allows 10 requests a minute; this file makes more."""
    from api.extensions import limiter

    before = limiter.enabled
    limiter.enabled = False
    yield
    limiter.enabled = before


def _as_admin():
    """The route is an admin's since #474."""
    g.user_id = "admin-1"
    g.user_role = "admin"
    return True, ""


@pytest.fixture
def world(monkeypatch):
    """The account set, the model's provider and Bluesky mocked, the Issue
    served to both paths; ``world["issue"]`` is what CouchDB holds."""
    monkeypatch.setenv("BLUESKY_HANDLE", "moirai.bsky.social")
    monkeypatch.setenv("BLUESKY_APP_PASSWORD", "app-pass")
    state = {"issue": dict(ISSUE)}
    provider = MagicMock()
    provider.create_chat_completion.return_value = _answer(WRITTEN)

    def fetch(db_name, doc_id):
        return dict(state["issue"])

    with (
        patch("api.llm.factory.LLMProviderFactory.get_provider", return_value=provider),
        patch("api.auth.verify_request_auth", side_effect=_as_admin),
        patch("api.routes.fetch_from_couchdb", side_effect=fetch),
        patch("api.routes.articles_of_issue", return_value=[]),
        patch("api.routes.resolve_llm_config", return_value={"provider": "ollama"}),
        patch("api.routes.post_to_bluesky", return_value=URI) as route_post,
        patch("api.routes.record_issue_share") as route_update,
        patch.object(social_export, "fetch_from_couchdb", side_effect=fetch),
        patch.object(social_export, "articles_of_issue", return_value=[]),
        patch.object(
            social_export, "resolve_llm_config", return_value={"provider": "ollama"}
        ),
        patch.object(social_export, "post_to_bluesky", return_value=URI) as tool_post,
        patch.object(social_export, "record_issue_share") as tool_update,
    ):
        state.update(
            provider=provider,
            route_post=route_post,
            route_update=route_update,
            tool_post=tool_post,
            tool_update=tool_update,
        )
        yield state


def _recorded_posts(record) -> dict:
    """The ``social_posts`` that the one call of ``record_issue_share`` stores."""
    record.assert_called_once()
    claim, uri = record.call_args.args
    return _with_post_recorded(claim.doc, uri)["social_posts"]


def _share():
    from main import app

    return app.test_client().post("/api/issues/i1/share", json={"platform": "bluesky"})


def _publish():
    return InProcessMCPClient(mcp).call_tool("publish_to_bluesky", issue_id="i1")


# --- the check -----------------------------------------------------------


@pytest.mark.parametrize(
    "issue, expected",
    [
        ({}, None),
        ({"social_posts": None}, None),
        ({"social_posts": {}}, None),
        ({"social_posts": {"bluesky": ""}}, None),
        ({"social_posts": {"bluesky": "  "}}, None),
        ({"social_posts": {"mastodon": "x"}}, None),
        ({"social_posts": "at://not-a-dict"}, None),
        ({"social_posts": {"bluesky": EARLIER}}, EARLIER),
    ],
)
def test_the_check_finds_only_a_recorded_bluesky_post(issue, expected):
    assert existing_bluesky_post(issue) == expected


# --- #494: once only -----------------------------------------------------


def test_the_tool_refuses_an_issue_already_shared_and_names_the_post(world):
    world["issue"]["social_posts"] = {"bluesky": EARLIER}

    result = _publish()

    assert result["status"] == "error"
    assert result["error_code"] == "VALIDATION_ERROR"
    assert result["retryable"] is False
    assert EARLIER_URL in result["message"]
    assert result["data"]["post_url"] == EARLIER_URL
    assert result["data"]["post_uri"] == EARLIER
    world["provider"].create_chat_completion.assert_not_called()
    world["tool_post"].assert_not_called()
    world["tool_update"].assert_not_called()


def test_the_route_refuses_an_issue_already_shared_with_409(world):
    world["issue"]["social_posts"] = {"bluesky": EARLIER}

    res = _share()

    assert res.status_code == 409
    body = res.get_json()
    assert body["uri"] == EARLIER
    assert body["url"] == EARLIER_URL
    world["provider"].create_chat_completion.assert_not_called()
    world["route_post"].assert_not_called()
    world["route_update"].assert_not_called()


def test_the_tool_posts_an_issue_once_and_records_it(world):
    def record(claim, uri):
        world["issue"] = _with_post_recorded(claim.doc, uri)
        return True

    world["tool_update"].side_effect = record

    first = _publish()
    second = _publish()

    assert first["status"] == "success", first
    assert second["error_code"] == "VALIDATION_ERROR"
    world["tool_post"].assert_called_once_with(
        "moirai.bsky.social", "app-pass", WRITTEN
    )
    assert world["issue"]["social_posts"] == {"bluesky": URI}


def test_the_route_posts_an_issue_once_and_records_it(world):
    def record(claim, uri):
        world["issue"] = _with_post_recorded(claim.doc, uri)
        return True

    world["route_update"].side_effect = record

    first = _share()
    second = _share()

    assert first.status_code == 200
    assert first.get_json()["uri"] == URI
    assert second.status_code == 409
    world["route_post"].assert_called_once_with(
        "moirai.bsky.social", "app-pass", WRITTEN
    )
    assert world["issue"]["social_posts"] == {"bluesky": URI}


def test_other_social_posts_are_kept_when_bluesky_is_recorded(world):
    world["issue"]["social_posts"] = {"mastodon": "https://example.social/1"}

    assert _share().status_code == 200
    assert _recorded_posts(world["route_update"]) == {
        "mastodon": "https://example.social/1",
        "bluesky": URI,
    }


# --- #495: nothing the model did not write -------------------------------

MODEL_FAILURES = {
    "raises": dict(side_effect=ConnectionError("provider down")),
    "empty": dict(return_value=_answer("")),
    "blank": dict(return_value=_answer("   \n")),
    "no-content": dict(return_value=_answer(None)),
}


@pytest.mark.parametrize("failure", MODEL_FAILURES, ids=list(MODEL_FAILURES))
def test_the_tool_posts_nothing_when_the_model_fails(world, failure):
    world["provider"].create_chat_completion.configure_mock(**MODEL_FAILURES[failure])

    result = _publish()

    assert result["status"] == "error"
    assert result["retryable"] is False
    assert result["next_action"] == "escalate"
    assert "Nothing was posted" in result["message"]
    world["tool_post"].assert_not_called()
    world["tool_update"].assert_not_called()


@pytest.mark.parametrize("failure", MODEL_FAILURES, ids=list(MODEL_FAILURES))
def test_the_route_answers_502_and_posts_nothing_when_the_model_fails(world, failure):
    world["provider"].create_chat_completion.configure_mock(**MODEL_FAILURES[failure])

    res = _share()

    assert res.status_code == 502
    assert "nothing was posted" in res.get_json()["error"]
    world["route_post"].assert_not_called()
    world["route_update"].assert_not_called()


def test_a_model_failure_is_not_retried_by_the_agent_runtime(world):
    """The agent runtime repeats a retryable call by itself (#486)."""
    from tasks.tracing_mcp_client import TracingMCPClient

    world["provider"].create_chat_completion.side_effect = TimeoutError("slow")

    client = TracingMCPClient(InProcessMCPClient(mcp), MagicMock(), "session-1")
    result = client.call_tool("publish_to_bluesky", issue_id="i1")

    assert world["provider"].create_chat_completion.call_count == 1
    assert result["retryable"] is False
    world["tool_post"].assert_not_called()


# --- the route's answers after the model wrote the post -------------------


def test_the_route_says_a_failed_post_may_have_been_published(world):
    """Bluesky may have accepted a post whose answer was lost (a timeout), so
    this 502 must not read like the model's 502, where nothing was posted."""
    world["route_post"].side_effect = TimeoutError("no answer")

    res = _share()

    assert res.status_code == 502
    message = res.get_json()["error"]
    assert "may still have been published" in message
    assert "check the account before trying again" in message
    assert "nothing was posted" not in message
    world["route_update"].assert_not_called()


def test_the_route_warns_when_the_post_could_not_be_recorded(world, caplog):
    """The post is public but ``social_posts.bluesky`` was not written: the
    answer carries the post and says not to post it again (as the tool's
    ``partial_success`` does)."""
    world["route_update"].return_value = False

    with caplog.at_level("ERROR", logger="api.routes"):
        res = _share()

    assert res.status_code == 200
    body = res.get_json()
    assert body["uri"] == URI
    assert body["url"] == "https://bsky.app/profile/moirai.bsky.social/post/3knew"
    assert "could not be updated to record it" in body["warning"]
    assert "Do not post it again" in body["warning"]
    errors = [r for r in caplog.records if r.levelname == "ERROR"]
    assert any("i1" in r.getMessage() and URI in r.getMessage() for r in errors)


def test_the_route_gives_no_warning_when_the_post_is_recorded(world):
    world["route_update"].return_value = True

    body = _share().get_json()

    assert body == {
        "status": "shared",
        "uri": URI,
        "url": "https://bsky.app/profile/moirai.bsky.social/post/3knew",
    }


def test_a_long_answer_of_the_model_is_cut_at_300_characters(world):
    world["provider"].create_chat_completion.return_value = _answer("x" * 400)

    assert _share().status_code == 200
    assert _publish()["status"] == "success"
    assert len(world["route_post"].call_args.args[2]) == 300
    assert len(world["tool_post"].call_args.args[2]) == 300
