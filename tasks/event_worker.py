"""The worker that groups new articles into events (issue #378).

Listens to the changes feed of the ``articles`` database, as the annotation
worker does. A new article gets its embedding (``tasks.event_embedding``)
and its weighted words, is kept for comparison (``tasks.event_store``), is
grouped with the articles of the last days (``tasks.event_groups``), and a
group that several publishers report is written as an Issue
(``tasks.event_issues``).

Off unless ``EVENT_EMBEDDING_ENABLED`` is true: the thread then ends at
once, and no model is loaded. It starts from "now" the first time, so
articles stored before it was switched on are not grouped.

Nothing here writes to an article document.
"""

from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Iterable, Mapping, Optional

import requests

from api.db import fetch_docs_by_ids, query_couchdb
from api.db_constants import ARTICLE_SEARCH_INDEX
from api.db_config import get_couchdb_uri
from api.extensions import get_redis_client
from api.userspace_ops import get_default_userspace
from tasks import event_issues, event_store
from tasks.init import ensure_db
from tasks.event_embedding import (
    article_text,
    embed_article,
    embedding_enabled,
    model_failed,
)
from tasks.event_groups import Article, WordWeights, publisher
from tasks.sections import STREAM_CACHE_KEYS

logger = logging.getLogger(__name__)

# Word weights are fitted again when they are older than this.
WEIGHTS_MAX_AGE = timedelta(hours=24)
# What they are fitted from: the articles of this long, this many at most.
# The comparison of #378 fitted them from a month of articles.
WEIGHTS_CORPUS_AGE = timedelta(days=30)
WEIGHTS_CORPUS_ARTICLES = 40000
WEIGHTS_QUERY_SECONDS = 120
# Weights fitted from fewer articles than this say little about how rare a
# word is (a new installation has few), so they are fitted again sooner.
WEIGHTS_FEW_ARTICLES = 1000
WEIGHTS_MAX_AGE_WHEN_FEW = timedelta(hours=1)
# Articles taken from the changes feed in one round.
BATCH = 100
# After this many rounds that could not be completed the batch is passed
# over, so that one batch cannot hold up the feed for good.
MAX_ATTEMPTS = 20
RETRY_SECONDS = 30
# Between attempts to read the place in the feed when the worker starts.
SEQ_RETRY_SECONDS = 10
SEQ_DOC = "event_groups_last_seq"


class ModelUnavailable(Exception):
    """This round could not embed its articles because the model is not loaded.

    Raised only by the round that tried, so another failure is not taken for
    this one: the model's failed state lasts until a load succeeds.
    """


def _published(doc: Mapping) -> Optional[datetime]:
    value = doc.get("published")
    if not isinstance(value, str) or not value:
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment


def _userspace(doc: Mapping) -> str:
    value = doc.get("userspace") or get_default_userspace()
    return value if isinstance(value, str) else ""


def _is_article(doc: Mapping) -> bool:
    doc_id = doc.get("_id")
    return (
        isinstance(doc_id, str)
        and not doc_id.startswith("_design/")
        and not doc.get("_deleted")
        and isinstance(doc.get("title"), str)
        and isinstance(doc.get("link"), str)
    )


def fit_weights(now: datetime) -> Optional[WordWeights]:
    """Word weights from the stored articles of the last weeks, or None.

    Read from the search index, which holds title and summary, so no
    article document is loaded; bounded in time and in number. Not limited
    to a userspace: the index does not hold it, and how rare a word is in
    the news is much the same for everyone.
    """
    try:
        rows = query_couchdb(
            "articles",
            selector={"published": {"$gte": (now - WEIGHTS_CORPUS_AGE).isoformat()}},
            sort=[{"published": "desc"}],
            fields=["title", "summary"],
            limit=WEIGHTS_CORPUS_ARTICLES,
            use_index=ARTICLE_SEARCH_INDEX,
            timeout=WEIGHTS_QUERY_SECONDS,
            retry=False,
            raise_on_error=True,
        )
    except Exception as exc:
        logger.warning("Could not read articles to fit word weights from: %s", exc)
        return None
    texts = [article_text(row.get("title"), row.get("summary")) for row in rows]
    if not texts:
        return None
    return WordWeights.fit(texts)


def current_weights(userspace: str, now: datetime) -> Optional[WordWeights]:
    """The word weights to use now, fitted again when they have grown old.

    When a new fit cannot be made the old weights are used for as long as
    the store keeps them: week-old weights were found nearly harmless.
    """
    stored = event_store.load_weights(userspace)
    if stored is not None:
        few = stored[0].document_count < WEIGHTS_FEW_ARTICLES
        if now - stored[1] <= (WEIGHTS_MAX_AGE_WHEN_FEW if few else WEIGHTS_MAX_AGE):
            return stored[0]
    started = time.monotonic()
    fitted = fit_weights(now)
    if fitted is None:
        logger.warning("No articles to fit word weights from; using the old ones")
        return stored[0] if stored is not None else None
    event_store.save_weights(userspace, fitted, now)
    logger.info(
        "Fitted word weights from %s articles in %.1f s",
        fitted.document_count,
        time.monotonic() - started,
    )
    return fitted


def _sources(article_ids: list[str]) -> dict[str, event_issues.Source]:
    found = {}
    for doc in fetch_docs_by_ids("articles", article_ids, raise_on_error=True):
        if isinstance(doc.get("link"), str):
            title = doc.get("title")
            found[doc["_id"]] = event_issues.Source(
                doc["link"], title if isinstance(title, str) else ""
            )
    return found


def _invalidate_stream_cache() -> None:
    try:
        client = get_redis_client()
        if client is not None:
            client.delete(*STREAM_CACHE_KEYS)
    except Exception as exc:
        logger.warning("Could not invalidate the stream cache: %s", exc)


def _fresh(
    userspace: str, docs: list[Mapping], now: datetime
) -> Optional[list[tuple[Mapping, datetime]]]:
    """The docs recent enough to link that the store does not have yet, with
    their time; None when the store could not be read."""
    dated = {}
    for doc in docs:
        published = _published(doc)
        if published is not None and published > now - event_store.ARTICLE_TTL:
            dated[doc["_id"]] = (doc, published)
    known = event_store.stored_ids(userspace, sorted(dated))
    if known is None:
        return None
    return [pair for doc_id, pair in dated.items() if doc_id not in known]


def _article(
    doc: Mapping, published: datetime, weights: WordWeights
) -> Optional[Article]:
    """The article to group, or None when it could not be embedded."""
    text = article_text(doc.get("title"), doc.get("summary"))
    embedding = embed_article(doc.get("title"), doc.get("summary"))
    if embedding is None:
        return None
    return Article(
        id=doc["_id"],
        published=published,
        publisher=publisher(doc.get("link"), doc.get("feed_url")),
        embedding=embedding,
        words=weights.vector(text),
    )


def _new_articles(
    userspace: str, docs: list[Mapping], now: datetime
) -> Optional[list[Article]]:
    """The articles of ``docs`` to group now, or None when that is unknown.

    Left out: an article the store has already (the feed shows an article
    again each time it is written to), one too old to link, one without
    text, and one that could not be embedded.
    """
    fresh = _fresh(userspace, docs, now)
    if fresh is None:
        return None
    # No text to compare by: nothing to group, nothing to wait for.
    fresh = [
        (doc, published)
        for doc, published in fresh
        if article_text(doc.get("title"), doc.get("summary")) != ". "
    ]
    if not fresh:
        return []
    weights = current_weights(userspace, now)
    if weights is None:
        return None
    articles = [
        article
        for article in (_article(doc, published, weights) for doc, published in fresh)
        if article is not None
    ]
    if articles:
        return articles
    if model_failed():
        raise ModelUnavailable(f"{len(fresh)} article(s) of {userspace}")
    # Not one could be embedded, though the model is there. Try again later
    # instead of passing the articles over.
    return None


def group_userspace(userspace: str, docs: list[Mapping], now: datetime) -> bool:
    """Group the new articles of one userspace; False when to try again.

    Before a new article is stored it is put on the waiting list. From then
    on it is grouped again by every run until a run completes, whatever
    fails in between, so a round that is given up or passed over loses
    nothing: the store shows the article as known, and the list as not done.
    """
    new = _new_articles(userspace, docs, now)
    if new is None:
        return False
    with event_store.grouping_lock(userspace) as held:
        if not held:
            logger.warning("The grouping of %s is held by another run", userspace)
            return False
        try:
            outcome = _group(userspace, new, now)
        except Exception as exc:
            logger.warning("Could not group the articles of %s: %s", userspace, exc)
            return False
    if outcome is None:
        return True
    if outcome.written:
        _invalidate_stream_cache()
    logger.info(
        "Grouped %s new article(s) of %s: %s Issue write(s), %s merged, %s waiting",
        len(new),
        userspace,
        outcome.written,
        len(outcome.merged),
        len(outcome.waiting),
    )
    return True


def _group(
    userspace: str, new: list[Article], now: datetime
) -> Optional[event_issues.Outcome]:
    """One run under the lock; None when there was nothing to group.

    Raises when Redis or CouchDB fails: a read that failed must not be taken
    for an empty answer, which would make Issues a second time.
    """
    waiting = event_store.load_waiting(userspace, strict=True)
    again = waiting | {article.id for article in new}
    if not again:
        return None
    if new:
        if not event_store.save_waiting(userspace, again):
            raise event_store.StoreUnavailable("the waiting list was not saved")
        for article in new:
            if not event_store.save_article(userspace, article, now):
                raise event_store.StoreUnavailable(f"{article.id} was not stored")
    issues = event_issues.CouchIssues().find(userspace, now - event_store.ARTICLE_TTL)
    # The new articles are read back with the rest, so what is grouped is
    # what the next run will read.
    window = event_store.load_window(userspace, now, strict=True)
    groups = event_issues.load_groups(window, issues, again)
    groups.add([article for article in window if article.id in again])
    outcome = event_issues.sync(
        userspace, groups, issues, _sources, event_issues.CouchIssues(), now
    )
    # If this fails the longer list stays, and its articles are only grouped
    # once more than needed.
    event_store.save_waiting(userspace, outcome.waiting)
    return outcome


def group_articles(docs: Iterable[Mapping], now: Optional[datetime] = None) -> bool:
    """Group the new articles among changed documents; False when to try again."""
    now = now or datetime.now(timezone.utc)
    by_userspace: dict[str, list[Mapping]] = {}
    for doc in docs:
        if isinstance(doc, Mapping) and _is_article(doc) and _userspace(doc):
            by_userspace.setdefault(_userspace(doc), []).append(doc)
    done = True
    for userspace, articles in sorted(by_userspace.items()):
        done = group_userspace(userspace, articles, now) and done
    return done


def _stored_seq(body: object) -> Optional[str]:
    """The place a saved document holds, or None when it holds none.

    A sequence is a string from CouchDB 2 on, a number before that.
    """
    if not isinstance(body, Mapping):
        return None
    seq = body.get("value")
    if isinstance(seq, bool) or not isinstance(seq, (str, int)) or seq == "":
        return None
    return str(seq)


class EventGroupWorker(threading.Thread):
    """Daemon thread that groups the articles the changes feed shows."""

    def __init__(self) -> None:
        threading.Thread.__init__(self)
        self.daemon = True
        self.last_seq = "now"
        self.running = True
        self.attempts = 0

    @property
    def _seq_url(self) -> str:
        return f"{get_couchdb_uri()}config/{SEQ_DOC}"

    def run(self) -> None:
        if not embedding_enabled():
            logger.info("Event groups are off (EVENT_EMBEDDING_ENABLED is not true).")
            return
        logger.info("EventGroupWorker started.")
        # Start-up creates the databases of the worker, but not this one: it
        # is otherwise made by the MCP server, which may not have started.
        ensure_db("issues")
        self.last_seq = self._load_seq()
        while self.running:
            self.process_changes()

    def _load_seq(self) -> str:
        """The place in the feed to go on from; "now" the first time only.

        Only a document that is not there means the first time. Any other
        failure is tried again: starting from "now" then would pass over the
        articles that arrived while the worker was away.
        """
        while self.running:
            try:
                res = requests.get(self._seq_url, timeout=10)
                if res.status_code == 200:
                    seq = _stored_seq(res.json())
                    if seq is not None:
                        return seq
                    logger.error(
                        "EventGroupWorker: %s holds no place in the feed; "
                        "delete it to start from now",
                        SEQ_DOC,
                    )
                elif res.status_code == 404:
                    return "now"
                else:
                    logger.error(
                        "EventGroupWorker: last_seq not read: HTTP %s",
                        res.status_code,
                    )
            except (requests.exceptions.RequestException, ValueError):
                logger.exception("EventGroupWorker: could not load last_seq")
            time.sleep(SEQ_RETRY_SECONDS)
        return "now"

    def _save_seq(self, seq: str) -> None:
        try:
            doc = {"_id": SEQ_DOC, "value": seq}
            res = requests.get(self._seq_url, timeout=10)
            if res.status_code == 200:
                doc["_rev"] = res.json()["_rev"]
            res = requests.put(self._seq_url, json=doc, timeout=10)
            if res.status_code not in (200, 201):
                logger.error("EventGroupWorker: last_seq not saved: %s", res.text)
        except (requests.exceptions.RequestException, ValueError):
            logger.exception("EventGroupWorker: could not save last_seq")

    def process_changes(self) -> None:
        """One round: long-poll the feed, group what it shows, move on."""
        params = {
            "feed": "longpoll",
            "since": self.last_seq,
            "include_docs": "true",
            "limit": BATCH,
            "timeout": 30000,
        }
        try:
            response = requests.get(
                f"{get_couchdb_uri()}articles/_changes", params=params, timeout=35
            )
            if response.status_code != 200:
                logger.error("EventGroupWorker: feed answered %s", response.status_code)
                time.sleep(10)
                return
            data = response.json()
        except (requests.exceptions.RequestException, ValueError):
            logger.exception("EventGroupWorker: changes feed error")
            time.sleep(5)
            return

        docs = [c["doc"] for c in data.get("results", []) if c.get("doc")]
        try:
            done = group_articles(docs)
        except ModelUnavailable as exc:
            # No batch can be grouped without the model, so passing this one
            # over would only lose it. It stays until a load succeeds.
            logger.warning("EventGroupWorker: no embedding model, waiting: %s", exc)
            time.sleep(RETRY_SECONDS)
            return
        except Exception:
            logger.exception("EventGroupWorker: grouping failed")
            done = False
        if not done:
            self.attempts += 1
            if self.attempts < MAX_ATTEMPTS:
                time.sleep(RETRY_SECONDS)
                return
            logger.error(
                "EventGroupWorker: passing over %s change(s) after %s attempts",
                len(docs),
                self.attempts,
            )
        self.attempts = 0
        if data.get("last_seq"):
            self.last_seq = data["last_seq"]
            self._save_seq(self.last_seq)


event_group_worker = EventGroupWorker()
