"""The MCP server serves ``publish_to_bluesky``, for admins (#475).

The tool was defined but its module was never imported by the server. It posts
in public from the deployment's account, so an MCP caller must be an admin;
agents inside the server have no caller and may call it.
"""

import asyncio
import os
from contextlib import contextmanager
from unittest.mock import MagicMock, patch

os.environ.setdefault("ADMIN_PASSWORD", "test-password")

import pytest  # noqa: E402

from api.bluesky_ops import IssuePostProposal  # noqa: E402
from mcp_service import main  # noqa: E402,F401  (imports the tool modules)
from mcp_service.caller import reset_caller, set_caller  # noqa: E402
from mcp_service.core import EXPERIMENTAL_NOTE, mcp  # noqa: E402
from mcp_service.local_client import InProcessMCPClient  # noqa: E402
from mcp_service.tools import social_export  # noqa: E402

USER = {"sub": "user-1", "role": "user"}
ADMIN = {"sub": "admin-1", "role": "admin"}
ISSUE = {"_id": "i1", "title": "Storm", "members": []}


@contextmanager
def caller(payload: dict | None):
    token = set_caller(payload)
    try:
        yield
    finally:
        reset_caller(token)


@pytest.fixture
def backend(monkeypatch):
    """Bluesky, the model and CouchDB mocked; nothing leaves the process."""
    monkeypatch.setenv("BLUESKY_HANDLE", "moirai.bsky.social")
    monkeypatch.setenv("BLUESKY_APP_PASSWORD", "app-pass")
    with (
        patch.object(social_export, "fetch_from_couchdb", return_value=dict(ISSUE)),
        patch.object(social_export, "articles_of_issue", return_value=[]),
        patch.object(social_export, "resolve_llm_config", return_value={}),
        patch.object(
            social_export,
            "propose_issue_post_text",
            return_value=IssuePostProposal("A post.", True),
        ) as generate,
        patch.object(
            social_export, "post_to_bluesky", return_value="at://did:plc:x/post/1"
        ) as post,
        patch.object(social_export, "record_issue_share") as update,
    ):
        yield {"generate": generate, "post": post, "update": update}


def _call(**kwargs):
    return InProcessMCPClient(mcp).call_tool("publish_to_bluesky", **kwargs)


def test_the_server_lists_the_tool_as_experimental():
    tools = {t.name: t for t in asyncio.run(mcp.list_tools())}

    assert "publish_to_bluesky" in tools
    description = tools["publish_to_bluesky"].description
    assert description.startswith(EXPERIMENTAL_NOTE)
    assert "Admin only" in description
    assert "nobody reviews" in description


def test_a_caller_who_is_not_an_admin_is_refused_and_nothing_is_posted(backend):
    with caller(USER):
        result = _call(issue_id="i1")

    assert result["status"] == "error"
    assert result["error_code"] == "PERMISSION_DENIED"
    backend["generate"].assert_not_called()
    backend["post"].assert_not_called()
    backend["update"].assert_not_called()


@pytest.mark.parametrize("who", [ADMIN, None], ids=["admin", "agent-in-process"])
def test_an_admin_or_an_agent_posts_and_the_issue_records_it(backend, who):
    with caller(who):
        result = _call(issue_id="i1")

    assert result["status"] == "success", result
    assert result["data"]["post_uri"] == "at://did:plc:x/post/1"
    backend["post"].assert_called_once_with("moirai.bsky.social", "app-pass", "A post.")
    backend["update"].assert_called_once()
    claim, uri = backend["update"].call_args.args
    assert (claim.doc["_id"], uri) == ("i1", "at://did:plc:x/post/1")


def test_without_credentials_the_tool_gives_a_validation_error(backend, monkeypatch):
    monkeypatch.delenv("BLUESKY_HANDLE")
    monkeypatch.delenv("BLUESKY_APP_PASSWORD")

    with caller(ADMIN):
        result = _call(issue_id="i1")

    assert result["status"] == "error"
    assert result["error_code"] == "VALIDATION_ERROR"
    assert "BLUESKY_HANDLE" in result["message"]
    backend["post"].assert_not_called()
    backend["update"].assert_not_called()


def test_a_failed_post_is_not_retried_by_the_agent_runtime(backend):
    """A post whose answer was lost may be public: one attempt, no more (#475)."""
    from tasks.tracing_mcp_client import TracingMCPClient

    backend["post"].side_effect = TimeoutError("no answer")

    client = TracingMCPClient(InProcessMCPClient(mcp), MagicMock(), "session-1")
    result = client.call_tool("publish_to_bluesky", issue_id="i1")

    assert backend["post"].call_count == 1
    assert result["status"] == "error"
    assert result["retryable"] is False
    assert "may still have been published" in result["message"]
    backend["update"].assert_not_called()


def test_a_post_that_could_not_be_recorded_is_not_reported_as_plain_success(backend):
    backend["update"].return_value = False

    with caller(ADMIN):
        result = _call(issue_id="i1")

    assert result["status"] != "success"
    assert result["data"]["post_uri"] == "at://did:plc:x/post/1"
    assert "Do not post it again" in result["message"]
