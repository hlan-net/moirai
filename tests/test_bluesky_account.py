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
    "service": "https://bsky.social",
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


def _response(status_code: int, content: object) -> object:
    from atproto_client.request import Response

    return Response(success=False, status_code=status_code, content=content, headers={})


def _upstream_errors() -> list:
    """atproto's errors of a failed sign-in, each quoting the password."""
    from atproto import exceptions

    quoted = f"identifier {HANDLE} password {PASSWORD}"
    return [
        pytest.param(
            exceptions.UnauthorizedError(_response(401, quoted)),
            "credentials",
            id="unauthorized",
        ),
        pytest.param(
            exceptions.RateLimitExceededError(_response(429, quoted)),
            "rate_limited",
            id="rate-limited",
        ),
        pytest.param(
            exceptions.NetworkError(_response(502, quoted)),
            "unreachable",
            id="network",
        ),
        pytest.param(
            exceptions.InvokeTimeoutError(quoted), "unreachable", id="timeout"
        ),
        pytest.param(
            exceptions.BadRequestError(_response(400, quoted)),
            "failed",
            id="bad-request",
        ),
        pytest.param(RuntimeError(quoted), "failed", id="other"),
    ]


@pytest.mark.parametrize("error, reason", _upstream_errors())
def test_each_failure_has_its_own_answer(
    client, credentials, caplog, error, reason
) -> None:
    with patch("api.bluesky_ops.bluesky_account", side_effect=error):
        res = client.post(ROUTE, headers=_headers("admin"))

    assert res.status_code == 502
    body = res.get_json()
    assert body["reason"] == reason
    assert body["handle"] == HANDLE
    text = res.get_data(as_text=True)
    assert PASSWORD not in text
    assert "identifier" not in text
    # The log names the type only.
    assert PASSWORD not in caplog.text
    assert type(error).__name__ in caplog.text


def test_the_failures_are_told_apart_in_words(client, credentials) -> None:
    messages = {}
    for error, reason in (param.values for param in _upstream_errors()):
        limiter.reset()  # six calls; the route allows three a minute
        with patch("api.bluesky_ops.bluesky_account", side_effect=error):
            res = client.post(ROUTE, headers=_headers("admin"))
        messages[reason] = res.get_json()["error"]

    assert len(set(messages.values())) == 4
    assert "app password" in messages["credentials"]
    assert "limiting" in messages["rate_limited"]
    assert "could not be reached" in messages["unreachable"]
    assert "app password" not in messages["unreachable"]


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


@pytest.fixture
def rate_limited():
    limiter_enabled = limiter.enabled
    limiter.enabled = True
    try:
        yield
    finally:
        limiter.enabled = limiter_enabled


def test_the_test_is_rate_limited(client, credentials, rate_limited) -> None:
    # One token for all four: a token minted per request can differ from the
    # last (its exp is in whole seconds), which the count must not depend on.
    headers = _headers("admin")
    with patch("api.bluesky_ops.bluesky_account", return_value=ACCOUNT):
        answers = [client.post(ROUTE, headers=headers).status_code for _ in range(4)]

    assert answers == [200, 200, 200, 429]


def _admin_headers(number: int) -> dict[str, str]:
    token = create_access_token(
        {"sub": f"admin-{number}", "email": f"a{number}@example.com", "role": "admin"}
    )
    return {"Authorization": f"Bearer {token}"}


def test_the_limit_is_shared_by_all_admins(client, credentials, rate_limited) -> None:
    # The budget is the one account's: another admin, or a new token, gets
    # no fresh count.
    first, second = _admin_headers(1), _admin_headers(2)
    assert first != second
    with patch("api.bluesky_ops.bluesky_account", return_value=ACCOUNT):
        answers = [
            client.post(ROUTE, headers=headers).status_code
            for headers in (first, second, first, second)
        ]

    assert answers == [200, 200, 200, 429]


def test_a_non_admin_does_not_use_up_the_limit(
    client, credentials, rate_limited
) -> None:
    user = _headers("user")
    admin = _headers("admin")
    with patch("api.bluesky_ops.bluesky_account", return_value=ACCOUNT):
        refused = [client.post(ROUTE, headers=user).status_code for _ in range(5)]
        anonymous = [client.post(ROUTE).status_code for _ in range(5)]
        answers = [client.post(ROUTE, headers=admin).status_code for _ in range(3)]

    assert refused == [403] * 5
    assert anonymous == [401] * 5
    assert answers == [200, 200, 200]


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


def _client_without_profile(client_class, session) -> None:
    """A Client whose sign-in creates `session` but finds no Bluesky profile."""
    callbacks = []
    instance = client_class.return_value
    instance.on_session_change.side_effect = callbacks.append

    def login(handle: str, app_password: str) -> None:
        if session is not None:
            for callback in callbacks:
                callback("create", session)
        return None

    instance.login.side_effect = login


def test_without_a_profile_the_session_names_the_account() -> None:
    # A server that does not serve app.bsky still gives the session's DID.
    session = SimpleNamespace(handle=HANDLE, did="did:plc:abc")
    with patch("atproto.Client") as client_class:
        _client_without_profile(client_class, session)
        account = bluesky_account(HANDLE, PASSWORD)

    assert account == {
        "handle": HANDLE,
        "display_name": None,
        "avatar": None,
        "did": "did:plc:abc",
        "service": "https://bsky.social",
    }


def test_without_a_profile_or_session_the_handle_is_all_there_is() -> None:
    with patch("atproto.Client") as client_class:
        _client_without_profile(client_class, None)
        account = bluesky_account(HANDLE, PASSWORD)

    assert account == {
        "handle": HANDLE,
        "display_name": None,
        "avatar": None,
        "did": None,
        "service": "https://bsky.social",
    }


def test_the_session_of_a_real_client_reaches_the_helper() -> None:
    # The real atproto Client sets the session and calls on_session_change;
    # only the two requests are faked (the PDS serves no Bluesky profile).
    from atproto import models
    from atproto_client.namespaces.sync_ns import ComAtprotoServerNamespace

    created = models.ComAtprotoServerCreateSession.Response(
        handle=HANDLE, did="did:plc:abc", access_jwt="a", refresh_jwt="r"
    )
    with (
        patch.object(ComAtprotoServerNamespace, "create_session", return_value=created),
        patch("atproto.Client._fetch_bsky_profile", return_value=None),
    ):
        account = bluesky_account(HANDLE, PASSWORD)

    assert account == {
        "handle": HANDLE,
        "display_name": None,
        "avatar": None,
        "did": "did:plc:abc",
        "service": "https://bsky.social",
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
