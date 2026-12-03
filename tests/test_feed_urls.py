"""A feed address already registered under another spelling (#416)."""

import os
from unittest.mock import MagicMock, patch

os.environ.setdefault(
    "JWT_SECRET_KEY", "super_secret_test_key_that_is_at_least_32_chars_long"
)
os.environ.setdefault("ADMIN_USERNAME", "admin")
os.environ.setdefault("ADMIN_PASSWORD", "test_password_123")

import pytest  # noqa: E402

from api.feed_urls import find_registered, normalize_feed_url  # noqa: E402

FEEDS = [
    {"_id": "a", "title": "Yle", "url": "https://yle.fi/rss/uutiset.rss"},
    {
        "_id": "b",
        "title": "HS",
        "url": "https://www.hs.fi/rss/tuoreimmat.xml",
        "original_url": "http://hs.fi/rss/tuoreimmat.xml",
    },
]


@pytest.mark.parametrize(
    "address, title",
    [
        ("https://yle.fi/rss/uutiset.rss", "Yle"),
        ("http://YLE.fi/rss/uutiset.rss/", "Yle"),
        ("https://www.yle.fi/rss/uutiset.rss#top", "Yle"),
        ("https://hs.fi/rss/tuoreimmat.xml", "HS"),
        ("https://yle.fi/rss/urheilu.rss", None),
        ("https://yle.fi/rss/uutiset.rss?lang=sv", None),
    ],
)
def test_find_registered(address: str, title: str | None) -> None:
    found = find_registered(FEEDS, [address])
    assert (found or {}).get("title") == title


def test_a_port_other_than_the_default_is_kept() -> None:
    assert normalize_feed_url("https://a.example:8443/rss") == "a.example:8443/rss"
    assert normalize_feed_url("https://a.example:443/rss") == "a.example/rss"


@pytest.fixture
def admin_client():
    from main import app

    # Basic auth with the environment's admin; no user lookup in CouchDB.
    with patch("api.auth.get_user_by_email", return_value=None):
        yield app.test_client()


def _post(client, url: str):
    import base64

    creds = base64.b64encode(
        f"{os.environ['ADMIN_USERNAME']}:{os.environ['ADMIN_PASSWORD']}".encode()
    ).decode()
    return client.post(
        "/api/feeds",
        json={"url": url, "title": "T"},
        headers={"Authorization": f"Basic {creds}"},
    )


def test_the_rest_route_refuses_another_spelling(admin_client) -> None:
    with (
        patch("api.routes.fetch_from_couchdb", return_value=FEEDS),
        patch("api.routes.resolve_feed_url") as resolve,
        patch("api.routes.update_couchdb_doc") as write,
    ):
        res = _post(admin_client, "http://www.yle.fi/rss/uutiset.rss/")
    assert res.status_code == 409
    assert "Yle" in res.get_data(as_text=True)
    resolve.assert_not_called()
    write.assert_not_called()


def test_the_rest_route_refuses_an_address_that_redirects_to_one(
    admin_client,
) -> None:
    with (
        patch("api.routes.fetch_from_couchdb", return_value=FEEDS),
        patch(
            "api.routes.resolve_feed_url",
            return_value="https://yle.fi/rss/uutiset.rss",
        ),
        patch("api.routes.update_couchdb_doc") as write,
    ):
        res = _post(admin_client, "https://feeds.yle.fi/uutiset")
    assert res.status_code == 409
    write.assert_not_called()


def test_the_rest_route_adds_a_new_feed(admin_client) -> None:
    with (
        patch("api.routes.fetch_from_couchdb", return_value=FEEDS),
        patch("api.routes.resolve_feed_url", return_value=None),
        patch("api.routes.fetch_favicon_url", return_value=None),
        patch("api.routes.update_couchdb_doc", return_value=True),
        patch("api.routes.invalidate_feed_mappings_cache"),
    ):
        res = _post(admin_client, "https://example.com/new.xml")
    assert res.status_code == 201


def test_the_rest_route_says_when_it_cannot_check(admin_client) -> None:
    with (
        patch("api.routes.fetch_from_couchdb", return_value=None),
        patch("api.routes.update_couchdb_doc") as write,
    ):
        res = _post(admin_client, "https://example.com/new.xml")
    assert res.status_code == 503
    write.assert_not_called()


def test_the_mcp_tool_refuses_an_address_that_redirects_to_one() -> None:
    from mcp_service.tools import feeds as tools

    listing = MagicMock(status_code=200)
    listing.json.return_value = {"docs": FEEDS}
    with (
        patch.object(tools, "get_doc", return_value=None),
        patch.object(tools, "_feeds_of", return_value=[]),
        patch.object(tools, "db_request", return_value=listing),
        patch.object(
            tools, "resolve_feed_url", return_value="https://yle.fi/rss/uutiset.rss"
        ),
        patch.object(tools, "store_doc") as store,
    ):
        result = tools.add_feed("https://feeds.yle.fi/uutiset", "Yle again")
    assert result["status"] == "error"
    assert result["error_code"] == "DUPLICATE_RESOURCE"
    store.assert_not_called()


def test_an_edit_that_loses_to_another_writer_is_redone(admin_client) -> None:
    """The fetch task or the worker wrote the feed between the read and the
    write: the edit is applied again on a fresh read, keeping their fields."""
    import base64

    first = {
        "_id": "f1",
        "_rev": "1",
        "url": "https://a/",
        "title": "Old",
        "category": "general",
        "empty_streak": 3,
    }
    fresh = {
        "_id": "f1",
        "_rev": "2",
        "url": "https://a/",
        "title": "Old",
        "category": "general",
        "empty_streak": 4,
        "last_article_at": "x",
    }
    creds = base64.b64encode(
        f"{os.environ['ADMIN_USERNAME']}:{os.environ['ADMIN_PASSWORD']}".encode()
    ).decode()
    with (
        patch("api.routes.fetch_from_couchdb", side_effect=[dict(first), dict(fresh)]),
        patch("api.routes.update_couchdb_doc", side_effect=[False, True]) as write,
        patch("api.routes.invalidate_feed_mappings_cache"),
    ):
        res = admin_client.put(
            "/api/feeds/f1",
            json={"title": "New"},
            headers={"Authorization": f"Basic {creds}"},
        )
    assert res.status_code == 200
    written = write.call_args.args[2]
    assert written["_rev"] == "2"
    assert written["title"] == "New"
    assert written["last_article_at"] == "x"
    # The edit resets the backoff (#414).
    assert "empty_streak" not in written


def test_an_edit_that_keeps_losing_answers_500(admin_client) -> None:
    import base64

    doc = {"_id": "f1", "_rev": "1", "url": "https://a/", "category": "general"}
    creds = base64.b64encode(
        f"{os.environ['ADMIN_USERNAME']}:{os.environ['ADMIN_PASSWORD']}".encode()
    ).decode()
    with (
        patch("api.routes.fetch_from_couchdb", side_effect=lambda *a: dict(doc)),
        patch("api.routes.update_couchdb_doc", return_value=False) as write,
    ):
        res = admin_client.put(
            "/api/feeds/f1",
            json={"title": "New"},
            headers={"Authorization": f"Basic {creds}"},
        )
    assert res.status_code == 500
    assert write.call_count == 3
