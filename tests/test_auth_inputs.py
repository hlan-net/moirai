"""What the auth routes do with input that is not what they expect.

The email of a sign-in goes into a Mango selector, so it must be a string:
an object in its place would be read as an operator and match any user.
"""

import os
from unittest.mock import patch

os.environ.setdefault("ADMIN_USERNAME", "admin")
os.environ.setdefault("ADMIN_PASSWORD", "test_password")

import pytest  # noqa: E402

from api import auth_utils  # noqa: E402
from api.auth import create_access_token  # noqa: E402
from api.extensions import limiter  # noqa: E402
from main import app  # noqa: E402


@pytest.fixture
def client(monkeypatch):
    # These tests are about the input; the sign-in rate limit would count
    # them together with the requests of the other test files.
    monkeypatch.setattr(limiter, "enabled", False)
    app.config["TESTING"] = True
    with app.test_client() as test_client:
        yield test_client


@pytest.mark.parametrize(
    "body",
    [
        {"email": {"$gt": None}, "password": "a-long-password"},
        {"email": ["a@example.com"], "password": "a-long-password"},
        {"email": "a@example.com", "password": {"$ne": ""}},
        {"email": "a@example.com"},
        ["a@example.com", "a-long-password"],
        None,
    ],
)
def test_login_refuses_what_is_not_two_strings_without_asking_the_database(
    client, body
) -> None:
    with patch("api.auth.get_user_by_email") as get_user:
        response = client.post("/api/auth/login", json=body)

    assert response.status_code == 401
    get_user.assert_not_called()


def test_login_of_a_user_without_a_password_hash_is_refused(client) -> None:
    user = {"_id": "u1", "email": "a@example.com"}
    with patch("api.auth.get_user_by_email", return_value=user):
        response = client.post(
            "/api/auth/login",
            json={"email": "a@example.com", "password": "a-long-password"},
        )

    assert response.status_code == 401


@pytest.mark.parametrize(
    "body",
    [
        {"email": {"$gt": None}, "password": "a-long-password"},
        {"email": "a@example.com", "password": 12345678},
        ["a@example.com"],
    ],
)
def test_register_refuses_what_is_not_two_strings(client, monkeypatch, body) -> None:
    monkeypatch.setenv("ALLOW_REGISTRATION", "true")
    with patch("api.auth.create_user") as create_user:
        response = client.post("/api/auth/register", json=body)

    assert response.status_code == 400
    create_user.assert_not_called()


@pytest.mark.parametrize("body", [["a"], "text", None])
def test_settings_that_are_not_an_object_are_refused(client, body) -> None:
    token = create_access_token({"sub": "u1", "email": "a@example.com", "role": "user"})
    with patch("api.auth.update_couchdb_doc") as update:
        response = client.put(
            "/api/auth/me/settings",
            json=body,
            headers={"Authorization": f"Bearer {token}"},
        )

    assert response.status_code == 400
    update.assert_not_called()


def test_basic_auth_accepts_the_admin_and_nobody_else(monkeypatch) -> None:
    monkeypatch.setattr(auth_utils, "ADMIN_USERNAME", "admin")
    monkeypatch.setattr(auth_utils, "ADMIN_PASSWORD", "sälasana")

    assert auth_utils.verify_basic_auth("admin", "sälasana")["role"] == "admin"
    assert auth_utils.verify_basic_auth("admin", "salasana") is None
    assert auth_utils.verify_basic_auth("other", "sälasana") is None
