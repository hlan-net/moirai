"""An account on a self-hosted PDS can be signed in to and posted from (#562).

The sign-in goes to BLUESKY_PDS_URL when it is set, otherwise to the server
that the handle's DID document names, and to bsky.social for an account that
Bluesky hosts or whose server cannot be found. Nothing leaves the process:
the resolver and the client are mocked.
"""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from api import bluesky_ops
from api.bluesky_ops import (
    BLUESKY_DEFAULT_SERVICE,
    bluesky_account,
    bluesky_service,
    post_to_bluesky,
)

# conftest replaces the lookup for every test; this is the lookup itself.
_real_discovered_pds = bluesky_ops._discovered_pds

HANDLE = "moirai.example.org"
PASSWORD = "abcd-efgh-ijkl-mnop"
DID = "did:plc:abc"
OWN_PDS = "https://pds.example.org"


def _resolver(did: str | None = DID, pds: object = OWN_PDS) -> MagicMock:
    resolver = MagicMock()
    resolver.handle.resolve.return_value = did
    resolver.did.resolve_atproto_data.return_value = SimpleNamespace(pds=pds)
    return resolver


def _lookup(handle: str = HANDLE, **kwargs: object) -> str | None:
    with patch("atproto.IdResolver", return_value=_resolver(**kwargs)) as made:
        found = _real_discovered_pds(handle)
    _lookup.made = made
    return found


# --- Which server ---


def test_the_setting_wins_and_nothing_is_looked_up(monkeypatch) -> None:
    monkeypatch.setenv("BLUESKY_PDS_URL", " http://pds.atproto.svc:3000/ ")
    lookup = MagicMock(return_value=OWN_PDS)
    monkeypatch.setattr(bluesky_ops, "_discovered_pds", lookup)

    # An address inside the cluster may be plain http: the operator chose it.
    assert bluesky_service(HANDLE) == "http://pds.atproto.svc:3000"
    lookup.assert_not_called()


def test_without_the_setting_the_accounts_own_server_is_used(monkeypatch) -> None:
    monkeypatch.setattr(bluesky_ops, "_discovered_pds", lambda handle: OWN_PDS)

    assert bluesky_service(HANDLE) == OWN_PDS


@pytest.mark.parametrize(
    "found",
    [
        None,
        "https://bsky.social",
        "https://morel.us-east.host.bsky.network",
    ],
)
def test_an_account_bluesky_hosts_goes_through_bsky_social(
    monkeypatch, found: str | None
) -> None:
    # Bluesky's own servers take no sign-in directly; bsky.social is their door.
    monkeypatch.setattr(bluesky_ops, "_discovered_pds", lambda handle: found)

    assert bluesky_service(HANDLE) == BLUESKY_DEFAULT_SERVICE


# --- The lookup ---


def test_the_lookup_reads_the_pds_of_the_handles_did() -> None:
    assert _lookup("@Moirai.Example.org") == OWN_PDS

    resolver = _lookup.made.return_value
    resolver.handle.resolve.assert_called_once_with(HANDLE)
    resolver.did.resolve_atproto_data.assert_called_once_with(DID)
    # A deployment that reaches no directory must not wait long.
    assert _lookup.made.call_args.kwargs["timeout"] <= 10


def test_a_trailing_slash_is_dropped() -> None:
    assert _lookup(pds="https://pds.example.org/") == OWN_PDS


@pytest.mark.parametrize(
    "pds", [None, "", "http://pds.example.org", "ftp://x", "pds.example.org", 7]
)
def test_a_server_that_is_not_https_is_not_used(pds: object) -> None:
    # The app password is sent to this address.
    assert _lookup(pds=pds) is None


def test_a_handle_that_resolves_to_nothing_finds_nothing() -> None:
    assert _lookup(did=None) is None


@pytest.mark.parametrize("handle", ["", "user@example.org", "localhost"])
def test_what_is_not_a_handle_is_not_looked_up(handle: str) -> None:
    # An email address signs in too, and has no DID document.
    assert _lookup(handle) is None
    _lookup.made.assert_not_called()


def test_a_failed_lookup_finds_nothing_and_logs_no_account(caplog) -> None:
    resolver = _resolver()
    resolver.did.resolve_atproto_data.side_effect = RuntimeError(f"{HANDLE} {DID}")
    with patch("atproto.IdResolver", return_value=resolver):
        assert _real_discovered_pds(HANDLE) is None

    assert HANDLE not in caplog.text
    assert DID not in caplog.text


# --- The sign-in and the post go there ---


def test_the_account_test_signs_in_at_the_accounts_server(monkeypatch) -> None:
    monkeypatch.setenv("BLUESKY_PDS_URL", OWN_PDS)
    profile = SimpleNamespace(handle=HANDLE, display_name="", avatar="", did=DID)
    with patch("atproto.Client") as client_class:
        client_class.return_value.login.return_value = profile
        account = bluesky_account(HANDLE, PASSWORD)

    client_class.assert_called_once_with(base_url=OWN_PDS)
    assert account["service"] == OWN_PDS


def test_a_post_goes_through_the_accounts_server(monkeypatch) -> None:
    monkeypatch.setattr(bluesky_ops, "_discovered_pds", lambda handle: OWN_PDS)
    with patch("atproto.Client") as client_class:
        client_class.return_value.send_post.return_value = SimpleNamespace(uri="at://x")
        uri = post_to_bluesky(HANDLE, PASSWORD, "A storm hits the coast.")

    client_class.assert_called_once_with(base_url=OWN_PDS)
    client_class.return_value.login.assert_called_once_with(HANDLE, PASSWORD)
    assert uri == "at://x"


def test_a_post_of_an_account_at_bluesky_goes_to_bsky_social() -> None:
    with patch("atproto.Client") as client_class:
        client_class.return_value.send_post.return_value = SimpleNamespace(uri="at://x")
        post_to_bluesky("moirai.bsky.social", PASSWORD, "A storm hits the coast.")

    client_class.assert_called_once_with(base_url=BLUESKY_DEFAULT_SERVICE)


def test_the_real_client_asks_the_accounts_server(monkeypatch) -> None:
    from atproto import Client

    monkeypatch.setenv("BLUESKY_PDS_URL", OWN_PDS)
    made: list[Client] = []
    real_init = Client.__init__

    def remember(self: Client, *args: object, **kwargs: object) -> None:
        real_init(self, *args, **kwargs)
        made.append(self)

    with (
        patch.object(Client, "__init__", remember),
        patch.object(Client, "login", return_value=None),
    ):
        bluesky_account(HANDLE, PASSWORD)

    assert made[0]._base_url == f"{OWN_PDS}/xrpc"
