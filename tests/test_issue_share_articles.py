"""The post of a shared Issue is written from the Issue's articles (#473).

An Issue names its articles by their links, while an article document's
``_id`` is a hash. The route and the MCP tool looked the articles up by
``_id``, found none, and the prompt said "(no linked articles)".

Members are appended over time and articles expire, so the newest members
are looked up first, with a bounded number of lookups (#482).
"""

import os
from unittest.mock import MagicMock, patch

os.environ.setdefault(
    "JWT_SECRET_KEY", "super_secret_test_key_that_is_at_least_32_chars_long"
)
os.environ.setdefault("ADMIN_USERNAME", "admin")
os.environ.setdefault("ADMIN_PASSWORD", "test_password_123")

import pytest  # noqa: E402
from flask import g  # noqa: E402

from api.article_ops import LOOKUPS_PER_ARTICLE, articles_of_issue  # noqa: E402
from main import app  # noqa: E402
from mcp_service.core import mcp  # noqa: E402
from mcp_service.local_client import InProcessMCPClient  # noqa: E402
from mcp_service.tools import social_export  # noqa: E402  (registers the tool)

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


def _as_admin():
    """Sharing an Issue is an admin's since #474."""
    g.user_id = "admin-1"
    g.user_role = "admin"
    return True, ""


def test_the_articles_are_asked_for_by_link_and_returned_in_member_order(articles):
    found = articles_of_issue(ISSUE)

    assert [a["title"] for a in found] == ["Storm hits the coast", "Rivers rise inland"]
    assert [call.args[1] for call in articles.call_args_list] == [
        {"link": "https://example.com/flood"},
        {"link": "https://example.com/storm"},
    ]


def test_a_nested_issue_is_not_looked_up_as_an_article(articles):
    articles_of_issue({"members": [{"type": "issue", "id": "nested-issue"}]})

    articles.assert_not_called()


def _members(count):
    return [{"type": "article", "id": f"https://example.com/{n}"} for n in range(count)]


def _stored(links):
    """CouchDB holding the articles of *links* only; the rest have expired."""

    def query(db_name, selector, **kwargs):
        link = selector["link"]
        return [{"link": link, "title": link}] if link in links else []

    return query


def test_when_the_oldest_articles_have_expired_the_newest_are_returned(articles):
    members = _members(15)
    articles.side_effect = _stored({m["id"] for m in members[10:]})

    found = articles_of_issue({"members": members})

    assert [a["link"] for a in found] == [m["id"] for m in members[10:]]


def test_the_newest_ten_are_returned_in_member_order(articles):
    members = _members(25)
    articles.side_effect = _stored({m["id"] for m in members})

    found = articles_of_issue({"members": members})

    assert [a["link"] for a in found] == [m["id"] for m in members[15:]]
    assert articles.call_count == 10


def test_the_lookups_are_bounded_when_nothing_is_found(articles):
    articles.side_effect = _stored(set())

    assert articles_of_issue({"members": _members(100)}) == []
    assert articles.call_count == LOOKUPS_PER_ARTICLE * 10


def test_a_link_is_asked_for_once_and_no_more_than_the_limit(articles):
    members = (
        _members(20) + [{"type": "article", "id": "https://example.com/storm"}] * 3
    )
    articles.side_effect = _stored({m["id"] for m in members})

    found = articles_of_issue({"members": members}, limit=5)

    assert articles.call_count == 5
    assert [call.args[1]["link"] for call in articles.call_args_list] == [
        "https://example.com/storm",
        "https://example.com/19",
        "https://example.com/18",
        "https://example.com/17",
        "https://example.com/16",
    ]
    assert [a["link"] for a in found][-1] == "https://example.com/storm"


def test_a_repeated_link_does_not_use_up_the_bound(articles):
    members = _members(1) + [{"type": "article", "id": "https://example.com/gone"}] * 50
    articles.side_effect = _stored({"https://example.com/0"})

    found = articles_of_issue({"members": members})

    assert [a["link"] for a in found] == ["https://example.com/0"]
    assert articles.call_count == 2


@pytest.mark.parametrize(
    "issue",
    [{}, {"members": None}, {"members": [None, "a-string", {"type": "article"}]}],
)
def test_an_issue_without_usable_members_has_no_articles(articles, issue):
    assert articles_of_issue(issue) == []
    articles.assert_not_called()


def test_the_route_writes_the_post_from_the_issues_articles(articles, prompt):
    with (
        patch("api.auth.verify_request_auth", side_effect=_as_admin),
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


def test_the_mcp_tool_writes_the_post_from_the_issues_articles(articles, prompt):
    with (
        patch.object(social_export, "fetch_from_couchdb", return_value=dict(ISSUE)),
        patch.object(
            social_export, "resolve_llm_config", return_value={"provider": "ollama"}
        ),
        patch.object(social_export, "post_to_bluesky", return_value="at://did/post/1"),
        patch.object(social_export, "update_couchdb_doc_safe"),
    ):
        result = InProcessMCPClient(mcp).call_tool("publish_to_bluesky", issue_id="i1")

    assert result["status"] == "success", result
    assert "- Storm hits the coast" in prompt()
    assert "- Rivers rise inland" in prompt()


def test_an_issue_without_members_is_still_shared(articles, prompt):
    with (
        patch("api.auth.verify_request_auth", side_effect=_as_admin),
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
