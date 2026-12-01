"""The agent logic uses the Issue tools, not the removed Event aliases (#425).

Each call is checked against the signature of the tool it names, so a renamed
or removed parameter fails here instead of in a running agent. A member names
its article by link, as the stream and the cleanup read it.
"""

import inspect
import os
from unittest.mock import MagicMock, patch

os.environ.setdefault("ADMIN_PASSWORD", "test-password")

from mcp_service.tools import issues  # noqa: E402
from tasks import agent_logic  # noqa: E402

USERSPACE = "11111111-1111-4111-8111-111111111111"
CONFIG = {"name": "a", "userspace": USERSPACE, "linked_entity_id": "ev1"}
STORM = "https://a.example/storm?id=1&lang=en"
FLOOD = "https://b.example/flood"
ARTICLES = [
    {"_id": "art1", "link": STORM, "title": "Storm"},
    {"_id": "art2", "link": FLOOD, "title": "Flood"},
]


def _client(read_result: dict | None = None) -> MagicMock:
    client = MagicMock()
    client.call_tool.return_value = read_result or {"status": "success", "data": {}}
    return client


def _calls(client: MagicMock) -> list[tuple[str, dict]]:
    calls = []
    for call in client.call_tool.call_args_list:
        name, kwargs = call.args[0], call.kwargs
        # The tool exists and takes exactly these arguments.
        inspect.signature(getattr(issues, name)).bind(**kwargs)
        calls.append((name, kwargs))
    return calls


def test_a_new_event_is_created_with_create_issue():
    client = _client()
    with patch.object(
        agent_logic,
        "_call_llm",
        return_value='{"should_create": true, "name": "Storm", "description": "D"}',
    ):
        agent_logic.create_event_from_articles(CONFIG, client, new_articles=ARTICLES)

    [(name, kwargs)] = _calls(client)
    assert name == "create_issue"
    assert kwargs["kind"] == "event"
    assert kwargs["title"] == "Storm"
    assert kwargs["members"] == [
        {"type": "article", "id": STORM},
        {"type": "article", "id": FLOOD},
    ]


def test_articles_are_added_with_read_and_update_issue():
    event = {"title": "Storm", "description": "D", "members": []}
    client = _client({"status": "success", "data": event})
    with patch.object(
        agent_logic, "_call_llm", return_value='{"relevant_ids": ["art2"]}'
    ):
        agent_logic.add_articles_to_event(CONFIG, client, new_articles=ARTICLES)

    calls = _calls(client)
    assert [name for name, _ in calls] == ["read_issue", "update_issue"]
    assert calls[0][1]["issue_id"] == "ev1"
    assert calls[1][1]["issue_id"] == "ev1"
    assert calls[1][1]["add_members"] == [{"type": "article", "id": FLOOD}]


def test_members_already_in_the_event_are_not_offered():
    event = {"title": "Storm", "members": [{"type": "article", "id": STORM}]}
    client = _client({"status": "success", "data": event})
    with patch.object(
        agent_logic, "_call_llm", return_value='{"relevant_ids": ["art2"]}'
    ) as llm:
        agent_logic.add_articles_to_event(CONFIG, client, new_articles=ARTICLES)

    prompt = llm.call_args.args[0]
    assert "[art2]" in prompt
    assert "[art1]" not in prompt


def test_members_by_document_id_from_before_are_not_offered():
    """Events made before #425 name their articles by document id."""
    event = {"title": "Storm", "members": [{"type": "article", "id": "art1"}]}
    client = _client({"status": "success", "data": event})
    with patch.object(
        agent_logic, "_call_llm", return_value='{"relevant_ids": ["art2"]}'
    ) as llm:
        agent_logic.add_articles_to_event(CONFIG, client, new_articles=ARTICLES)

    prompt = llm.call_args.args[0]
    assert "[art2]" in prompt
    assert "[art1]" not in prompt


def test_ids_the_llm_was_not_shown_are_not_added():
    event = {"title": "Storm", "members": [{"type": "article", "id": STORM}]}
    client = _client({"status": "success", "data": event})
    with patch.object(
        agent_logic,
        "_call_llm",
        return_value='{"relevant_ids": ["art1", "made-up", "art2", "art2"]}',
    ):
        agent_logic.add_articles_to_event(CONFIG, client, new_articles=ARTICLES)

    [_, (name, kwargs)] = _calls(client)
    assert name == "update_issue"
    assert kwargs["add_members"] == [{"type": "article", "id": FLOOD}]


def test_staleness_reads_the_event_with_read_issue():
    client = _client({"status": "success", "data": {}})
    agent_logic.check_event_staleness(CONFIG, client)

    [(name, kwargs)] = _calls(client)
    assert name == "read_issue"
    assert kwargs["issue_id"] == "ev1"
