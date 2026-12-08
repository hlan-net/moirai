"""Registration is closed unless the deployment opens it (#452).

A signed-in user reads everything and can use the deployment's models, so
an account is not handed to whoever reaches the sign-in page. With
`ALLOW_REGISTRATION` off, `/register` and the first GitHub sign-in of an
unknown user are refused and nothing is stored.
"""

import os
from unittest.mock import patch

os.environ.setdefault("ADMIN_USERNAME", "admin")
os.environ.setdefault("ADMIN_PASSWORD", "test_password")

import pytest  # noqa: E402

from api import auth  # noqa: E402
from main import app  # noqa: E402

CREDENTIALS = {"email": "reader@example.com", "password": "a-long-password"}


@pytest.fixture
def client():
    app.config["TESTING"] = True
    with app.test_client() as test_client:
        yield test_client


@pytest.fixture
def registration_closed(monkeypatch) -> None:
    monkeypatch.delenv("ALLOW_REGISTRATION", raising=False)


@pytest.mark.parametrize(
    "value, expected",
    [
        (None, False),
        ("", False),
        ("false", False),
        ("0", False),
        ("true", True),
        ("True", True),
        (" yes ", True),
        ("1", True),
    ],
)
def test_the_switch_is_off_unless_it_says_yes(monkeypatch, value, expected) -> None:
    if value is None:
        monkeypatch.delenv("ALLOW_REGISTRATION", raising=False)
    else:
        monkeypatch.setenv("ALLOW_REGISTRATION", value)

    assert auth.registration_allowed() is expected


def test_register_is_refused_and_stores_nothing_when_closed(
    client, registration_closed
) -> None:
    with patch("api.auth.create_user") as create_user:
        res = client.post("/api/auth/register", json=CREDENTIALS)

    assert res.status_code == 403
    assert "closed" in res.get_json()["message"]
    create_user.assert_not_called()


def test_register_makes_a_user_when_open(client) -> None:
    with patch("api.auth.create_user", return_value=(True, "user-1")) as create_user:
        res = client.post("/api/auth/register", json=CREDENTIALS)

    assert res.status_code == 201
    assert res.get_json()["user_id"] == "user-1"
    assert create_user.call_args.args[0]["role"] == "user"


@pytest.mark.parametrize("is_open", [True, False])
def test_the_public_auth_config_says_whether_registration_is_open(
    client, monkeypatch, is_open
) -> None:
    monkeypatch.setenv("ALLOW_REGISTRATION", "true" if is_open else "false")
    with patch("api.auth.fetch_from_couchdb", return_value={}):
        res = client.get("/api/auth/config")

    assert res.status_code == 200
    assert res.get_json()["allow_registration"] is is_open


def _github_sign_in(client):
    with (
        patch(
            "api.auth.get_auth_config",
            return_value={"github_client_id": "id", "github_client_secret": "s"},
        ),
        patch(
            "api.auth._github_exchange_code_for_token",
            return_value={"access_token": "t"},
        ),
        patch(
            "api.auth._github_fetch_profile",
            return_value={"id": 7, "email": CREDENTIALS["email"]},
        ),
    ):
        return client.post("/api/auth/login/github", json={"code": "c"})


def test_github_refuses_an_unknown_user_when_closed(
    client, registration_closed
) -> None:
    with (
        patch("api.auth.get_user_by_email", return_value=None),
        patch("api.auth.create_user") as create_user,
    ):
        res = _github_sign_in(client)

    assert res.status_code == 403
    assert "closed" in res.get_json()["message"]
    create_user.assert_not_called()


def test_github_admits_a_user_that_exists_when_closed(
    client, registration_closed
) -> None:
    known = {"_id": "user-9", "role": "user", "email": CREDENTIALS["email"]}
    with (
        patch("api.auth.get_user_by_email", return_value=known),
        patch("api.auth.create_user") as create_user,
    ):
        res = _github_sign_in(client)

    assert res.status_code == 200
    assert res.get_json()["user_id"] == "user-9"
    create_user.assert_not_called()


def test_github_makes_the_user_when_open(client) -> None:
    with (
        patch("api.auth.get_user_by_email", return_value=None),
        patch("api.auth.create_user", return_value=(True, "user-2")) as create_user,
    ):
        res = _github_sign_in(client)

    assert res.status_code == 200
    assert res.get_json()["user_id"] == "user-2"
    assert create_user.call_args.args[0]["auth_provider"] == "github"
