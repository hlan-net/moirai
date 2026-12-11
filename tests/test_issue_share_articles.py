"""The post of a shared Issue is written from the Issue's articles (#473).

An Issue names its articles by their links, while an article document's
``_id`` is a hash. The route and the MCP tool looked the articles up by
``_id``, found none, and the prompt said "(no linked articles)".
"""

import importlib
import os
import sys
from unittest.mock import MagicMock, patch

os.environ.setdefault(
    "JWT_SECRET_KEY", "super_secret_test_key_that_is_at_least_32_chars_long"
)
os.environ.setdefault("ADMIN_USERNAME", "admin")
os.environ.setdefault("ADMIN_PASSWORD", "test_password_123")

import pytest  # noqa: E402

from api.article_ops import articles_of_issue  # noqa: E402
from main import app  # noqa: E402
from mcp_service.core import mcp  # noqa: E402

STORED = {
    "https://example.com/storm": {"_id": "hash-1", "title": "Storm hits the coast"},
    "https://example.com/flood": {"_id": "hash-2", "title": "Rivers rise inland"},
}
ISSUE = {
    "_id": "i1",
    "title": "Storm",
    "description": "A storm and what followed.",
    "members": [
        {"type": "article", "id": "https://example.com/storm"},
        {"type": "issue", "id": "nested-issue"},
        {"type": "article", "id": "https://example.com/flood"},
    ],
}


def _by_link(db_name, selector, **kwargs):
    """What CouchDB answers: the article of a link, nothing for an ``_id``."""
    assert db_name == "articles"
    article = STORED.get(selector.get("link"))
    return [dict(article, link=selector["link"])] if article else []


@pytest.fixture
def articles():
    with patch("api.article_ops.query_couchdb", side_effect=_by_link) as query:
        yield query


@pytest.fixture
def social_export():
    """The module of ``publish_to_bluesky``, which the MCP server does not load.

    Importing it registers the tool; it is taken out again, so that the tools
    the other tests see are those the server serves.
    """
    name = "mcp_service.tools.social_export"
    module = importlib.import_module(name)
    yield module
    mcp.remove_tool("publish_to_bluesky")
    sys.modules.pop(name, None)


@pytest.fixture
def prompt(monkeypatch):
    """The prompt the model is given, with Bluesky and the documents mocked."""
    monkeypatch.setenv("BLUESKY_HANDLE", "moirai.bsky.social")
    monkeypatch.setenv("BLUESKY_APP_PASSWORD", "app-pass")
    provider = MagicMock()
    provider.create_chat_completion.return_value.choices = [
        MagicMock(message=MagicMock(content="A post."))
    ]
    with (
        patch("api.llm.factory.LLMProviderFactory.get_provider", return_value=provider),
        patch("api.bluesky_ops.post_to_bluesky", return_value="at://did/post/1"),
        patch("api.routes.post_to_bluesky", return_value="at://did/post/1"),
    ):
        yield lambda: provider.create_chat_completion.call_args.kwargs["messages"][0][
            "content"
        ]


def test_the_articles_are_asked_for_by_link_in_the_order_of_the_members(articles):
    found = articles_of_issue(ISSUE)

    assert [a["title"] for a in found] == ["Storm hits the coast", "Rivers rise inland"]
    assert [call.args[1] for call in articles.call_args_list] == [
        {"link": "https://example.com/storm"},
        {"link": "https://example.com/flood"},
    ]


def test_a_nested_issue_is_not_looked_up_as_an_article(articles):
    articles_of_issue({"members": [{"type": "issue", "id": "nested-issue"}]})

    articles.assert_not_called()


def test_a_link_is_asked_for_once_and_no_more_than_the_limit(articles):
    members = [{"type": "article", "id": "https://example.com/storm"}] * 3 + [
        {"type": "article", "id": f"https://example.com/{n}"} for n in range(20)
    ]

    articles_of_issue({"members": members}, limit=5)

    assert articles.call_count == 5
    assert articles.call_args_list[0].args[1] == {"link": "https://example.com/storm"}
    assert articles.call_args_list[1].args[1] == {"link": "https://example.com/0"}


@pytest.mark.parametrize(
    "issue",
    [{}, {"members": None}, {"members": [None, "a-string", {"type": "article"}]}],
)
def test_an_issue_without_usable_members_has_no_articles(articles, issue):
    assert articles_of_issue(issue) == []
    articles.assert_not_called()


def test_the_route_writes_the_post_from_the_issues_articles(articles, prompt):
    with (
        patch("api.auth.verify_request_auth", return_value=(True, "")),
        patch("api.routes.fetch_from_couchdb", return_value=dict(ISSUE)),
        patch("api.routes.resolve_llm_config", return_value={"provider": "ollama"}),
        patch("api.routes.update_couchdb_doc_safe"),
    ):
        res = app.test_client().post(
            "/api/issues/i1/share", json={"platform": "bluesky"}
        )

    assert res.status_code == 200
    assert "- Storm hits the coast" in prompt()
    assert "- Rivers rise inland" in prompt()
    assert "(no linked articles)" not in prompt()


def test_the_mcp_tool_writes_the_post_from_the_issues_articles(
    articles, prompt, social_export
):
    with (
        patch.object(social_export, "fetch_from_couchdb", return_value=dict(ISSUE)),
        patch.object(
            social_export, "resolve_llm_config", return_value={"provider": "ollama"}
        ),
        patch.object(social_export, "post_to_bluesky", return_value="at://did/post/1"),
        patch.object(social_export, "update_couchdb_doc_safe"),
    ):
        result = social_export.publish_to_bluesky("i1")

    assert result["status"] == "success", result
    assert "- Storm hits the coast" in prompt()
    assert "- Rivers rise inland" in prompt()


def test_an_issue_without_members_is_still_shared(articles, prompt):
    with (
        patch("api.auth.verify_request_auth", return_value=(True, "")),
        patch(
            "api.routes.fetch_from_couchdb",
            return_value={"_id": "i1", "title": "Storm", "members": []},
        ),
        patch("api.routes.resolve_llm_config", return_value={"provider": "ollama"}),
        patch("api.routes.update_couchdb_doc_safe"),
    ):
        res = app.test_client().post(
            "/api/issues/i1/share", json={"platform": "bluesky"}
        )

    assert res.status_code == 200
    assert "(no linked articles)" in prompt()
    articles.assert_not_called()
