"""Who may decide an approval request, and who may cancel a session.

A signed-in user used to be able to approve the pending destructive action
of anybody's agent, and to cancel anybody's running session. Both are now
for the agent's owner or an admin; a request without an owner is an admin's.
"""

import os
from unittest.mock import MagicMock, patch

os.environ.setdefault("ADMIN_USERNAME", "admin")
os.environ.setdefault("ADMIN_PASSWORD", "test_password")

import pytest  # noqa: E402
from flask import g  # noqa: E402

from api.extensions import limiter  # noqa: E402
from main import app  # noqa: E402
from tasks.tracing_mcp_client import TracingMCPClient  # noqa: E402


def _as(user_id: str, role: str):
    def verify():
        g.user_id = user_id
        g.user_email = f"{user_id}@example.com"
        g.user_role = role
        return True, ""

    return verify


def _redis(pending: dict) -> MagicMock:
    redis_client = MagicMock()
    redis_client.hgetall.return_value = pending
    redis_client.lrange.return_value = [b"r1"]
    redis_client.exists.return_value = False
    return redis_client


def _call(method: str, path: str, user_id: str, role: str, redis_client, session=None):
    app.config["TESTING"] = True
    session_logger = MagicMock()
    session_logger.get_session.return_value = session
    with (
        patch.object(limiter, "enabled", False),
        patch("api.auth.verify_request_auth", side_effect=_as(user_id, role)),
        patch("api.approval_routes.get_redis_client", return_value=redis_client),
        patch("api.session_routes.get_redis_client", return_value=redis_client),
        patch("api.session_routes.get_session_logger", return_value=session_logger),
        app.test_client() as client,
    ):
        return getattr(client, method)(path)


PENDING = dict([(b"request_id", b"r1"), (b"owner_user_id", b"u1")])
UNOWNED = dict([(b"request_id", b"r1"), (b"owner_user_id", b"")])
BEFORE_UPGRADE = dict(request_id="r1")


@pytest.mark.parametrize("decision", ["approve", "deny"])
@pytest.mark.parametrize(
    "pending, user_id, role, status",
    [
        (PENDING, "u1", "user", 200),
        (PENDING, "u2", "user", 403),
        (PENDING, "a1", "admin", 200),
        (UNOWNED, "u1", "user", 403),
        (UNOWNED, "a1", "admin", 200),
        (BEFORE_UPGRADE, "u1", "user", 403),
    ],
)
def test_a_request_is_decided_by_its_owner_or_an_admin(
    decision, pending, user_id, role, status
) -> None:
    redis_client = _redis(pending)
    path = "/api/approvals/r1/" + decision
    response = _call("post", path, user_id, role, redis_client)
    assert response.status_code == status
    assert redis_client.set.called is (status == 200)


@pytest.mark.parametrize(
    "user_id, role, listed", [("u1", "user", 1), ("u2", "user", 0), ("a1", "admin", 1)]
)
def test_the_list_holds_what_the_caller_may_decide(user_id, role, listed) -> None:
    response = _call("get", "/api/approvals/pending", user_id, role, _redis(PENDING))
    assert response.status_code == 200
    assert len(response.get_json()) == listed


@pytest.mark.parametrize(
    "owner, user_id, role, status",
    [
        ("u1", "u1", "user", 200),
        ("u1", "u2", "user", 403),
        (None, "u1", "user", 403),
        ("u1", "a1", "admin", 200),
        (None, "a1", "admin", 200),
    ],
)
def test_a_session_is_cancelled_by_its_owner_or_an_admin(
    owner, user_id, role, status
) -> None:
    redis_client = MagicMock()
    session = dict(session_id="s1", status="running", owner_user_id=owner)
    response = _call(
        "post", "/api/sessions/s1/cancel", user_id, role, redis_client, session
    )
    assert response.status_code == status
    assert redis_client.set.called is (status == 200)


def test_the_approval_gate_writes_the_owner_on_the_request() -> None:
    redis_client = MagicMock()
    redis_client.get.return_value = b"approved"
    client = TracingMCPClient(
        MagicMock(),
        MagicMock(),
        "s1",
        redis_client=redis_client,
        require_approval=True,
        owner_user_id="u1",
    )
    assert client._request_approval("delete_feed", dict()) == "approved"
    assert redis_client.hset.call_args.kwargs["mapping"]["owner_user_id"] == "u1"
