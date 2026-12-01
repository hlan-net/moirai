"""The context preamble of a conversation about an article or an Issue.

An article context tells the model to use add_event with the article's id
(and not create_issue, which needs members); an Issue context does not.
"""

from api.chat_routes import _build_article_context_lines, _build_context_preamble


def test_article_context_includes_add_event_instruction():
    """Test that article context lines include add_event instruction with article ID."""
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

    # Verify add_event instruction is present
    assert "add_event" in context_text, "add_event tool not mentioned in context"
    assert "article-123" in context_text, "Article ID not included in context"
    assert "article_links" in context_text, "article_links parameter not mentioned"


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

    # Verify guidance is present
    assert "add_event" in preamble, "add_event tool not mentioned in preamble"
    assert (
        "create_issue" in preamble
    ), "create_issue warning not in preamble (should tell agent NOT to use it)"
    assert (
        "Use the add_event tool" in preamble
    ), "Clear instruction for add_event missing"
    assert "article_links" in preamble, "article_links parameter not mentioned"


def test_context_preamble_for_non_article_unchanged():
    """An Issue context carries no add_event guidance."""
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

    # Should not include add_event guidance for issue context
    assert (
        "add_event" not in preamble
    ), "add_event guidance should not be in issue context"
    assert (
        "Create a new Issue" not in preamble.lower() or "contextual chat" in preamble
    ), "Issue context should not repeat issue creation instructions"
