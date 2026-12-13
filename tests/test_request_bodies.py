"""A body that is not a JSON object is a 400, not a 500.

The routes read the body with `Model(**request.json)` or `request.json.get()`,
which raise on a list, a string or null.
"""

import os
from unittest.mock import patch

os.environ.setdefault("ADMIN_USERNAME", "admin")
os.environ.setdefault("ADMIN_PASSWORD", "test_password")

import pytest  # noqa: E402
from flask import g  # noqa: E402

from api.extensions import limiter  # noqa: E402
from main import app  # noqa: E402


def _as_admin():
    g.user_id = "admin-1"
    g.user_email = "admin@example.com"
    g.user_role = "admin"
    return True, ""


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(limiter, "enabled", False)
    app.config["TESTING"] = True
    stored = dict(_id="f1", _rev="1-a", user_id="admin-1", url="https://example.com")
    with (
        patch("api.auth.verify_request_auth", side_effect=_as_admin),
        patch("api.routes.fetch_from_couchdb", return_value=stored),
        patch("api.chat_routes.fetch_from_couchdb", return_value=stored),
        patch("api.routes.update_couchdb_doc") as update,
        patch("api.routes.store_to_couchdb") as store,
        patch("api.chat_routes.update_couchdb_doc") as chat_store,
        app.test_client() as test_client,
    ):
        yield test_client
        update.assert_not_called()
        store.assert_not_called()
        chat_store.assert_not_called()


@pytest.mark.parametrize(
    "method, path",
    [
        ("post", "/api/issues"),
        ("put", "/api/config"),
        ("put", "/api/feeds/f1"),
        ("post", "/api/chat"),
        ("post", "/api/chat/history"),
        ("put", "/api/chat/history/s1"),
    ],
)
@pytest.mark.parametrize("body", [["a"], "text", None, 7])
def test_a_body_that_is_not_an_object_is_refused(client, method, path, body) -> None:
    response = getattr(client, method)(path, json=body)

    assert response.status_code == 400
