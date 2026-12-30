"""What POST /api/chat says about the model that answered."""

import asyncio
import os
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault(
    "JWT_SECRET_KEY", "super_secret_test_key_that_is_at_least_32_chars_long"
)
os.environ.setdefault("ADMIN_USERNAME", "admin")
os.environ.setdefault("ADMIN_PASSWORD", "test_password_123")

import pytest  # noqa: E402
from flask import g  # noqa: E402

from api import chat_routes  # noqa: E402
from api.chat_routes import (  # noqa: E402
    _answered_by,
    _endpoint_for_display,
    _new_trace,
    _record_llm_turn,
    _run_agent_turn,
)
from main import app  # noqa: E402


def _completion(content: str = "Done.", **extra) -> SimpleNamespace:
    message = SimpleNamespace(role="assistant", content=content, tool_calls=None)
    return SimpleNamespace(choices=[SimpleNamespace(message=message)], **extra)


def test_a_turn_notes_the_model_and_the_tokens_the_backend_reports() -> None:
    trace = _new_trace()
    usage = SimpleNamespace(prompt_tokens=100, completion_tokens=7)
    _record_llm_turn(trace, _completion(model="llama3.2:3b", usage=usage))
    _record_llm_turn(trace, _completion(model="llama3.2:3b", usage=usage))

    assert trace["llm_turns"] == 2
    assert trace["served_models"] == ["llama3.2:3b"]
    assert trace["prompt_tokens"] == 200
    assert trace["completion_tokens"] == 14


def test_a_backend_that_says_nothing_adds_only_the_turn() -> None:
    # Gemini's converted response has no model and no usage.
    trace = _new_trace()
    _record_llm_turn(trace, _completion())
    _record_llm_turn(trace, _completion(model=None, usage=None))

    assert trace == {"tool_calls": [], "tool_execution_errors": 0, "llm_turns": 2}


def test_the_agent_turn_records_its_completion() -> None:
    class Provider:
        def create_chat_completion(self, **kwargs):
            return _completion(
                model="served-model",
                usage=SimpleNamespace(prompt_tokens=5, completion_tokens=2),
            )

    trace = _new_trace()
    messages = [{"role": "user", "content": "Hello"}]
    answer = asyncio.run(
        _run_agent_turn(messages, Provider(), "asked-model", [], None, trace)
    )

    assert answer == "Done."
    assert trace["served_models"] == ["served-model"]
    assert trace["llm_turns"] == 1


@pytest.mark.parametrize(
    "url, shown",
    [
        ("http://ergo:11434/v1", "http://ergo:11434/v1"),
        ("https://user:secret@proxy.example/v1?key=abc#x", "https://proxy.example/v1"),
        ("http://[::1]:11434/v1", "http://[::1]:11434/v1"),
        ("", ""),
        (None, ""),
        ("not a url", ""),
        ("http://host:notaport/v1", ""),
    ],
)
def test_an_endpoint_is_shown_without_credentials(url, shown) -> None:
    assert _endpoint_for_display(url) == shown


def test_the_catalog_choice_is_named_with_its_endpoint() -> None:
    chat_llm = {
        "provider": "ollama",
        "model": "llama3.2:3b",
        "ollama_endpoint": "http://ergo:11434/v1",
        "catalog_entry": "cpu",
    }
    trace = _new_trace()
    _record_llm_turn(trace, _completion(model="llama3.2:3b"))

    assert _answered_by(
        "ollama", "llama3.2:3b", chat_llm, "http://ergo:11434/v1", trace
    ) == {
        "provider": "ollama",
        "model": "llama3.2:3b",
        "catalog_entry": "cpu",
        "endpoint": "http://ergo:11434/v1",
        "llm_turns": 1,
    }


def test_a_model_chosen_in_the_request_is_not_the_catalog_entry() -> None:
    chat_llm = {"provider": "ollama", "model": "llama3.2:3b", "catalog_entry": "cpu"}

    info = _answered_by("ollama", "other-model", chat_llm, None, _new_trace())

    assert "catalog_entry" not in info
    assert info["model"] == "other-model"


def test_another_model_than_asked_is_told() -> None:
    trace = _new_trace()
    _record_llm_turn(trace, _completion(model="llama3.2:3b"))
    status = {"base_url": "http://aisa.example/v1"}

    with patch.object(chat_routes, "aisa_status", return_value=status):
        info = _answered_by("aisa", "chat-default", {}, None, trace)

    assert info["model"] == "chat-default"
    assert info["served_model"] == "llama3.2:3b"
    assert info["endpoint"] == "http://aisa.example/v1"


def test_a_hosted_provider_has_no_endpoint_and_no_key() -> None:
    chat_llm = {
        "provider": "openai",
        "model": "gpt-x",
        "openai_api_key": "sk-secret",
        "catalog_entry": "hosted",
    }

    info = _answered_by("openai", "gpt-x", chat_llm, "http://ollama:11434", {})

    assert info == {"provider": "openai", "model": "gpt-x", "catalog_entry": "hosted"}


def test_the_chat_route_answers_with_what_answered() -> None:
    chat_llm = {
        "provider": "ollama",
        "model": "llama3.2:3b",
        "ollama_endpoint": "http://ergo:11434/v1",
        "catalog_entry": "cpu",
    }

    def as_user():
        g.user_id = "u1"
        g.user_role = "user"
        return True, ""

    def fake_run(*args, trace):
        _record_llm_turn(trace, _completion(model="llama3.2:3b"))
        return {"response": "Hi.", "tool_calls": [], "tool_execution_errors": 0}

    with (
        patch("api.auth.verify_request_auth", side_effect=as_user),
        patch.object(chat_routes, "resolve_llm_config", return_value=chat_llm),
        patch.object(chat_routes, "_event_articles", return_value=None),
        patch.object(chat_routes, "run_agent_sync", side_effect=fake_run),
    ):
        response = app.test_client().post("/api/chat", json={"message": "Hello"})

    assert response.status_code == 200
    assert response.get_json()["llm"] == {
        "provider": "ollama",
        "model": "llama3.2:3b",
        "catalog_entry": "cpu",
        "endpoint": "http://ergo:11434/v1",
        "llm_turns": 1,
    }
