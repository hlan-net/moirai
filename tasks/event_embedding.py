"""The embedding of an article, for event groups (issue #378).

``tasks.event_groups`` links two articles by an embedding of title and
summary. This module computes it, in the process that asks, with a small
multilingual model run by ``fastembed`` (ONNX, no GPU). On a Raspberry Pi 4
one article takes about 0.3 seconds and the model under 1 GB of memory.

Off unless ``EVENT_EMBEDDING_ENABLED`` is true, so a workload that does not
compute embeddings never loads the model. The model is downloaded at first
use into ``EMBEDDING_MODEL_DIR``, which should be a persistent volume: it is
not part of the image.

The thresholds of ``tasks.event_groups`` belong to this model and to the
text built by ``article_text``. Changing either means measuring them again.
"""

from __future__ import annotations

import logging
import os
import re
import threading
import time
from typing import Optional

from bs4 import BeautifulSoup

from tasks.event_groups import normalise

try:
    from fastembed import TextEmbedding
except ImportError:  # the library is optional where embeddings are off
    TextEmbedding = None

logger = logging.getLogger(__name__)

EMBEDDING_MODEL = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
DEFAULT_MODEL_DIR = "/data/models"
DEFAULT_THREADS = 2
MAX_THREADS = 64
# The summary is cut to this many characters, as in the comparison of #378.
SUMMARY_CHARS = 600
# After a failed load the model is not tried again for this long.
RETRY_AFTER_SECONDS = 600

_TRUE = frozenset({"1", "true", "yes", "on"})
_WHITESPACE = re.compile(r"\s+")


def embedding_enabled() -> bool:
    return os.environ.get("EVENT_EMBEDDING_ENABLED", "").strip().lower() in _TRUE


def model_dir() -> str:
    return os.environ.get("EMBEDDING_MODEL_DIR", "").strip() or DEFAULT_MODEL_DIR


def embedding_threads() -> int:
    """Threads for the model; two were as fast as four for single articles."""
    raw = os.environ.get("EMBEDDING_THREADS")
    if raw is None:
        return DEFAULT_THREADS
    try:
        threads = int(raw)
    except ValueError:
        threads = 0
    if not 1 <= threads <= MAX_THREADS:
        logger.warning(
            "EMBEDDING_THREADS=%r is not a whole number from 1 to %s; using %s",
            raw,
            MAX_THREADS,
            DEFAULT_THREADS,
        )
        return DEFAULT_THREADS
    return threads


def _plain(text: object) -> str:
    """Text without markup, on one line."""
    if not isinstance(text, str) or not text:
        return ""
    if "<" in text:
        text = BeautifulSoup(text, "html.parser").get_text(" ")
    return _WHITESPACE.sub(" ", text).strip()


def article_text(title: object, summary: object) -> str:
    """The text an article is embedded and compared by: title, then summary."""
    return f"{_plain(title)}. {_plain(summary)[:SUMMARY_CHARS]}"


class _Embedder:
    """Loads the model once, on first use, and remembers a failed load."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._model = None
        self._failed_at: Optional[float] = None

    def _load(self):
        if self._model is not None:
            return self._model
        if (
            self._failed_at is not None
            and time.monotonic() - self._failed_at < RETRY_AFTER_SECONDS
        ):
            return None
        if TextEmbedding is None:
            logger.warning(
                "Event embeddings are enabled but fastembed is not installed."
            )
            self._failed_at = time.monotonic()
            return None
        try:
            started = time.monotonic()
            self._model = TextEmbedding(
                EMBEDDING_MODEL, cache_dir=model_dir(), threads=embedding_threads()
            )
            logger.info(
                "Loaded the embedding model %s from %s in %.1f s",
                EMBEDDING_MODEL,
                model_dir(),
                time.monotonic() - started,
            )
            self._failed_at = None
        except Exception as exc:  # a download or a model file can fail in many ways
            logger.error("Could not load the embedding model: %s", exc)
            self._failed_at = time.monotonic()
        return self._model

    def embed(self, text: str) -> Optional[tuple[float, ...]]:
        with self._lock:
            model = self._load()
            if model is None:
                return None
            try:
                vector = next(iter(model.embed([text])))
            except Exception as exc:
                logger.error("Could not embed an article: %s", exc)
                return None
        return normalise([float(value) for value in vector])

    def failed(self) -> bool:
        with self._lock:
            return self._model is None and self._failed_at is not None

    def reset(self) -> None:
        with self._lock:
            self._model = None
            self._failed_at = None


_embedder = _Embedder()


def model_failed() -> bool:
    """True from a failed load of the model until a load succeeds."""
    return _embedder.failed()


def embed_article(title: object, summary: object) -> Optional[tuple[float, ...]]:
    """Return the unit-length embedding of an article, or None.

    None when embeddings are off, the library or the model is not available,
    or the article has no text. A caller then leaves the article without an
    embedding, and so without an event group, rather than failing ingestion.
    """
    if not embedding_enabled():
        return None
    text = article_text(title, summary)
    if text == ". ":
        return None
    return _embedder.embed(text)
