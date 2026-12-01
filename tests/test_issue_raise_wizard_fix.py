"""
Test for the Issue Raise Wizard fix (Bug: Missing premises parameter, now members).

Verifies that:
1. Context preamble for articles says how to create an Issue with create_issue
2. Article ID is passed to the context as the Issue's member
"""

import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from api.chat_routes import _build_article_context_lines, _build_context_preamble


def test_article_context_includes_create_issue_instruction():
    """Article context lines say how to create an Issue of the article."""
    entity_data = {
        "_id": "article-123",
        "title": "Breaking News",
        "published": "2024-03-13",
        "feed_title": "Tech News",
        "language": "en",
        "description": "Some article content",
        "issues": [],
    }

    lines = _build_article_context_lines(entity_data)
    context_text = "\n".join(lines)

    assert "create_issue" in context_text
    assert "kind='event'" in context_text
    assert "{'type': 'article', 'id': 'article-123'}" in context_text


def test_the_article_member_is_its_link():
    """A member names its article by link, unescaped."""
    link = "https://a.example/story?id=1&lang=en"
    lines = _build_article_context_lines({"_id": "abc123", "link": link})

    assert f"{{'type': 'article', 'id': '{link}'}}" in "\n".join(lines)


def test_an_apostrophe_in_the_link_is_quoted():
    link = "https://a.example/o'reilly"
    lines = _build_article_context_lines({"link": link})

    assert f"""{{'type': 'article', 'id': "{link}"}}""" in "\n".join(lines)


def test_context_preamble_includes_issue_creation_guidance():
    """Test that context preamble for articles includes issue creation guidance."""
    context = {
        "type": "article",
        "entity_id": "article-456",
        "entity_data": {
            "_id": "article-456",
            "title": "Important Article",
            "published": "2024-03-13",
            "feed_title": "News Source",
            "language": "en",
            "description": "Article summary",
            "issues": [],
        },
    }

    preamble = _build_context_preamble(context)

    assert "use the create_issue tool with kind 'event'" in preamble
    assert "{'type': 'article', 'id': <the Context entity_id above>}" in preamble
    assert "add_event" not in preamble


def test_context_preamble_for_non_article_unchanged():
    """Test that non-article context is not affected."""
    context = {
        "type": "issue",
        "entity_id": "issue-123",
        "entity_data": {
            "_id": "issue-123",
            "title": "Some Issue",
            "description": "Issue description",
            "kind": "event",
            "status": "active",
            "members": [],
        },
    }

    preamble = _build_context_preamble(context)

    # The issue context does not repeat the article's issue creation guidance
    assert "create an Issue from this article" not in preamble
