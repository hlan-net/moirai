"""Sign-in providers in 1.0: the password and GitHub (#453).

The Google and Microsoft Entra routes existed without a working flow: the
sign-in page only showed an alert, and the Entra route decoded its token
without a key, which always fails. They are removed, with their settings.
"""

import base64
import os
from unittest.mock import patch

os.environ.setdefault("ADMIN_USERNAME", "admin")
os.environ.setdefault("ADMIN_PASSWORD", "test_password")

import pytest  # noqa: E402

from main import app  # noqa: E402


@pytest.fixture
def client():
    app.config["TESTING"] = True
    with app.test_client() as test_client:
        yield test_client


@pytest.mark.parametrize("provider", ["google", "entra"])
def test_the_removed_sign_in_routes_are_gone(client, provider) -> None:
    rules = {rule.rule for rule in app.url_map.iter_rules()}
    assert f"/api/auth/login/{provider}" not in rules
    assert "/api/auth/login/github" in rules

    # Only the UI's catch-all (GET) matches the path now.
    res = client.post(f"/api/auth/login/{provider}", json={"token": "x"})
    assert res.status_code in (404, 405)


def test_the_public_auth_config_names_github_only(client, monkeypatch) -> None:
    monkeypatch.delenv("BLUESKY_HANDLE", raising=False)
    monkeypatch.delenv("BLUESKY_APP_PASSWORD", raising=False)
    stored = {
        "github_client_id": "gh-id",
        "github_client_secret": "gh-secret",
        # Left in the config document by an earlier release: ignored.
        "google_client_id": "g-id",
        "entra_client_id": "e-id",
        "entra_tenant_id": "e-tenant",
    }
    with patch("api.auth.fetch_from_couchdb", return_value=stored):
        res = client.get("/api/auth/config")

    assert res.status_code == 200
    # Never the secret. Whether registration is open is named too (#452).
    assert res.get_json() == {
        "github_client_id": "gh-id",
        "allow_registration": True,
        "bluesky_enabled": False,
    }


@pytest.mark.parametrize(
    ("handle", "password", "enabled"),
    [
        ("me.bsky.social", "app-pass", True),
        ("me.bsky.social", "", False),
        ("", "app-pass", False),
        ("", "", False),
    ],
)
def test_bluesky_is_enabled_only_with_both_credentials(
    client, monkeypatch, handle, password, enabled
) -> None:
    monkeypatch.setenv("BLUESKY_HANDLE", handle)
    monkeypatch.setenv("BLUESKY_APP_PASSWORD", password)
    with patch("api.auth.fetch_from_couchdb", return_value={}):
        res = client.get("/api/auth/config")

    assert res.get_json()["bluesky_enabled"] is enabled
    # Only the flag, never the credentials.
    assert "app-pass" not in res.get_data(as_text=True)


def test_the_config_update_ignores_the_removed_settings() -> None:
    from api.validation import ConfigUpdateRequest

    validated = ConfigUpdateRequest(
        google_client_id="g", entra_client_id="e", github_client_id="gh"
    )

    assert validated.github_client_id == "gh"
    assert not hasattr(validated, "google_client_id")
    assert not hasattr(validated, "entra_client_id")


def _admin_headers() -> dict:
    creds = base64.b64encode(
        f"{os.environ['ADMIN_USERNAME']}:{os.environ['ADMIN_PASSWORD']}".encode()
    ).decode()
    return {"Authorization": f"Basic {creds}"}


def test_a_config_save_drops_the_removed_settings_from_a_stored_document(
    client,
) -> None:
    stored = {
        "_id": "main",
        "_rev": "3-abc",
        "allow_public_read": False,
        "github_client_id": "gh-id",
        # Left in the config document by an earlier release.
        "google_client_id": "g-id",
        "entra_client_id": "e-id",
        "entra_tenant_id": "e-tenant",
    }
    with (
        patch("api.routes.get_config_doc", return_value=dict(stored)),
        patch("api.routes.update_couchdb_doc", return_value=True) as update,
    ):
        res = client.put(
            "/api/config",
            headers=_admin_headers(),
            json={"allow_public_read": True, "google_client_id": "new"},
        )

    assert res.status_code == 200
    written = update.call_args.args[2]
    for doc in (written, res.get_json()["config"]):
        assert "google_client_id" not in doc
        assert "entra_client_id" not in doc
        assert "entra_tenant_id" not in doc
        assert doc["github_client_id"] == "gh-id"
        assert doc["allow_public_read"] is True


def test_a_github_client_without_its_secret_is_not_offered(client) -> None:
    with patch("api.auth.fetch_from_couchdb", return_value={"github_client_id": "id"}):
        res = client.get("/api/auth/config")

    assert res.get_json()["github_client_id"] == ""
