"""Unit tests for tasks/event_embedding.py (#378). The model itself is mocked."""

import math
from unittest.mock import MagicMock, patch

import pytest

from tasks import event_embedding
from tasks.event_embedding import article_text, embed_article


@pytest.fixture(autouse=True)
def _fresh_embedder(monkeypatch):
    for name in ("EVENT_EMBEDDING_ENABLED", "EMBEDDING_MODEL_DIR", "EMBEDDING_THREADS"):
        monkeypatch.delenv(name, raising=False)
    event_embedding._embedder.reset()
    yield
    event_embedding._embedder.reset()


def _model(vector=(3.0, 4.0)) -> MagicMock:
    model = MagicMock()
    model.embed.side_effect = lambda texts: iter([list(vector)])
    return model


# --- the text -----------------------------------------------------------------


def test_article_text_is_title_then_summary() -> None:
    assert article_text("Storm closes port", "Ships wait at sea.") == (
        "Storm closes port. Ships wait at sea."
    )


def test_article_text_drops_markup_and_folds_whitespace() -> None:
    summary = "<p>Ships   wait\n at <b>sea</b>.</p><img src='x.jpg'>"

    assert article_text("Storm  closes\tport", summary) == (
        "Storm closes port. Ships wait at sea ."
    )


def test_article_text_cuts_a_long_summary() -> None:
    text = article_text("T", "x" * 1000)

    assert text == "T. " + "x" * event_embedding.SUMMARY_CHARS


@pytest.mark.parametrize("summary", [None, "", 12, ["a"]])
def test_article_text_takes_a_missing_or_odd_summary_as_empty(summary) -> None:
    assert article_text("Title", summary) == "Title. "


# --- switches -----------------------------------------------------------------


def test_embeddings_are_off_by_default_and_the_model_is_not_loaded() -> None:
    with patch("tasks.event_embedding.TextEmbedding") as loader:
        assert embed_article("Title", "Summary") is None

    loader.assert_not_called()


@pytest.mark.parametrize("value", ["true", "TRUE", "1", "yes", " on "])
def test_embeddings_can_be_switched_on(monkeypatch, value) -> None:
    monkeypatch.setenv("EVENT_EMBEDDING_ENABLED", value)

    assert event_embedding.embedding_enabled()


@pytest.mark.parametrize("value", ["false", "0", "", "maybe"])
def test_other_values_leave_embeddings_off(monkeypatch, value) -> None:
    monkeypatch.setenv("EVENT_EMBEDDING_ENABLED", value)

    assert not event_embedding.embedding_enabled()


@pytest.mark.parametrize(
    "value, expected", [(None, 2), ("4", 4), ("1", 1), ("0", 2), ("many", 2), ("65", 2)]
)
def test_threads_setting(monkeypatch, value, expected) -> None:
    if value is not None:
        monkeypatch.setenv("EMBEDDING_THREADS", value)

    assert event_embedding.embedding_threads() == expected


# --- embedding ----------------------------------------------------------------


def test_the_embedding_has_unit_length(monkeypatch) -> None:
    monkeypatch.setenv("EVENT_EMBEDDING_ENABLED", "true")

    with patch("tasks.event_embedding.TextEmbedding", return_value=_model((3.0, 4.0))):
        vector = embed_article("Title", "Summary")

    assert vector == pytest.approx((0.6, 0.8))
    assert math.sqrt(sum(v * v for v in vector)) == pytest.approx(1)


def test_the_model_gets_the_article_text_and_the_settings(monkeypatch) -> None:
    monkeypatch.setenv("EVENT_EMBEDDING_ENABLED", "true")
    monkeypatch.setenv("EMBEDDING_MODEL_DIR", "/models")
    monkeypatch.setenv("EMBEDDING_THREADS", "3")
    model = _model()

    with patch("tasks.event_embedding.TextEmbedding", return_value=model) as loader:
        embed_article("Storm", "<p>Port closed</p>")

    loader.assert_called_once_with(
        event_embedding.EMBEDDING_MODEL, cache_dir="/models", threads=3
    )
    model.embed.assert_called_once_with(["Storm. Port closed"])


def test_the_model_is_loaded_once(monkeypatch) -> None:
    monkeypatch.setenv("EVENT_EMBEDDING_ENABLED", "true")

    with patch("tasks.event_embedding.TextEmbedding", return_value=_model()) as loader:
        embed_article("One", "a")
        embed_article("Two", "b")

    assert loader.call_count == 1


def test_an_article_without_text_is_not_embedded(monkeypatch) -> None:
    monkeypatch.setenv("EVENT_EMBEDDING_ENABLED", "true")

    with patch("tasks.event_embedding.TextEmbedding") as loader:
        assert embed_article("", None) is None

    loader.assert_not_called()


def test_a_missing_library_gives_no_embedding(monkeypatch) -> None:
    monkeypatch.setenv("EVENT_EMBEDDING_ENABLED", "true")

    with patch("tasks.event_embedding.TextEmbedding", None):
        assert embed_article("Title", "Summary") is None


def test_a_failed_load_is_not_repeated_at_once_and_is_tried_again_later(
    monkeypatch,
) -> None:
    monkeypatch.setenv("EVENT_EMBEDDING_ENABLED", "true")
    clock = {"now": 1000.0}
    monkeypatch.setattr(event_embedding.time, "monotonic", lambda: clock["now"])
    loader = MagicMock(side_effect=[OSError("no network"), _model()])

    with patch("tasks.event_embedding.TextEmbedding", loader):
        assert embed_article("Title", "Summary") is None
        assert embed_article("Title", "Summary") is None
        assert loader.call_count == 1

        assert event_embedding.model_failed() is True

        clock["now"] += event_embedding.RETRY_AFTER_SECONDS + 1
        # Still failed while the next load is only due, not yet made.
        assert event_embedding.model_failed() is True
        assert embed_article("Title", "Summary") is not None
        assert loader.call_count == 2
        assert event_embedding.model_failed() is False


def test_a_model_that_was_never_asked_for_has_not_failed() -> None:
    assert event_embedding.model_failed() is False


def test_a_failure_while_embedding_gives_no_embedding(monkeypatch) -> None:
    monkeypatch.setenv("EVENT_EMBEDDING_ENABLED", "true")
    model = MagicMock()
    model.embed.side_effect = RuntimeError("bad input")

    with patch("tasks.event_embedding.TextEmbedding", return_value=model):
        assert embed_article("Title", "Summary") is None


def test_the_store_expects_the_length_of_this_model() -> None:
    # paraphrase-multilingual-MiniLM-L12-v2 gives 384 numbers. The store
    # refuses any other length; changing the model means changing both.
    from tasks import event_store

    assert event_embedding.EMBEDDING_MODEL.endswith("MiniLM-L12-v2")
    assert event_store.EMBEDDING_DIMENSIONS == 384
