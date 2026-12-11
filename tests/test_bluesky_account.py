"""The person who shares sees the account it goes out under (#483).

The deployment's Bluesky account is only in the environment (the Secret).
`GET /api/auth/config` names its handle to a signed-in caller, and an admin
can test the sign-in with `POST /api/bluesky/account/test`, which answers
with the account as Bluesky sees it. Bluesky itself is never contacted here.
"""

import os
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault(
    "JWT_SECRET_KEY", "super_secret_test_key_that_is_at_least_32_chars_long"
)
os.environ.setdefault("ADMIN_USERNAME", "admin")
os.environ.setdefault("ADMIN_PASSWORD", "test_password_123")

import pytest  # noqa: E402

from api.auth import create_access_token  # noqa: E402
from api.bluesky_ops import bluesky_account  # noqa: E402
from api.extensions import limiter  # noqa: E402
from main import app  # noqa: E402

ROUTE = "/api/bluesky/account/test"
HANDLE = "moirai.bsky.social"
PASSWORD = "abcd-efgh-ijkl-mnop"
ACCOUNT = {
    "handle": HANDLE,
    "display_name": "Moirai",
    "avatar": "https://cdn.bsky.app/img/avatar/plain/did:plc:abc/x@jpeg",
    "did": "did:plc:abc",
}


def _headers(role: str) -> dict[str, str]:
    token = create_access_token(
        {"sub": f"{role}-1", "email": f"{role}@example.com", "role": role}
    )
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def client():
    app.config["TESTING"] = True
    limiter.reset()
    with app.test_client() as test_client:
        yield test_client
    limiter.reset()


@pytest.fixture
def credentials(monkeypatch) -> None:
    monkeypatch.setenv("BLUESKY_HANDLE", HANDLE)
    monkeypatch.setenv("BLUESKY_APP_PASSWORD", PASSWORD)


@pytest.fixture
def no_credentials(monkeypatch) -> None:
    monkeypatch.delenv("BLUESKY_HANDLE", raising=False)
    monkeypatch.delenv("BLUESKY_APP_PASSWORD", raising=False)


# --- The test of the sign-in ---


def test_the_test_needs_a_token(client, credentials) -> None:
    with patch("api.bluesky_ops.bluesky_account") as account:
        res = client.post(ROUTE)

    assert res.status_code == 401
    account.assert_not_called()


def test_the_test_is_for_admins(client, credentials) -> None:
    with patch("api.bluesky_ops.bluesky_account") as account:
        res = client.post(ROUTE, headers=_headers("user"))

    assert res.status_code == 403
    account.assert_not_called()


def test_without_credentials_the_test_says_what_to_set(client, no_credentials) -> None:
    with patch("api.bluesky_ops.bluesky_account") as account:
        res = client.post(ROUTE, headers=_headers("admin"))

    assert res.status_code == 400
    assert "BLUESKY_APP_PASSWORD" in res.get_json()["error"]
    account.assert_not_called()


def test_a_failed_sign_in_answers_502_without_the_password(client, credentials) -> None:
    error = RuntimeError(f"login failed for {HANDLE} with password {PASSWORD}")
    with patch("api.bluesky_ops.bluesky_account", side_effect=error):
        res = client.post(ROUTE, headers=_headers("admin"))

    assert res.status_code == 502
    body = res.get_data(as_text=True)
    assert PASSWORD not in body
    assert "login failed" not in body
    assert res.get_json()["handle"] == HANDLE


def test_a_failed_sign_in_logs_no_password(client, credentials, caplog) -> None:
    error = RuntimeError(f"password {PASSWORD}")
    with patch("api.bluesky_ops.bluesky_account", side_effect=error):
        client.post(ROUTE, headers=_headers("admin"))

    assert PASSWORD not in caplog.text


def test_a_sign_in_answers_with_the_account(client, credentials) -> None:
    with patch("api.bluesky_ops.bluesky_account", return_value=ACCOUNT) as account:
        res = client.post(ROUTE, headers=_headers("admin"))

    assert res.status_code == 200
    assert res.get_json() == {"status": "ok", **ACCOUNT}
    account.assert_called_once_with(HANDLE, PASSWORD)
    assert PASSWORD not in res.get_data(as_text=True)


def test_the_test_is_rate_limited(client, credentials) -> None:
    limiter_enabled = limiter.enabled
    limiter.enabled = True
    try:
        with patch("api.bluesky_ops.bluesky_account", return_value=ACCOUNT):
            answers = [
                client.post(ROUTE, headers=_headers("admin")).status_code
                for _ in range(4)
            ]
    finally:
        limiter.enabled = limiter_enabled

    assert answers == [200, 200, 200, 429]


# --- The helper ---


def test_the_helper_reads_the_profile_of_the_sign_in() -> None:
    profile = SimpleNamespace(
        handle=HANDLE,
        display_name="Moirai",
        avatar=ACCOUNT["avatar"],
        did="did:plc:abc",
    )
    with patch("atproto.Client") as client_class:
        client_class.return_value.login.return_value = profile
        account = bluesky_account(HANDLE, PASSWORD)

    client_class.return_value.login.assert_called_once_with(HANDLE, PASSWORD)
    assert account == ACCOUNT


def test_the_helper_falls_back_to_the_handle_without_a_profile() -> None:
    with patch("atproto.Client") as client_class:
        client_class.return_value.login.return_value = None
        account = bluesky_account(HANDLE, PASSWORD)

    assert account == {
        "handle": HANDLE,
        "display_name": None,
        "avatar": None,
        "did": None,
    }


# --- The handle in the auth config ---


@pytest.fixture
def auth_config(client):
    with patch("api.auth.fetch_from_couchdb", return_value={}):
        yield lambda headers=None: client.get("/api/auth/config", headers=headers)


def test_a_signed_in_caller_is_told_the_handle(auth_config, credentials) -> None:
    res = auth_config(_headers("user"))

    assert res.status_code == 200
    assert res.get_json()["bluesky_handle"] == HANDLE
    assert PASSWORD not in res.get_data(as_text=True)


def test_an_anonymous_caller_is_not_told_the_handle(auth_config, credentials) -> None:
    body = auth_config().get_json()

    assert "bluesky_handle" not in body
    assert HANDLE not in str(body)


def test_an_invalid_token_is_anonymous(auth_config, credentials) -> None:
    body = auth_config({"Authorization": "Bearer not-a-token"}).get_json()

    assert "bluesky_handle" not in body


@pytest.mark.parametrize(
    "handle, app_password", [("", ""), (HANDLE, ""), ("", PASSWORD)]
)
def test_the_handle_is_empty_when_sharing_is_off(
    auth_config, monkeypatch, handle, app_password
) -> None:
    monkeypatch.setenv("BLUESKY_HANDLE", handle)
    monkeypatch.setenv("BLUESKY_APP_PASSWORD", app_password)

    assert auth_config(_headers("user")).get_json()["bluesky_handle"] == ""
