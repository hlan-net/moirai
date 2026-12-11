"""Sharing to Bluesky (#379): an article with its reviewed text, an issue too.

The draft routes propose a text and post nothing; the share routes post the
text they are given. The Bluesky client and the LLM are mocked throughout.
"""

import os
from unittest.mock import MagicMock, patch

os.environ.setdefault(
    "JWT_SECRET_KEY", "super_secret_test_key_that_is_at_least_32_chars_long"
)
os.environ.setdefault("ADMIN_USERNAME", "admin")
os.environ.setdefault("ADMIN_PASSWORD", "test_password_123")

import pytest  # noqa: E402

from api import bluesky_ops  # noqa: E402
from api.extensions import limiter  # noqa: E402
from api.rss_ops import generate_rss_item_xml  # noqa: E402
from main import app  # noqa: E402

POST_URI = "at://did:plc:abc/app.bsky.feed.post/3kxyz"
POST_URL = "https://bsky.app/profile/reader.bsky.social/post/3kxyz"

ARTICLE = {
    "_id": "a1",
    "_rev": "1-x",
    "title": "Derby Result",
    "link": "https://example.com/derby",
    "summary": "<p>The derby ended in a <b>draw</b> &amp; a row.</p>",
}
ISSUE = {
    "_id": "ev-1",
    "title": "Derby aftermath",
    "description": "What followed the derby.",
    "members": [],
}
ACCOUNT = ("reader.bsky.social", "app-pass")
BLUESKY = {"platform": "bluesky"}


@pytest.fixture(autouse=True)
def fresh_rate_limits():
    """The share routes take 10 requests a minute; each test starts from none."""
    limiter.reset()
    yield
    limiter.reset()


@pytest.fixture
def share():
    """A logged-in client, with the documents, the LLM and Bluesky mocked."""
    docs = {"articles": dict(ARTICLE), "issues": dict(ISSUE)}
    mocks = MagicMock()
    mocks.credentials.return_value = ACCOUNT
    mocks.post.return_value = POST_URI
    mocks.article_text.return_value = "A drawn derby."
    mocks.issue_text.return_value = "The derby's aftermath."
    with (
        patch("api.auth.verify_request_auth", return_value=(True, "")),
        patch(
            "api.routes.fetch_from_couchdb", side_effect=lambda db, _id: docs.get(db)
        ),
        patch("api.routes.bluesky_credentials", mocks.credentials),
        patch("api.routes.resolve_llm_config", return_value={"provider": "ollama"}),
        patch("api.routes.generate_article_post_text", mocks.article_text),
        patch("api.routes.generate_bluesky_post_text", mocks.issue_text),
        patch("api.routes.post_to_bluesky", mocks.post),
        patch("api.routes.update_couchdb_doc_safe", mocks.update),
    ):
        mocks.docs = docs
        yield app.test_client(), mocks


@pytest.mark.parametrize(
    "method,path",
    [
        ("get", "/api/share/status"),
        ("post", "/api/articles/a1/share/draft"),
        ("post", "/api/articles/a1/share"),
        ("post", "/api/issues/ev-1/share/draft"),
        ("post", "/api/issues/ev-1/share"),
    ],
)
def test_sharing_needs_a_login(method, path):
    with patch("api.routes.post_to_bluesky") as post:
        res = getattr(app.test_client(), method)(
            path, json={**BLUESKY, "text": "Hello"}
        )

    assert res.status_code == 401
    post.assert_not_called()


def test_status_names_the_handle_and_never_the_password(share):
    client, _ = share
    res = client.get("/api/share/status")

    assert res.status_code == 200
    assert res.get_json() == {
        "bluesky": {"configured": True, "handle": "reader.bsky.social"}
    }
    assert "app-pass" not in res.get_data(as_text=True)


@pytest.mark.parametrize(
    "account",
    [("", ""), ("reader.bsky.social", ""), ("", "app-pass")],
)
def test_status_without_both_credentials_is_not_configured(share, account):
    client, mocks = share
    mocks.credentials.return_value = account

    assert client.get("/api/share/status").get_json() == {
        "bluesky": {"configured": False, "handle": None}
    }


def test_article_draft_proposes_a_text_and_posts_nothing(share):
    client, mocks = share
    res = client.post("/api/articles/a1/share/draft", json=BLUESKY)

    assert res.status_code == 200
    assert res.get_json() == {
        "text": "A drawn derby.",
        "link": "https://example.com/derby",
    }
    mocks.post.assert_not_called()


def test_article_share_posts_the_edited_text_with_the_link_card(share):
    client, mocks = share
    res = client.post(
        "/api/articles/a1/share", json={**BLUESKY, "text": "  My own words & more  "}
    )

    assert res.status_code == 200
    assert res.get_json() == {"status": "shared", "uri": POST_URI, "url": POST_URL}
    mocks.post.assert_called_once_with(
        "reader.bsky.social",
        "app-pass",
        "My own words & more",
        {
            "uri": "https://example.com/derby",
            "title": "Derby Result",
            "description": "The derby ended in a draw & a row.",
        },
    )
    # The text is the reader's: no model is asked, and the article document,
    # whose changes feed drives the annotation worker and agents, is left alone.
    mocks.article_text.assert_not_called()
    mocks.update.assert_not_called()


@pytest.mark.parametrize(
    "body",
    [
        BLUESKY,
        {**BLUESKY, "text": "   "},
        {**BLUESKY, "text": "<b></b>"},
        {**BLUESKY, "text": "x" * 301},
        {"platform": "mastodon", "text": "Hello"},
        {"text": "Hello"},
    ],
)
def test_article_share_refuses_a_request_without_a_usable_text(share, body):
    client, mocks = share
    res = client.post("/api/articles/a1/share", json=body)

    assert res.status_code == 400
    mocks.post.assert_not_called()


def test_article_share_takes_a_text_of_exactly_the_limit(share):
    client, mocks = share
    res = client.post("/api/articles/a1/share", json={**BLUESKY, "text": "x" * 300})

    assert res.status_code == 200
    assert mocks.post.call_args.args[2] == "x" * 300


def test_article_share_strips_markup_from_the_text(share):
    client, mocks = share
    client.post(
        "/api/articles/a1/share",
        json={**BLUESKY, "text": "Read <script>alert(1)</script>this"},
    )

    assert mocks.post.call_args.args[2] == "Read alert(1)this"


@pytest.mark.parametrize(
    "path",
    [
        "/api/articles/a1/share/draft",
        "/api/articles/a1/share",
        "/api/issues/ev-1/share/draft",
        "/api/issues/ev-1/share",
    ],
)
def test_missing_credentials_give_a_clear_error(share, path):
    client, mocks = share
    mocks.credentials.return_value = ("", "")
    res = client.post(path, json={**BLUESKY, "text": "Hello"})

    assert res.status_code == 400
    assert res.get_json() == {"error": "Bluesky credentials not configured"}
    mocks.post.assert_not_called()
    mocks.article_text.assert_not_called()
    mocks.issue_text.assert_not_called()


@pytest.mark.parametrize(
    "path", ["/api/articles/a1/share/draft", "/api/articles/a1/share"]
)
def test_an_unknown_article_is_not_found(share, path):
    client, mocks = share
    mocks.docs["articles"] = None
    res = client.post(path, json={**BLUESKY, "text": "Hello"})

    assert res.status_code == 404
    mocks.post.assert_not_called()


def test_an_article_without_a_web_address_is_posted_without_a_card(share):
    client, mocks = share
    mocks.docs["articles"]["link"] = "javascript:alert(1)"

    draft = client.post("/api/articles/a1/share/draft", json=BLUESKY).get_json()
    client.post("/api/articles/a1/share", json={**BLUESKY, "text": "Hello"})

    assert draft["link"] is None
    assert mocks.post.call_args.args[3] is None


def test_a_failed_post_is_a_bad_gateway(share):
    client, mocks = share
    mocks.post.side_effect = RuntimeError("login failed")
    res = client.post("/api/articles/a1/share", json={**BLUESKY, "text": "Hello"})

    assert res.status_code == 502
    assert res.get_json() == {"error": "Bluesky post failed"}


def test_issue_draft_proposes_a_text_and_posts_nothing(share):
    client, mocks = share
    res = client.post("/api/issues/ev-1/share/draft", json=BLUESKY)

    assert res.status_code == 200
    assert res.get_json() == {"text": "The derby's aftermath.", "link": None}
    mocks.post.assert_not_called()
    mocks.update.assert_not_called()


def test_issue_share_posts_the_edited_text_and_records_the_post(share):
    client, mocks = share
    res = client.post("/api/issues/ev-1/share", json={**BLUESKY, "text": "Reviewed."})

    assert res.status_code == 200
    assert res.get_json() == {"status": "shared", "uri": POST_URI, "url": POST_URL}
    mocks.post.assert_called_once_with(
        "reader.bsky.social", "app-pass", "Reviewed.", None
    )
    mocks.issue_text.assert_not_called()
    mocks.update.assert_called_once_with(
        "issues", "ev-1", {"social_posts": {"bluesky": POST_URI}}
    )


def test_issue_share_without_a_text_generates_one_as_before(share):
    client, mocks = share
    res = client.post("/api/issues/ev-1/share", json=BLUESKY)

    assert res.status_code == 200
    assert mocks.post.call_args.args[2] == "The derby's aftermath."


def test_sharing_is_rate_limited(share):
    client, mocks = share
    statuses = [
        client.post(
            "/api/articles/a1/share", json={**BLUESKY, "text": "Hello"}
        ).status_code
        for _ in range(11)
    ]

    assert statuses == [200] * 10 + [429]
    assert mocks.post.call_count == 10


# --- The helpers behind the routes ---


def _llm(answer: str) -> MagicMock:
    provider = MagicMock()
    provider.create_chat_completion.return_value.choices = [
        MagicMock(message=MagicMock(content=answer))
    ]
    return provider


def test_article_post_text_comes_from_the_title_and_the_plain_summary():
    provider = _llm('"A drawn derby."')
    with patch(
        "api.llm.factory.LLMProviderFactory.get_provider", return_value=provider
    ):
        text = bluesky_ops.generate_article_post_text(ARTICLE, {"provider": "ollama"})

    assert text == "A drawn derby."
    prompt = provider.create_chat_completion.call_args.kwargs["messages"][0]["content"]
    assert "Title: Derby Result" in prompt
    assert "Summary: The derby ended in a draw & a row." in prompt
    # The address travels as the link card, so it does not spend the 300.
    assert "https://example.com/derby" not in prompt


def test_article_post_text_is_cut_to_the_limit():
    with patch(
        "api.llm.factory.LLMProviderFactory.get_provider", return_value=_llm("x" * 400)
    ):
        text = bluesky_ops.generate_article_post_text(ARTICLE, {"provider": "ollama"})

    assert len(text) == 300


def test_article_post_text_tries_the_fallback_models_then_the_title():
    failing = MagicMock()
    failing.create_chat_completion.side_effect = RuntimeError("down")
    config = {"provider": "ollama", "model": "a", "fallbacks": [{"model": "b"}]}

    with patch(
        "api.llm.factory.LLMProviderFactory.get_provider",
        side_effect=[failing, _llm("From the second model.")],
    ):
        assert (
            bluesky_ops.generate_article_post_text(ARTICLE, config)
            == "From the second model."
        )

    with patch("api.llm.factory.LLMProviderFactory.get_provider", return_value=failing):
        assert bluesky_ops.generate_article_post_text(ARTICLE, config) == "Derby Result"


def test_post_to_bluesky_attaches_the_link_card():
    client = MagicMock()
    client.send_post.return_value.uri = POST_URI
    card = {
        "uri": "https://example.com/derby",
        "title": "Derby Result",
        "description": "",
    }

    with patch("atproto.Client", return_value=client):
        assert bluesky_ops.post_to_bluesky("reader", "pw", "Hello", card) == POST_URI
        bluesky_ops.post_to_bluesky("reader", "pw", "No card")

    client.login.assert_called_with("reader", "pw")
    with_card, without_card = client.send_post.call_args_list
    external = with_card.kwargs["embed"].external
    assert with_card.args == ("Hello",)
    assert (external.uri, external.title, external.description) == (
        "https://example.com/derby",
        "Derby Result",
        "",
    )
    assert without_card.kwargs["embed"] is None


def test_stream_items_carry_the_article_id():
    """The page shares an article by its document id, which the guid names."""
    xml = generate_rss_item_xml(
        {"_id": 'a"1', "title": "T", "link": "https://example.com/t"}, {}, None
    )
    assert (
        '<guid isPermaLink="true" moirai:id=\'a"1\'>https://example.com/t</guid>' in xml
    )

    xml = generate_rss_item_xml(
        {"title": "T", "link": "https://example.com/t"}, {}, None
    )
    assert '<guid isPermaLink="true">https://example.com/t</guid>' in xml
