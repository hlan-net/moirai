"""The flag and the conversation of an automatic Event (#378).

The stream carries, for an Event of the grouping, its mark and how many
publishers report it, so the page can show both on the flag. A conversation
about such an Event gets its articles' titles and summaries, read from the
database by the cap the issue agents use.
"""

import os
import xml.etree.ElementTree as ET
from unittest.mock import patch

os.environ.setdefault(
    "JWT_SECRET_KEY", "super_secret_test_key_that_is_at_least_32_chars_long"
)
os.environ.setdefault("ADMIN_USERNAME", "admin")
os.environ.setdefault("ADMIN_PASSWORD", "test_password_123")

import pytest  # noqa: E402
import requests  # noqa: E402
from flask import g  # noqa: E402

from api import chat_routes, enrichment  # noqa: E402
from api.rss_ops import MOIRAI_RSS_NS, generate_rss_item_xml  # noqa: E402
from main import app  # noqa: E402

USERSPACE = "11111111-1111-1111-1111-111111111111"
ARTICLE = {
    "_id": "a1",
    "title": "Storm hits the coast",
    "link": "https://example.com/storm",
    "summary": "S",
    "published": "2026-11-30T08:00:00+00:00",
    "feed_url": "https://example.com/rss",
    "section": "main",
}


# --- the stream -----------------------------------------------------------------


def _event_category(issue: dict) -> ET.Element:
    xml = (
        f'<rss xmlns:moirai="{MOIRAI_RSS_NS}">'
        f"{generate_rss_item_xml({**ARTICLE, 'issues': [issue]}, {}, lambda s: __import__('datetime').datetime.fromisoformat(s))}"
        "</rss>"
    )
    (category,) = [
        c
        for c in ET.fromstring(xml).find("item").findall("category")
        if c.get("domain") == "event"
    ]
    return category


def _attr(category: ET.Element, name: str) -> str | None:
    return category.get(f"{{{MOIRAI_RSS_NS}}}{name}")


def test_an_automatic_event_carries_its_mark_and_sources_in_the_stream() -> None:
    category = _event_category(
        {
            "id": "event-1",
            "title": "Storm",
            "kind": "event",
            "origin": "event_group",
            "sources": 3,
        }
    )

    assert category.text == "Storm"
    assert _attr(category, "id") == "event-1"
    assert _attr(category, "origin") == "event_group"
    assert _attr(category, "sources") == "3"


def test_an_event_made_by_somebody_carries_neither() -> None:
    category = _event_category(
        {"id": "ev-1", "title": "Storm", "kind": "event", "origin": None}
    )

    assert _attr(category, "origin") is None
    assert _attr(category, "sources") is None


def test_a_source_count_that_is_not_a_number_is_left_out() -> None:
    category = _event_category(
        {"id": "e", "title": "S", "origin": "event_group", "sources": '1" x="'}
    )

    assert _attr(category, "origin") == "event_group"
    assert _attr(category, "sources") is None


# --- the articles of the conversation ----------------------------------------------


def _member(n: int, publisher: str, day: int) -> dict:
    return {
        "id": f"a{n}",
        "link": f"https://{publisher}/{n}",
        "publisher": publisher,
        "published": f"2026-11-{day:02d}T08:00:00+00:00",
    }


def _event_issue(members: list[dict], **fields) -> dict:
    return {
        "_id": "event-1",
        "type": "issue",
        "userspace": USERSPACE,
        "origin": "event_group",
        "title": "Storm",
        "event": {"articles": members},
        **fields,
    }


def _article_doc(member_id: str) -> dict:
    n = member_id[1:]
    return {
        "_id": member_id,
        "title": f"Title {n}",
        "summary": f"<p>Summary {n}</p>",
    }


ISSUE_CONTEXT = {"type": "issue", "entity_id": "event-1"}


def _read(issue, *, context=ISSUE_CONTEXT, docs=None):
    with (
        patch("api.chat_routes.fetch_from_couchdb", return_value=issue) as fetch,
        patch(
            "api.chat_routes.fetch_docs_by_ids",
            side_effect=lambda db, ids, raise_on_error=False: [
                _article_doc(i) for i in ids if docs is None or i in docs
            ],
        ) as by_ids,
    ):
        event = chat_routes._event_articles(context)
    return event, fetch, by_ids


def test_the_articles_are_read_earliest_first_and_capped() -> None:
    members = [_member(n, f"p{n % 3}.example", 1 + n % 28) for n in range(30)]

    event, fetch, by_ids = _read(_event_issue(members))

    fetch.assert_called_once_with("issues", "event-1")
    (call,) = by_ids.call_args_list
    assert call.args[0] == "articles"
    assert len(call.args[1]) == chat_routes.EVENT_CONTEXT_ARTICLES == 20
    published = [a["published"] for a in event["articles"]]
    assert published == sorted(published)
    assert event["total"] == 30
    assert event["sources"] == 3


def test_an_article_that_expired_is_left_out() -> None:
    members = [_member(1, "a.example", 1), _member(2, "b.example", 2)]

    event, *_ = _read(_event_issue(members), docs={"a2"})

    assert [a["title"] for a in event["articles"]] == ["Title 2"]
    assert event["total"] == 2


def test_nothing_is_read_for_an_issue_somebody_made() -> None:
    event, _, by_ids = _read(_event_issue([_member(1, "a.example", 1)], origin=None))

    assert event is None
    by_ids.assert_not_called()


def test_the_articles_are_read_whatever_the_stored_userspace() -> None:
    """One shared space (#438): an Event stored under any userspace, or none."""
    for userspace in ("33333333-3333-4333-8333-333333333333", None):
        event, _, by_ids = _read(
            _event_issue([_member(1, "a.example", 1)], userspace=userspace)
        )
        assert event["total"] == 1
        by_ids.assert_called_once()


def test_nothing_is_read_for_another_context_or_a_strange_id() -> None:
    for context in (
        {"type": "article", "entity_id": "event-1"},
        {"type": "issue", "entity_id": "../_all_docs"},
        {"type": "issue"},
        None,
    ):
        event, fetch, _ = _read(_event_issue([]), context=context)
        assert event is None
        fetch.assert_not_called()


def test_the_lines_name_source_and_time_and_cap_the_text() -> None:
    event = {
        "articles": [
            {
                "title": "T" * 400,
                "summary": "<b>" + "S" * 400 + "</b>",
                "publisher": "example.com",
                "published": "2026-11-30T08:00:00+00:00",
            }
        ],
        "total": 4,
        "sources": 3,
    }

    lines = chat_routes._build_event_article_lines(event)

    assert "4 article(s) from 3 publisher(s)" in lines[0]
    assert "can be wrong" in lines[0]
    assert lines[1] == "Its articles, earliest first (1 of 4):"
    line = lines[2]
    assert line.startswith("- [example.com, 2026-11-30T08:00:00+00:00] TTT")
    assert "<b>" not in line
    title, summary = line.split("] ", 1)[1].split(" — ")
    assert len(title) == len(summary) == chat_routes.EVENT_CONTEXT_CHARS


def test_the_preamble_of_an_issue_holds_the_event_lines() -> None:
    context = {
        "type": "issue",
        "entity_id": "event-1",
        "entity_data": {"title": "Storm", "kind": "event"},
    }
    event = {
        "articles": [
            {"title": "Storm", "summary": "", "publisher": "a.example", "published": ""}
        ],
        "total": 1,
        "sources": 1,
    }

    with_event = chat_routes._build_context_preamble(context, event)
    without = chat_routes._build_context_preamble(context)

    assert "- [a.example, unknown] Storm" in with_event
    assert "grouped automatically" in with_event
    assert "grouped automatically" not in without


def test_the_chat_route_gives_the_agent_the_event_it_read() -> None:
    read = {"articles": [], "total": 2, "sources": 2}

    def as_user():
        g.user_id = "u1"
        g.user_role = "user"
        return True, ""

    with (
        patch("api.auth.verify_request_auth", side_effect=as_user),
        patch(
            "api.chat_routes.resolve_llm_config",
            return_value={"provider": "ollama", "model": "m"},
        ),
        patch("api.chat_routes._event_articles", return_value=read) as articles,
        patch("api.chat_routes.run_agent_sync", return_value={"response": "ok"}) as run,
    ):
        res = app.test_client().post(
            "/api/chat",
            json={
                "message": "What do the sources say?",
                "context": {"type": "issue", "entity_id": "event-1"},
            },
        )

    assert res.status_code == 200
    articles.assert_called_once_with({"type": "issue", "entity_id": "event-1"})
    assert run.call_args.args[-1] is read


def test_a_failed_article_read_raises_instead_of_giving_no_articles() -> None:
    """The chat route then goes on without the Event lines."""
    calls = []

    def fail(db_name, ids, raise_on_error=False):
        calls.append(raise_on_error)
        if raise_on_error:
            raise requests.exceptions.ConnectionError("down")
        return []

    with (
        patch(
            "api.chat_routes.fetch_from_couchdb",
            return_value=_event_issue([_member(1, "a.example", 1)]),
        ),
        patch("api.chat_routes.fetch_docs_by_ids", side_effect=fail),
        pytest.raises(requests.exceptions.ConnectionError),
    ):
        chat_routes._event_articles(ISSUE_CONTEXT)

    assert calls == [True]


def test_the_chat_route_goes_on_when_the_event_cannot_be_read() -> None:
    def as_user():
        g.user_id = "u1"
        g.user_role = "user"
        return True, ""

    with (
        patch("api.auth.verify_request_auth", side_effect=as_user),
        patch(
            "api.chat_routes.resolve_llm_config",
            return_value={"provider": "ollama", "model": "m"},
        ),
        patch(
            "api.chat_routes._event_articles",
            side_effect=requests.exceptions.ConnectionError("down"),
        ),
        patch("api.chat_routes.run_agent_sync", return_value={"response": "ok"}) as run,
    ):
        res = app.test_client().post(
            "/api/chat",
            json={
                "message": "Hi",
                "context": {"type": "issue", "entity_id": "event-1"},
            },
        )

    assert res.status_code == 200
    assert run.call_args.args[-1] is None


def test_a_damaged_publisher_is_skipped_as_the_view_skips_it() -> None:
    members = [
        _member(1, "a.example", 1),
        {**_member(2, "b.example", 2), "publisher": ["not", "a", "string"]},
        {**_member(3, "c.example", 3), "publisher": {"x": 1}},
        {**_member(4, "d.example", 4), "publisher": ""},
    ]

    event, *_ = _read(_event_issue(members))

    assert event["sources"] == 1
    assert event["total"] == 4
    assert [a["publisher"] for a in event["articles"]] == ["a.example", "", "", ""]


def test_a_copy_of_another_publishers_text_is_not_a_source() -> None:
    members = [
        _member(1, "hs.fi", 1),
        {**_member(2, "aamulehti.fi", 2), "copy_of": "1"},
        _member(3, "yle.fi", 3),
    ]

    event, *_ = _read(_event_issue(members))

    assert event["sources"] == 2
    assert event["total"] == 3
    assert enrichment._source_count(_event_issue(members)) == 2
