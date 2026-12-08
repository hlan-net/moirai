"""Short-lived working storage for event groups (issue #378).

The grouping in ``tasks.event_groups`` compares a new article with the
articles of the last few days. What it needs of each (when it was published,
by whom, its embedding, its weighted words) is kept here, in Redis, and not
on the article documents: articles are the highest-volume documents, and a
write to one shows in the changes feed that other workers listen to.

Everything here can be computed again from the articles, so it expires by
itself (``ARTICLE_TTL``) and a missing or failing Redis only means there is
nothing to compare with: every function then returns empty-handed instead
of raising.

Keys (one shared space since #438; before, each had a userspace after
``events:``. Those expire by themselves except the window, which had no TTL:
``drop_old_windows()`` removes them):
    events:article:<article id>   one article, JSON, with a TTL
    events:window                 sorted set of article ids by time
    events:weights                the word weights, JSON
    events:waiting                ids of articles to group again
    events:lock                   the one-run-at-a-time lock
"""

from __future__ import annotations

import base64
import json
import logging
import math
import struct
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Iterable, Iterator, Optional

from api.extensions import get_redis_client
from tasks.event_groups import (
    GROUP_MAX_SPAN,
    LINK_WINDOW,
    Article,
    WordWeights,
    language_code,
)

logger = logging.getLogger(__name__)

# An article is read while it can still link (LINK_WINDOW) and its group can
# still merge (GROUP_MAX_SPAN); it is kept that long, and no longer.
ARTICLE_TTL = LINK_WINDOW + GROUP_MAX_SPAN
# Word weights are refitted about once a day; kept longer so that a missed
# refit leaves week-old weights, which the comparison found nearly harmless.
WEIGHTS_TTL = timedelta(days=14)
# The length of an embedding of the model in tasks.event_embedding. Similarity
# is a dot product, which would quietly compare only the first numbers of two
# embeddings of different lengths, so every stored one must have this length.
EMBEDDING_DIMENSIONS = 384
# The grouping lock frees itself after this long, and a run waits this long
# for it before giving up until the next round.
LOCK_SECONDS = 300
LOCK_WAIT = 30

# Takes out of the index the ids whose record is still as the reader saw it:
# missing, or the same damaged text. Redis runs it as one step, so an article
# saved again between the read and this clean-up keeps its place in the index
# whichever of the two comes first.
#   KEYS[1] the index, KEYS[i + 1] the record of the i-th id
#   ARGV[2i - 1] the i-th id, ARGV[2i] the record as read ("" when missing)
_REMOVE_STALE = """
local removed = 0
for i = 1, #KEYS - 1 do
  local current = redis.call('GET', KEYS[i + 1])
  local seen = ARGV[2 * i]
  if current == false or (seen ~= '' and current == seen) then
    removed = removed + redis.call('ZREM', KEYS[1], ARGV[2 * i - 1])
  end
end
return removed
"""


class StoreUnavailable(RuntimeError):
    """Redis is missing or failing, where a caller asked to be told."""


OLD_WINDOW_PATTERN = "events:window:*"


def drop_old_windows() -> int:
    """Delete the per-userspace windows of the releases before #438.

    ``events:window:<userspace>`` had no TTL, so nothing else would remove
    it. The window of now, ``events:window``, does not match the pattern.
    Returns how many were deleted; never raises.
    """
    client = get_redis_client()
    if client is None:
        return 0
    try:
        keys = list(client.scan_iter(match=OLD_WINDOW_PATTERN))
        if keys:
            client.delete(*keys)
        return len(keys)
    except Exception as exc:
        logger.warning("Could not delete the old event windows: %s", exc)
        return 0


def _article_key(article_id: str) -> str:
    return f"events:article:{article_id}"


WINDOW_KEY = "events:window"
WEIGHTS_KEY = "events:weights"
WAITING_KEY = "events:waiting"
LOCK_KEY = "events:lock"


def pack_embedding(embedding: tuple[float, ...]) -> str:
    """An embedding as base64 of 32-bit floats: a quarter of its JSON size."""
    return base64.b64encode(struct.pack(f"<{len(embedding)}f", *embedding)).decode()


def unpack_embedding(text: str) -> tuple[float, ...]:
    # Strict: by default b64decode drops characters it does not know, and
    # damaged text would come back as a shorter or empty embedding.
    raw = base64.b64decode(text, validate=True)
    if not raw or len(raw) % 4:
        raise ValueError("not a sequence of 32-bit floats")
    if len(raw) // 4 != EMBEDDING_DIMENSIONS:
        raise ValueError(f"not an embedding of {EMBEDDING_DIMENSIONS} numbers")
    values = struct.unpack(f"<{len(raw) // 4}f", raw)
    if not all(math.isfinite(value) for value in values):
        # NaN compares false with everything: the article would stay in the
        # window and never be grouped.
        raise ValueError("the embedding holds a value that is not a number")
    return values


def _utc(moment: datetime) -> datetime:
    if moment.tzinfo is None:
        return moment.replace(tzinfo=timezone.utc)
    return moment


def _publisher(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("publisher is not text")
    return value


def _words(value: object) -> dict[str, float]:
    """The weighted words of a stored record, or ValueError if it is not that."""
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError("words is not a mapping")
    for word, weight in value.items():
        if (
            isinstance(weight, bool)
            or not isinstance(weight, (int, float))
            or not math.isfinite(weight)
        ):
            raise ValueError(f"the weight of {word!r} is not a number")
    return value


def save_article(article: Article, now: Optional[datetime] = None) -> bool:
    """Keep an article for comparison until it can no longer link or merge.

    Its lifetime counts from when it was published, not from now: an article
    that arrives late is kept only for what is left, and one already too old
    to link or merge is not stored at all.
    """
    client = get_redis_client()
    if client is None:
        return False
    if len(article.embedding) != EMBEDDING_DIMENSIONS:
        logger.warning(
            "Not storing article %s: its embedding has %s numbers, not %s",
            article.id,
            len(article.embedding),
            EMBEDDING_DIMENSIONS,
        )
        return False
    published = _utc(article.published)
    now = _utc(now or datetime.now(timezone.utc))
    remaining = int((published + ARTICLE_TTL - now).total_seconds())
    if remaining <= 0:
        return False
    record = json.dumps(
        {
            "published": published.isoformat(),
            "publisher": article.publisher,
            "embedding": pack_embedding(article.embedding),
            "words": dict(article.words),
            "language": article.language,
        }
    )
    try:
        client.set(
            _article_key(article.id),
            record,
            ex=min(remaining, int(ARTICLE_TTL.total_seconds())),
        )
        client.zadd(WINDOW_KEY, {article.id: published.timestamp()})
        return True
    except Exception as exc:  # Redis being away must not stop ingestion
        logger.warning("Could not store article %s for grouping: %s", article.id, exc)
        return False


def load_window(now: Optional[datetime] = None, strict: bool = False) -> list[Article]:
    """The stored articles young enough to link or merge, oldest first.

    When Redis is missing or failing the answer is empty, as when nothing is
    stored. With ``strict`` that raises ``StoreUnavailable`` instead, for a
    caller that would do harm by taking "unknown" for "nothing".
    """
    client = get_redis_client()
    if client is None:
        if strict:
            raise StoreUnavailable("no Redis to read the stored articles from")
        return []
    now = _utc(now or datetime.now(timezone.utc))
    oldest = (now - ARTICLE_TTL).timestamp()
    try:
        client.zremrangebyscore(WINDOW_KEY, "-inf", f"({oldest}")
        ids = client.zrangebyscore(WINDOW_KEY, oldest, "+inf")
        if not ids:
            return []
        records = client.mget([_article_key(i) for i in ids])
    except Exception as exc:
        logger.warning("Could not read the articles stored for grouping: %s", exc)
        if strict:
            raise StoreUnavailable(str(exc)) from exc
        return []

    articles = []
    stale: dict[str, str] = {}  # id -> the record as read, "" when missing
    for article_id, record in zip(ids, records):
        if record is None:
            stale[article_id] = ""  # expired early, or evicted
            continue
        try:
            data = json.loads(record)
            articles.append(
                Article(
                    id=article_id,
                    published=_utc(datetime.fromisoformat(data["published"])),
                    publisher=_publisher(data["publisher"]),
                    embedding=unpack_embedding(data["embedding"]),
                    words=_words(data.get("words")),
                    # A record of before #469 has none: not known.
                    language=language_code(data.get("language")),
                )
            )
        except (ValueError, KeyError, TypeError, struct.error) as exc:
            stale[article_id] = record  # do not read and log it again
            logger.warning("Skipping a damaged grouping record %s: %s", article_id, exc)
    if stale:
        # The index has no lifetime of its own; without this it would keep
        # the ids of evicted or damaged records until their scores age out.
        keys = [WINDOW_KEY]
        arguments = []
        for article_id, seen in stale.items():
            keys.append(_article_key(article_id))
            arguments += [article_id, seen]
        try:
            client.eval(_REMOVE_STALE, len(keys), *keys, *arguments)
        except Exception as exc:
            logger.warning("Could not clean the grouping index: %s", exc)
    return articles


def _count(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError("a count is not a whole number")
    return value


def _weights(data: object) -> WordWeights:
    """The stored word weights, or ValueError if the record is not that.

    Checked here so that damaged weights are refused when they are read and
    not when a text is weighted with them, deep in ingestion.
    """
    if not isinstance(data, dict):
        raise ValueError("the weights record is not a mapping")
    frequency = data.get("document_frequency")
    if not isinstance(frequency, dict):
        raise ValueError("document_frequency is not a mapping")
    total = _count(data.get("document_count"))
    for word, count in frequency.items():
        # A word cannot be in more articles than there are. Such a count
        # would weigh the word below one that is in every article.
        if _count(count) > total:
            raise ValueError(f"{word!r} is counted in more articles than there are")
    return WordWeights(total, frequency)


def save_weights(weights: WordWeights, fitted_at: Optional[datetime] = None) -> bool:
    client = get_redis_client()
    if client is None:
        return False
    fitted_at = _utc(fitted_at or datetime.now(timezone.utc))
    record = json.dumps({"fitted_at": fitted_at.isoformat(), **weights.to_dict()})
    try:
        client.set(WEIGHTS_KEY, record, ex=int(WEIGHTS_TTL.total_seconds()))
        return True
    except Exception as exc:
        logger.warning("Could not store the word weights: %s", exc)
        return False


def load_weights() -> Optional[tuple[WordWeights, datetime]]:
    """The stored word weights and when they were fitted, or None."""
    client = get_redis_client()
    if client is None:
        return None
    try:
        record = client.get(WEIGHTS_KEY)
        if record is None:
            return None
        data = json.loads(record)
        return _weights(data), _utc(datetime.fromisoformat(data["fitted_at"]))
    except Exception as exc:
        logger.warning("Could not read the word weights: %s", exc)
        return None


def stored_ids(article_ids: list[str]) -> Optional[set[str]]:
    """Which of these articles are in the index already, or None if unknown.

    None, and not an empty set, when Redis is missing or failing: a caller
    that took "unknown" for "none of them" would group every article again.
    """
    client = get_redis_client()
    if client is None:
        return None
    if not article_ids:
        return set()
    try:
        scores = client.zmscore(WINDOW_KEY, article_ids)
    except Exception as exc:
        logger.warning("Could not ask which articles are stored for grouping: %s", exc)
        return None
    return {i for i, score in zip(article_ids, scores) if score is not None}


def save_waiting(article_ids: Iterable[str]) -> bool:
    """Keep the articles of groups that could not be stored as an Issue yet.

    ``tasks.event_issues.sync`` reports them, and the next run hands them to
    the grouping again. They replace the ones of the run before.
    """
    client = get_redis_client()
    if client is None:
        return False
    ids = sorted(set(article_ids))
    try:
        if ids:
            client.set(
                WAITING_KEY,
                json.dumps(ids),
                ex=int(ARTICLE_TTL.total_seconds()),
            )
        else:
            client.delete(WAITING_KEY)
        return True
    except Exception as exc:
        logger.warning("Could not store the articles that wait for an Issue: %s", exc)
        return False


def load_waiting(strict: bool = False) -> set[str]:
    """The articles the last run left waiting; empty when there are none.

    Empty also when Redis is missing or failing, unless ``strict``, which
    then raises ``StoreUnavailable``: a caller that writes the list back
    must not take "unknown" for "none".
    """
    client = get_redis_client()
    if client is None:
        if strict:
            raise StoreUnavailable("no Redis to read the waiting articles from")
        return set()
    try:
        record = client.get(WAITING_KEY)
    except Exception as exc:
        logger.warning("Could not read the articles that wait for an Issue: %s", exc)
        if strict:
            raise StoreUnavailable(str(exc)) from exc
        return set()
    try:
        ids = json.loads(record) if record else []
    except ValueError:
        ids = None  # a damaged record: nothing can be read from it
    if not isinstance(ids, list):
        return set()
    return {i for i in ids if isinstance(i, str)}


@contextmanager
def grouping_lock() -> Iterator[bool]:
    """Hold the one-run-at-a-time lock; yields whether held.

    A run of the grouping reads the groups, adds articles and writes Issues
    (``tasks.event_issues``), and two runs at once would each make an Issue
    for their part of one event. The lock frees itself after
    ``LOCK_SECONDS``, so a worker that died holding it does not stop the
    grouping for good; a run must be well within that.
    """
    client = get_redis_client()
    if client is None:
        yield False
        return
    lock = None
    try:
        lock = client.lock(LOCK_KEY, timeout=LOCK_SECONDS, blocking_timeout=LOCK_WAIT)
        held = bool(lock.acquire())
    except Exception as exc:
        logger.warning("Could not take the grouping lock: %s", exc)
        held = False
    try:
        yield held
    finally:
        if held:
            try:
                lock.release()
            except Exception as exc:  # it had run out, or Redis went away
                logger.warning("Could not release the grouping lock: %s", exc)
