"""The default rate limit has no daily or hourly cap (#444).

A route without a limit of its own fell under ``200 per day`` and
``50 per hour``. The routes a page calls on every load (``/api/auth/config``,
``/api/auth/me``, ``/api/config``, ...) and anything polled were answered 429
after a day of normal use. The default is now per minute only; sign-in and
chat keep an hourly cap of their own, and the UI's files are not limited.
"""

import os
from unittest.mock import patch

os.environ.setdefault(
    "JWT_SECRET_KEY", "super_secret_test_key_that_is_at_least_32_chars_long"
)
os.environ.setdefault("ADMIN_USERNAME", "admin")
os.environ.setdefault("ADMIN_PASSWORD", "test_password_123")

import pytest  # noqa: E402

from api.extensions import (  # noqa: E402
    AUTH_RATE_LIMIT,
    CHAT_RATE_LIMIT,
    DEFAULT_RATE_LIMIT,
    limiter,
)
from main import app  # noqa: E402


@pytest.fixture
def limited_client():
    enabled = app.config.get("RATELIMIT_ENABLED", True)
    limiter_enabled = limiter.enabled
    app.config["RATELIMIT_ENABLED"] = True
    limiter.enabled = True
    limiter.reset()
    with patch("api.auth.get_public_auth_config", return_value={}):
        yield app.test_client()
    limiter.reset()
    limiter.enabled = limiter_enabled
    app.config["RATELIMIT_ENABLED"] = enabled


def test_the_default_is_per_minute_only() -> None:
    assert "day" not in DEFAULT_RATE_LIMIT
    assert "hour" not in DEFAULT_RATE_LIMIT


def test_a_route_without_its_own_limit_gets_the_default(limited_client) -> None:
    res = limited_client.get(
        "/api/auth/config", headers={"X-Forwarded-For": "198.51.100.20"}
    )
    assert res.status_code == 200
    assert res.headers["X-RateLimit-Limit"] == "60"


def test_a_day_of_page_loads_every_two_minutes_is_not_refused(
    limited_client,
) -> None:
    """720 requests in 24 hours, as one open tab polling every two minutes:
    the old default refused the 201st."""
    now = [1_800_000_000.0]
    with patch("time.time", side_effect=lambda: now[0]):
        answers = []
        for _ in range(720):
            answers.append(
                limited_client.get(
                    "/api/auth/config",
                    headers={"X-Forwarded-For": "198.51.100.21"},
                ).status_code
            )
            now[0] += 120
    assert answers == [200] * 720


def test_a_burst_beyond_the_default_is_refused(limited_client) -> None:
    headers = {"X-Forwarded-For": "198.51.100.22"}
    answers = [
        limited_client.get("/api/auth/config", headers=headers).status_code
        for _ in range(61)
    ]
    assert answers[:60] == [200] * 60
    assert answers[60] == 429


def test_sign_in_keeps_its_own_tighter_limit(limited_client) -> None:
    assert "hour" in AUTH_RATE_LIMIT
    headers = {"X-Forwarded-For": "198.51.100.23"}
    with patch("api.auth.get_user_by_email", return_value=None):
        answers = [
            limited_client.post(
                "/api/auth/login",
                json={"email": "nobody@example.com", "password": "x"},
                headers=headers,
            ).status_code
            for _ in range(11)
        ]
    assert answers[:10] == [401] * 10
    assert answers[10] == 429


def test_a_new_bearer_value_on_each_try_does_not_get_a_fresh_count(
    limited_client,
) -> None:
    """Sign-in does not check a bearer token, so it is counted by address."""
    with patch("api.auth.get_user_by_email", return_value=None):
        answers = [
            limited_client.post(
                "/api/auth/login",
                json={"email": "nobody@example.com", "password": "x"},
                headers={
                    "X-Forwarded-For": "198.51.100.26",
                    "Authorization": f"Bearer made-up-{i}",
                },
            ).status_code
            for i in range(11)
        ]
    assert answers[:10] == [401] * 10
    assert answers[10] == 429


def test_chat_keeps_its_own_tighter_limit(limited_client) -> None:
    assert "hour" in CHAT_RATE_LIMIT
    headers = {"X-Forwarded-For": "198.51.100.24"}
    answers = [
        limited_client.post(
            "/api/chat", json={"message": "hi"}, headers=headers
        ).status_code
        for _ in range(11)
    ]
    assert 429 not in answers[:10]
    assert answers[10] == 429


def test_the_ui_files_are_not_limited(limited_client) -> None:
    headers = {"X-Forwarded-For": "198.51.100.25"}
    answers = {
        limited_client.get("/", headers=headers).status_code for _ in range(70)
    } | {limited_client.get("/stream", headers=headers).status_code for _ in range(70)}
    assert 429 not in answers
