"""The Issue routes without a userspace (#438).

Moirai is one shared space: whoever may read at all reads every Issue, and
nothing is stored or filtered by userspace. Issues stored with a userspace
by an earlier release, of any value, are read as the others.

- ``POST /api/issues`` stores no userspace.
- ``GET /api/issues``, ``GET /api/issues/search`` and ``GET /api/issues/<id>``
  do not narrow by userspace.
- ``POST /api/issues/<id>/share`` posts with the deployment's Bluesky
  account, from ``BLUESKY_HANDLE`` and ``BLUESKY_APP_PASSWORD``.
"""

import os
from unittest.mock import patch

import pytest

os.environ.setdefault("ADMIN_PASSWORD", "test_password")
os.environ.setdefault(
    "JWT_SECRET_KEY", "super_secret_test_key_that_is_at_least_32_chars_long"
)

from flask import g  # noqa: E402

from api.bluesky_ops import IssuePostProposal  # noqa: E402

FOREIGN = "33333333-3333-4333-8333-333333333333"
PAYLOAD = {
    "title": "Storm",
    "description": "A storm over the coast",
    "article_links": ["https://a.example/1"],
}


def _as(user_id: str | None, role: str = "user"):
    def verify():
        if user_id is None:
            return False, "Token is missing"
        g.user_id = user_id
        g.user_role = role
        return True, ""

    return verify


@pytest.fixture
def app():
    from main import app

    return app


def test_an_issue_is_stored_without_a_userspace(app) -> None:
    with (
        patch("api.auth.verify_request_auth", side_effect=_as("user-1")),
        patch(
            "api.routes.store_to_couchdb",
            return_value={"ok": True, "id": "new-id", "rev": "1-abc"},
        ) as store,
    ):
        res = app.test_client().post("/api/issues", json=PAYLOAD)

    assert res.status_code == 201
    # The id itself, not CouchDB's whole answer.
    assert res.get_json()["issue_id"] == "new-id"
    assert "userspace" not in store.call_args.args[1]


@pytest.mark.parametrize(
    "who", [_as(None), _as("user-2"), _as("admin-1", "admin")], ids=str
)
def test_the_list_does_not_narrow_by_userspace(app, who) -> None:
    with (
        patch("api.routes.check_public_read_access", return_value=True),
        patch("api.routes.verify_jwt_in_request", side_effect=who),
        patch("api.routes.query_couchdb", return_value=[]) as query,
    ):
        res = app.test_client().get("/api/issues?include_automatic=true")

    assert res.status_code == 200
    assert "userspace" not in repr(query.call_args.kwargs["selector"])


def test_the_search_does_not_narrow_by_userspace(app) -> None:
    with (
        patch("api.auth.verify_request_auth", side_effect=_as("user-2")),
        patch("api.routes.query_couchdb", return_value=[]) as query,
    ):
        res = app.test_client().get("/api/issues/search?q=storm")

    assert res.status_code == 200
    assert "userspace" not in repr(query.call_args.kwargs["selector"])


@pytest.mark.parametrize(
    "issue",
    [
        {"_id": "i1", "userspace": FOREIGN},
        {"_id": "i1", "userspace": "user-9"},
        {"_id": "i1"},
    ],
    ids=["another-userspace", "a-users-own-id", "none"],
)
def test_a_single_issue_is_read_whatever_its_stored_userspace(app, issue) -> None:
    with (
        patch("api.routes.check_public_read_access", return_value=True),
        patch("api.routes.verify_jwt_in_request", side_effect=_as("user-2")),
        patch("api.routes.fetch_from_couchdb", return_value=dict(issue)),
    ):
        res = app.test_client().get("/api/issues/i1")

    assert res.status_code == 200


def test_the_nested_issues_are_listed_whatever_their_stored_userspace(app) -> None:
    parent = {"_id": "p", "members": [{"type": "issue", "id": "c"}]}
    child = {"_id": "c", "title": "Child", "userspace": FOREIGN}
    with (
        patch("api.routes.check_public_read_access", return_value=True),
        patch("api.routes.fetch_from_couchdb", return_value=parent),
        patch("api.routes.query_couchdb", return_value=[child]),
    ):
        res = app.test_client().get("/api/issues/p?expand=issues")

    assert res.status_code == 200
    assert [n["id"] for n in res.get_json()["nested_issues"]] == ["c"]


def _share(app, monkeypatch, handle: str, password: str):
    monkeypatch.setenv("BLUESKY_HANDLE", handle)
    monkeypatch.setenv("BLUESKY_APP_PASSWORD", password)
    with (
        patch("api.auth.verify_request_auth", side_effect=_as("admin-2", "admin")),
        patch(
            "api.routes.fetch_from_couchdb",
            return_value={"_id": "i1", "userspace": FOREIGN, "members": []},
        ),
        patch("api.routes.resolve_llm_config", return_value={}),
        patch(
            "api.routes.propose_issue_post_text",
            return_value=IssuePostProposal("Storm", True),
        ),
        patch("api.routes.post_to_bluesky", return_value="at://did/post/1") as post,
        patch("api.routes.update_couchdb_doc_safe"),
    ):
        res = app.test_client().post(
            "/api/issues/i1/share", json={"platform": "bluesky"}
        )
    return res, post


def test_sharing_posts_with_the_deployments_bluesky_account(app, monkeypatch) -> None:
    res, post = _share(app, monkeypatch, "moirai.bsky.social", "app-pass")

    assert res.status_code == 200
    post.assert_called_once_with("moirai.bsky.social", "app-pass", "Storm")


def test_sharing_without_an_account_in_the_environment_is_refused(
    app, monkeypatch
) -> None:
    res, post = _share(app, monkeypatch, "", "")

    assert res.status_code == 400
    assert res.get_json()["error"] == "Bluesky credentials not configured"
    post.assert_not_called()
