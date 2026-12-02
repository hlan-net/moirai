"""``GET /api/stream.rss`` has its own rate limit, not the default one.

The Stream page polls the stream every two minutes and again on every
section change. Under the default limits (50 an hour, 200 a day) one open
tab was answered 429 within hours, and a reload then showed an empty page.
"""

import os
from unittest.mock import MagicMock, patch

os.environ.setdefault(
    "JWT_SECRET_KEY", "super_secret_test_key_that_is_at_least_32_chars_long"
)
os.environ.setdefault("ADMIN_USERNAME", "admin")
os.environ.setdefault("ADMIN_PASSWORD", "test_password_123")

import pytest  # noqa: E402

from api.extensions import limiter  # noqa: E402
from main import app  # noqa: E402


def test_the_limiter_is_left_as_it_was_found() -> None:
    """The fixture turns the limiter on; afterwards it is off again when it
    was off, as with DISABLE_RATE_LIMIT=true."""
    before = limiter.enabled
    limiter.enabled = False
    try:
        fixture = limited_client.__wrapped__()
        next(fixture)
        assert limiter.enabled is True
        next(fixture, None)
        assert limiter.enabled is False
    finally:
        limiter.enabled = before


@pytest.fixture
def limited_client():
    redis = MagicMock()
    redis.get.return_value = None
    enabled = app.config.get("RATELIMIT_ENABLED", True)
    limiter_enabled = limiter.enabled
    app.config["RATELIMIT_ENABLED"] = True
    limiter.enabled = True
    limiter.reset()
    with (
        patch("api.routes.get_public_read_setting", return_value=True),
        patch("api.routes.query_couchdb", return_value=[]),
        patch("api.routes.fetch_from_couchdb", return_value=[]),
        patch("api.routes.enrich_articles_with_issues"),
        patch("api.routes.get_redis_client", return_value=redis),
    ):
        yield app.test_client()
    limiter.reset()
    limiter.enabled = limiter_enabled
    app.config["RATELIMIT_ENABLED"] = enabled


def _get(client, n: int, ip: str) -> list[int]:
    headers = {"X-Forwarded-For": ip}
    return [
        client.get("/api/stream.rss?limit=200", headers=headers).status_code
        for _ in range(n)
    ]


def test_the_own_limit_replaces_the_default_ones(limited_client) -> None:
    res = limited_client.get(
        "/api/stream.rss?limit=200", headers={"X-Forwarded-For": "198.51.100.7"}
    )

    assert res.status_code == 200
    # The limit that applies: 30 a minute, not 50 an hour or 200 a day.
    assert res.headers["X-RateLimit-Limit"] == "30"


def test_a_burst_beyond_the_minute_limit_is_refused(limited_client) -> None:
    answers = _get(limited_client, 31, "198.51.100.8")
    assert answers[:30] == [200] * 30
    assert answers[30] == 429
