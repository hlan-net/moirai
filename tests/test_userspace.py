"""
Unit tests for userspace document management and LLM config resolution.
"""

from unittest.mock import MagicMock, patch

import pytest

# ---------------------------------------------------------------------------
# userspace_ops tests
# ---------------------------------------------------------------------------


class TestEnsureUserUserspace:
    def test_creates_userspace_for_new_user(self):
        user_doc = {"_id": "user-uuid", "settings": {"moirai_llm_provider": "openai"}}
        with patch("api.userspace_ops.fetch_from_couchdb", return_value=None), patch(
            "api.userspace_ops.store_to_couchdb", return_value={"ok": True}
        ) as mock_store:
            from api.userspace_ops import ensure_user_userspace

            result = ensure_user_userspace(user_doc)

        assert result is True
        stored_doc = mock_store.call_args[0][1]
        assert stored_doc["_id"] == "user-uuid"
        assert stored_doc["owner_user_id"] == "user-uuid"
        assert "llm_config" not in stored_doc

    def test_skips_existing_userspace(self):
        user_doc = {"_id": "user-uuid", "settings": {}}
        existing = {"_id": "user-uuid", "type": "userspace"}
        with patch(
            "api.userspace_ops.fetch_from_couchdb", return_value=existing
        ), patch("api.userspace_ops.store_to_couchdb") as mock_store:
            from api.userspace_ops import ensure_user_userspace

            result = ensure_user_userspace(user_doc)

        assert result is False
        mock_store.assert_not_called()

    def test_returns_false_without_user_id(self):
        with patch("api.userspace_ops.store_to_couchdb") as mock_store:
            from api.userspace_ops import ensure_user_userspace

            result = ensure_user_userspace({})

        assert result is False
        mock_store.assert_not_called()


# ---------------------------------------------------------------------------
# validation tests
# ---------------------------------------------------------------------------


class TestUserspaceCreateRequest:
    def test_valid_request(self):
        from api.validation import UserspaceCreateRequest

        req = UserspaceCreateRequest(name="My Userspace")
        assert req.name == "My Userspace"

    def test_name_required(self):
        from api.validation import UserspaceCreateRequest
        from pydantic import ValidationError

        with pytest.raises(ValidationError):
            UserspaceCreateRequest()

    def test_name_sanitized(self):
        from api.validation import UserspaceCreateRequest

        req = UserspaceCreateRequest(name="<script>alert(1)</script>My Space")
        assert "<script>" not in req.name


# ---------------------------------------------------------------------------
# Default userspace resolution
# ---------------------------------------------------------------------------

DEFAULT_UUID = "11111111-1111-4111-8111-111111111111"


@pytest.fixture
def clear_default_cache(monkeypatch):
    from api.userspace_ops import get_default_userspace

    monkeypatch.setattr("api.userspace_ops._default_userspace_cache", None)
    monkeypatch.delenv("DEFAULT_USERSPACE", raising=False)
    return get_default_userspace


class TestGetDefaultUserspace:
    def test_env_var_wins(self, clear_default_cache, monkeypatch):
        monkeypatch.setenv("DEFAULT_USERSPACE", DEFAULT_UUID)
        with patch("api.userspace_ops.fetch_from_couchdb") as mock_fetch:
            assert clear_default_cache() == DEFAULT_UUID
        mock_fetch.assert_not_called()

    def test_invalid_env_var_returns_none(self, clear_default_cache, monkeypatch):
        monkeypatch.setenv("DEFAULT_USERSPACE", "not-a-uuid")
        assert clear_default_cache() is None

    def test_single_userspace_doc_is_used_and_cached(self, clear_default_cache):
        docs = [{"_id": "_design/x"}, {"_id": DEFAULT_UUID, "type": "userspace"}]
        with patch(
            "api.userspace_ops.fetch_from_couchdb", return_value=docs
        ) as mock_fetch:
            assert clear_default_cache() == DEFAULT_UUID
            assert clear_default_cache() == DEFAULT_UUID
        mock_fetch.assert_called_once()

    def test_ambiguous_returns_none(self, clear_default_cache):
        docs = [{"_id": DEFAULT_UUID}, {"_id": "22222222-2222-4222-8222-222222222222"}]
        with patch("api.userspace_ops.fetch_from_couchdb", return_value=docs):
            assert clear_default_cache() is None


class TestStoreArticleStampsUserspace:
    def _store(self, article):
        from tasks.article_processor import ArticleProcessor

        with patch("tasks.article_processor.requests") as mock_requests:
            mock_requests.head.return_value.status_code = 404
            mock_requests.post.return_value.status_code = 201
            ArticleProcessor().store_article(article)
        return mock_requests.post.call_args.kwargs["json"]

    def test_missing_userspace_gets_default(self):
        article = {"title": "t", "link": "l", "feed_url": "f"}
        with patch(
            "tasks.article_processor.get_default_userspace", return_value=DEFAULT_UUID
        ), patch("tasks.article_processor.get_redis_client", return_value=None):
            stored = self._store(article)
        assert stored["userspace"] == DEFAULT_UUID

    def test_existing_userspace_is_kept(self):
        other = "33333333-3333-4333-8333-333333333333"
        article = {"title": "t", "link": "l", "feed_url": "f", "userspace": other}
        with patch(
            "tasks.article_processor.get_default_userspace", return_value=DEFAULT_UUID
        ) as mock_default, patch(
            "tasks.article_processor.get_redis_client", return_value=None
        ):
            stored = self._store(article)
        assert stored["userspace"] == other
        mock_default.assert_not_called()


class TestCanAccessUserspace:
    def test_default_userspace_open_to_any_user(self):
        from api.userspace_ops import can_access_userspace

        with patch(
            "api.userspace_ops.get_default_userspace", return_value=DEFAULT_UUID
        ), patch("api.userspace_ops.fetch_from_couchdb") as mock_fetch:
            assert can_access_userspace(DEFAULT_UUID, "someone", "user")
        mock_fetch.assert_not_called()

    def test_other_userspace_limited_to_owner_and_admin(self):
        from api.userspace_ops import can_access_userspace

        other = "44444444-4444-4444-8444-444444444444"
        doc = {"_id": other, "owner_user_id": "owner"}
        with patch(
            "api.userspace_ops.get_default_userspace", return_value=DEFAULT_UUID
        ), patch("api.userspace_ops.fetch_from_couchdb", return_value=doc):
            assert can_access_userspace(other, "owner", "user")
            assert not can_access_userspace(other, "intruder", "user")
            assert can_access_userspace(other, "intruder", "admin")

    def test_missing_userspace_doc_denied(self):
        from api.userspace_ops import can_access_userspace

        with patch("api.userspace_ops.get_default_userspace", return_value=None), patch(
            "api.userspace_ops.fetch_from_couchdb", return_value=None
        ):
            assert not can_access_userspace(DEFAULT_UUID, "someone", "user")


def test_a_userspace_is_matched_by_its_own_field_only():
    """The legacy field ``namespace`` is no longer read (#424)."""
    from api.agent_routes import _userspace_selector as agents
    from api.mcp_routes import _userspace_selector as legacy_routes
    from mcp_service.tools.userspace import build_userspace_selector

    for build in (agents, legacy_routes, build_userspace_selector):
        assert build("A") == {"userspace": "A"}


class TestDropStoredLlmConfig:
    def test_removes_the_block_and_leaves_other_documents(self):
        docs = [
            {"_id": "_design/x"},
            {"_id": "a", "_rev": "1-a", "name": "A", "llm_config": {"k": "secret"}},
            {"_id": "b", "_rev": "1-b", "name": "B"},
        ]
        with patch("api.userspace_ops.fetch_from_couchdb", return_value=docs), patch(
            "api.userspace_ops.remove_couchdb_doc_fields_safe", return_value=True
        ) as remove:
            from api.userspace_ops import drop_stored_llm_config

            assert drop_stored_llm_config() == 1

        remove.assert_called_once_with("userspaces", "a", ("llm_config",))


class TestRemoveDocFieldsSafe:
    def _response(self, status: int) -> MagicMock:
        response = MagicMock()
        response.status_code = status
        return response

    def test_a_conflict_retries_from_the_latest_revision(self):
        stale = {"_id": "a", "_rev": "1-a", "llm_config": {"k": "s"}}
        fresh = {"_id": "a", "_rev": "2-a", "name": "new", "llm_config": {"k": "s"}}
        with patch("api.db.fetch_from_couchdb", side_effect=[stale, fresh]), patch(
            "api.db._request",
            side_effect=[self._response(409), self._response(201)],
        ) as request, patch("api.db.time.sleep"):
            from api.db import remove_couchdb_doc_fields_safe

            assert remove_couchdb_doc_fields_safe("userspaces", "a", ("llm_config",))

        written = request.call_args_list[-1].kwargs["json"]
        assert written == {"_id": "a", "_rev": "2-a", "name": "new"}

    def test_nothing_is_written_when_the_field_is_already_gone(self):
        with patch(
            "api.db.fetch_from_couchdb", return_value={"_id": "a", "_rev": "3-a"}
        ), patch("api.db._request") as request:
            from api.db import remove_couchdb_doc_fields_safe

            assert remove_couchdb_doc_fields_safe("userspaces", "a", ("llm_config",))

        request.assert_not_called()


class TestUserspaceResponse:
    def test_secrets_are_not_returned(self):
        from api.userspace_routes import _public

        shown = _public(
            {
                "_id": "a",
                "name": "A",
                "llm_config": {"openai_api_key": "sk-x"},
                "bluesky_handle": "me.bsky.social",
                "bluesky_app_password": "pw",
            }
        )
        assert "llm_config" not in shown
        assert "bluesky_app_password" not in shown
        assert shown["bluesky_configured"] is True
        assert shown["bluesky_handle"] == "me.bsky.social"
