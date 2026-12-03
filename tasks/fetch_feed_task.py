from datetime import datetime, timedelta, timezone
import hashlib
import logging
import secrets
import threading
import time

import feedparser
import requests

from api.db_config import get_couchdb_uri
from .favicon_fetcher import fetch_favicon_url
from .feed_state import (
    apply_fetch_success,
    modify_registry,
    parse_retry_after,
    record_fetch_error,
    record_fetch_outcome,
    respect_server_interval,
    server_interval,
    store_server_interval,
)

logger = logging.getLogger(__name__)

# What _store_content did with a 200 answer's body.
CONTENT_STORED = "stored"
CONTENT_UNCHANGED = "unchanged"
CONTENT_FAILED = "failed"


class FetchFeedTask(threading.Thread):
    def __init__(
        self,
        feed_id: str,
        url: str,
        original_url: str,
        delay_ignored: int = 0,
        etag: str | None = None,
        last_modified: str | None = None,
        manual: bool = False,
    ) -> None:
        threading.Thread.__init__(self)
        # A fetch asked for by hand resets the feed's backoff (#414).
        self.manual = manual
        # What a 200 answer held, when it was not a feed with entries (#416):
        # "unparseable" or "no_entries"; None for a feed with entries.
        self.parse_problem: str | None = None
        # The feed's <ttl>, in minutes, from the last body parsed, and the
        # server's interval named by a 200 answer: None before one, 0.0 when
        # the answer asks for no wait or names none (#415).
        self.ttl: object = None
        self.server_interval_s: float | None = None
        self.feed_id = feed_id
        self.url = url  # The current URL of the feed
        self.original_url = original_url  # The unchanging original URL
        self.etag = etag
        self.last_modified = last_modified

        base_url = get_couchdb_uri()
        self.registry_url = base_url + "feeds"
        self.content_url = base_url + "feed_content"
        self.user_agent = "MoiraiBot/1.0 (+https://github.com/hlan-net/moirai)"

    def run(self) -> None:
        # Add random jitter to avoid thundering herd when started as raw threads
        time.sleep(1 + secrets.randbelow(29))
        self.fetch_url()

    def fetch_url(self) -> None:
        try:
            # Ensure databases exist (this is an init container responsibility, but kept for robustness)
            requests.put(self.registry_url, timeout=10)
            requests.put(self.content_url, timeout=10)

            headers = {"User-Agent": self.user_agent}
            if self.etag:
                headers["If-None-Match"] = self.etag
            if self.last_modified:
                headers["If-Modified-Since"] = self.last_modified
            response = requests.get(self.url, headers=headers, timeout=30)
            self.handle_response(response)
        except requests.exceptions.RequestException as e:
            error_msg = f"Error fetching {self.url}: {e}"
            logger.error(error_msg)
            self.record_fetch_error(str(e))

    def handle_response(self, response: requests.Response) -> None:
        if response.status_code == 304:
            logger.info(f"Feed not modified (HTTP 304): {self.url}")
            # A 304 carries no body, so no <ttl>: the stored interval stays
            # unless this answer's Cache-Control names one (or asks for none).
            wait = server_interval(self._header(response, "Cache-Control"))
            # The success and the outcome in one conflict-safe write.
            record_fetch_outcome(
                self.feed_id,
                0,
                manual=self.manual,
                fetched=True,
                server_interval_s=None if wait is None else wait.total_seconds(),
            )
            return

        if response.status_code != 200:
            error_msg = f"HTTP {response.status_code}"
            logger.error(
                f"Failed to fetch: {self.url} with status code: {response.status_code}"
            )
            retry_after = None
            if response.status_code in (429, 503):
                retry_after = parse_retry_after(
                    self._header(response, "Retry-After"), datetime.now(timezone.utc)
                )
            self.record_fetch_error(error_msg, retry_after=retry_after)
            return

        logger.info(f"Successfully fetched: {self.url}")
        self.clear_fetch_error()

        # Process articles first to extract title
        feed_title = self.process_articles(response.text)

        # Check for redirect
        final_url = response.url
        is_redirect = bool(final_url and final_url.rstrip("/") != self.url.rstrip("/"))
        if is_redirect:
            logger.info(f"Redirect detected: {self.url} -> {final_url}")

        response_headers = getattr(response, "headers", None) or {}
        etag = response_headers.get("ETag")
        last_modified = response_headers.get("Last-Modified")

        # The body's <ttl> is known now; nothing named means no wait.
        wait = server_interval(self._header(response, "Cache-Control"), self.ttl)
        self.server_interval_s = wait.total_seconds() if wait else 0.0

        # Pass feed_id directly
        self._update_registry(
            self.feed_id,
            feed_title,
            final_url,
            is_redirect,
            etag=etag,
            last_modified=last_modified,
        )
        stored = self._store_content(self.feed_id, response, final_url, is_redirect)
        # A changed body is read by the enrichment worker, which knows how many
        # of its articles are new and records the outcome (#414). An unchanged
        # one brings nothing new; a manual fetch resets the backoff either way.
        # When the body could not be stored nothing is known: no outcome.
        if stored == CONTENT_UNCHANGED or self.manual:
            record_fetch_outcome(self.feed_id, 0, manual=self.manual)

    @staticmethod
    def _header(response: requests.Response, name: str) -> str | None:
        headers = getattr(response, "headers", None) or {}
        try:
            value = headers.get(name)
        except AttributeError:
            return None
        return value if isinstance(value, str) else None

    def process_articles(self, content: str) -> str:
        """Extract the feed title, and note whether the body is a feed at all."""
        try:
            feed = feedparser.parse(content)
        except Exception as e:
            logger.error(f"Error parsing feed for title: {e}")
            self.parse_problem = "unparseable"
            return ""
        self.ttl = feed.feed.get("ttl")
        if feed.entries:
            self.parse_problem = None
        elif feed.get("bozo") and not feed.feed:
            self.parse_problem = "unparseable"
        else:
            self.parse_problem = "no_entries"
        return feed.feed.get("title", "")

    def _update_registry(
        self,
        feed_id: str,
        feed_title: str,
        final_url: str,
        is_redirect: bool,
        etag: str | None = None,
        last_modified: str | None = None,
    ) -> None:
        """Update feed registry with title, resolved URL and favicon.

        Conflict-safe (``modify_registry``): a write that loses to another,
        such as the enrichment worker's outcome, is tried again on a fresh
        read instead of being lost or overwriting the other.
        """
        favicon: dict[str, str | None] = {}

        def change(reg_doc: dict) -> bool:
            changed = self._apply_registry_update(
                reg_doc,
                feed_title,
                final_url,
                is_redirect,
                etag=etag,
                last_modified=last_modified,
                favicon=favicon,
            )
            if changed:
                logger.info(
                    f"Updating registry for {reg_doc.get('original_url', feed_id)} "
                    f"(Title: {feed_title}, URL: {final_url})"
                )
            return changed

        modify_registry(feed_id, change)

    def _apply_registry_update(
        self,
        reg_doc: dict,
        feed_title: str,
        final_url: str,
        is_redirect: bool,
        etag: str | None = None,
        last_modified: str | None = None,
        favicon: dict[str, str | None] | None = None,
    ) -> bool:
        """Apply what a 200 answer says about the feed; whether it changed.

        ``favicon`` caches the favicon lookup across retries of the write.
        """
        url_changes = is_redirect and reg_doc.get("url") != final_url
        changed = self._apply_parse_problem(reg_doc)
        # The server's own interval, from this answer (#415), and at once the
        # floor it puts on the next fetch: a changed body's outcome comes
        # later from the enrichment worker, or not at all if that fails.
        changed = store_server_interval(reg_doc, self.server_interval_s) or changed
        changed = (
            respect_server_interval(reg_doc, datetime.now(timezone.utc)) or changed
        )
        for field, value in (
            ("title", feed_title),
            ("url", final_url if is_redirect else None),
            ("etag", etag),
            ("last_modified", last_modified),
        ):
            if value and reg_doc.get(field) != value:
                reg_doc[field] = value
                changed = True

        # Fetch and store favicon if not already present or if URL changed
        if not reg_doc.get("favicon_url") or url_changes:
            changed = self._apply_favicon(reg_doc, final_url, favicon) or changed
        return changed

    @staticmethod
    def _apply_favicon(
        reg_doc: dict, final_url: str, favicon: dict[str, str | None] | None
    ) -> bool:
        """Look up the favicon (once across retries, in ``favicon``) and
        store it; whether it changed."""
        cache = favicon if favicon is not None else {}
        if "url" not in cache:
            cache["url"] = fetch_favicon_url(final_url)
        if cache["url"] and reg_doc.get("favicon_url") != cache["url"]:
            reg_doc["favicon_url"] = cache["url"]
            return True
        return False

    def _apply_parse_problem(self, reg_doc: dict) -> bool:
        """Record, or clear, what was wrong with the body (#416)."""
        if self.parse_problem:
            if reg_doc.get("last_fetch_problem") == self.parse_problem:
                return False
            reg_doc["last_fetch_problem"] = self.parse_problem
            return True
        return reg_doc.pop("last_fetch_problem", None) is not None

    def _store_content(
        self,
        feed_id: str,
        response: requests.Response,
        final_url: str,
        is_redirect: bool,
    ) -> str:
        """Store the latest feed content if it has changed.

        Returns ``CONTENT_STORED`` (a changed body, which the enrichment
        worker will read), ``CONTENT_UNCHANGED`` (the stored body has the same
        hash) or ``CONTENT_FAILED`` (``feed_content`` could not be read or
        written: nothing is known about the body).
        """
        body_hash = hashlib.sha256(response.text.encode("utf-8")).hexdigest()
        doc = {
            "url": final_url,  # Store final resolved URL
            "feed_id": feed_id,  # Link content to stable feed_id
            "headers": dict(response.headers),
            "body": response.text,
            "body_hash": body_hash,
            "fetched_at": time.time(),
            # The enrichment worker records the outcome of a changed body; a
            # manual fetch resets the backoff there too (#414).
            "manual": self.manual,
        }

        try:
            # Get current content doc to check revision and change
            res = requests.get(f"{self.content_url}/{feed_id}", timeout=10)
            if res.status_code == 200:
                current_doc = res.json()
                current_body_hash = (
                    current_doc.get("body_hash")
                    or hashlib.sha256(
                        current_doc.get("body", "").encode("utf-8")
                    ).hexdigest()
                )
                if body_hash == current_body_hash:
                    logger.info(
                        f"No content changes for {self.url}. Content up to date."
                    )
                    return CONTENT_UNCHANGED
                doc["_rev"] = current_doc["_rev"]
            elif res.status_code != 404:
                logger.error(f"Failed to read content: HTTP {res.status_code}")
                return CONTENT_FAILED

            # Update latest content
            res = requests.put(f"{self.content_url}/{feed_id}", json=doc, timeout=10)
            if res.status_code in (200, 201):
                logger.info(f"Stored latest content for {self.url}")
                return CONTENT_STORED
            logger.error(f"Failed to store content: {res.text}")
        except Exception as e:
            logger.error(f"Error updating content: {e}")
        return CONTENT_FAILED

    def record_fetch_error(
        self, error_message: str, retry_after: timedelta | None = None
    ) -> None:
        """Record a fetch error in the feed registry (conflict-safe), and
        when to try again (#415): later after each failure in a row, and no
        earlier than a 429's or 503's Retry-After."""
        if record_fetch_error(self.feed_id, error_message, retry_after=retry_after):
            logger.info(f"Recorded fetch error for {self.feed_id}: {error_message}")

    def clear_fetch_error(self) -> None:
        """Record a successful fetch: clear the error, set the times
        (conflict-safe)."""
        now = datetime.now(timezone.utc)
        if modify_registry(self.feed_id, lambda doc: apply_fetch_success(doc, now)):
            logger.info(f"Cleared fetch error for {self.feed_id}")
