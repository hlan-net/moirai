"""The Issue routes follow the userspace rule (#399).

The rule is ``can_access_userspace``: everyone may use the deployment's
userspace, another one only its owner and admins.

- ``POST /api/issues`` stores the deployment's userspace. Before, the Issue
  was stored under the creating user's own id.
- ``GET /api/issues`` and ``GET /api/issues/search`` list only the Issues of
  the userspaces the caller may use, as ``GET /api/issues/<id>`` already did.
- ``POST /api/issues/<id>/share`` posts with the Issue's userspace's Bluesky
  account, so it needs that userspace too.
"""

import os
from unittest.mock import patch

import pytest

os.environ.setdefault("ADMIN_PASSWORD", "test_password")
os.environ.setdefault(
    "JWT_SECRET_KEY", "super_secret_test_key_that_is_at_least_32_chars_long"
)

from flask import g  # noqa: E402

DEFAULT = "11111111-1111-4111-8111-111111111111"
OWNED = "22222222-2222-4222-8222-222222222222"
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


def _userspaces_query(db_name, selector=None, **kwargs):
    if db_name == "userspaces" and selector == {"owner_user_id": "user-1"}:
        return [{"_id": OWNED}]
    return []


@pytest.fixture
def app():
    from main import app

    with (
        patch("api.userspace_ops.get_default_userspace", return_value=DEFAULT),
        patch("api.userspace_ops.query_couchdb", side_effect=_userspaces_query),
        patch("api.userspace_ops.get_userspace", return_value=None),
    ):
        yield app


# --- POST /api/issues ---------------------------------------------------------


def _create(app, default: str | None) -> tuple[int, dict]:
    with (
        patch("api.auth.verify_request_auth", side_effect=_as("user-1")),
        patch("api.routes.get_default_userspace", return_value=default),
        patch("api.routes.store_to_couchdb", return_value="new-id") as store,
    ):
        res = app.test_client().post("/api/issues", json=PAYLOAD)
    return res.status_code, store.call_args.args[1]


def test_an_issue_is_stored_in_the_deployments_userspace(app) -> None:
    status, doc = _create(app, DEFAULT)
    assert status == 201
    assert doc["userspace"] == DEFAULT


def test_without_a_default_the_users_own_id_is_used(app) -> None:
    status, doc = _create(app, None)
    assert status == 201
    assert doc["userspace"] == "user-1"


# --- GET /api/issues and /api/issues/search -----------------------------------


def _readable(selector: dict) -> list | None:
    """The userspaces the selector admits, or None if it does not narrow them."""
    text = repr(selector)
    if "'userspace'" not in text:
        return None
    for part in selector.get("$and", [selector]):
        for alt in part.get("$or", []):
            if "$in" in (alt.get("userspace") or {}):
                return alt["userspace"]["$in"]
    raise AssertionError(f"unexpected selector {selector}")


def _asked_by_list(app, verify) -> dict:
    with (
        patch("api.routes.check_public_read_access", return_value=True),
        patch("api.routes.verify_jwt_in_request", side_effect=verify),
        patch("api.routes.query_couchdb", return_value=[]) as query,
    ):
        app.test_client().get("/api/issues?include_automatic=true")
    asked, _paging = query.call_args.kwargs["selector"]["$and"]
    return asked


@pytest.mark.parametrize(
    "who, readable",
    [
        (_as(None), [DEFAULT]),  # public read
        (_as("user-1"), [DEFAULT, "user-1", OWNED]),
        (_as("user-2"), [DEFAULT, "user-2"]),
        (_as("admin-1", "admin"), None),
    ],
)
def test_the_list_shows_the_userspaces_the_caller_may_use(app, who, readable):
    asked = _asked_by_list(app, who)
    assert _readable(asked) == readable
    if readable is not None:
        # The legacy field counts only where `userspace` is missing, and an
        # Issue with neither stays readable, as by id.
        assert {
            "userspace": {"$exists": False},
            "namespace": {"$in": readable},
        } in asked["$or"]
        assert {
            "userspace": {"$exists": False},
            "namespace": {"$exists": False},
        } in asked["$or"]


def test_the_search_shows_the_userspaces_the_caller_may_use(app) -> None:
    with (
        patch("api.auth.verify_request_auth", side_effect=_as("user-2")),
        patch("api.routes.query_couchdb", return_value=[]) as query,
    ):
        res = app.test_client().get("/api/issues/search?q=storm")
    assert res.status_code == 200
    assert _readable(query.call_args.kwargs["selector"]) == [DEFAULT, "user-2"]


# --- POST /api/issues/<id>/share ----------------------------------------------


def test_sharing_an_issue_of_a_foreign_userspace_is_refused(app) -> None:
    foreign = {"_id": "i1", "userspace": "33333333-3333-4333-8333-333333333333"}
    with (
        patch("api.auth.verify_request_auth", side_effect=_as("user-2")),
        patch("api.routes.fetch_from_couchdb", return_value=foreign),
        patch("api.routes.get_userspace") as userspace_doc,
    ):
        res = app.test_client().post("/api/issues/i1/share", json={})
    assert res.status_code == 404
    userspace_doc.assert_not_called()  # its Bluesky account is not read


# --- GET /api/issues/<id> -----------------------------------------------------


@pytest.mark.parametrize(
    "issue, visible",
    [
        ({"_id": "i1", "namespace": "33333333-3333-4333-8333-333333333333"}, False),
        ({"_id": "i1", "namespace": DEFAULT}, True),
        ({"_id": "i1", "userspace": "user-2"}, True),  # stored without a default
        ({"_id": "i1"}, True),
    ],
)
def test_a_single_issue_follows_the_same_rule(app, issue, visible) -> None:
    with (
        patch("api.routes.check_public_read_access", return_value=True),
        patch("api.routes.verify_jwt_in_request", side_effect=_as("user-2")),
        patch("api.routes.fetch_from_couchdb", return_value=dict(issue)),
        patch("api.routes.get_default_userspace", return_value=DEFAULT),
    ):
        res = app.test_client().get("/api/issues/i1")
    assert res.status_code == (200 if visible else 404)
