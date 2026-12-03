from datetime import datetime, timezone
import hashlib
import logging
import secrets
import threading
import time

import feedparser
import requests

from api.db_config import get_couchdb_uri
from .favicon_fetcher import fetch_favicon_url
from .feed_state import record_fetch_outcome

logger = logging.getLogger(__name__)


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
            self.clear_fetch_error()
            record_fetch_outcome(self.feed_id, 0, manual=self.manual)
            return

        if response.status_code != 200:
            error_msg = f"HTTP {response.status_code}"
            logger.error(
                f"Failed to fetch: {self.url} with status code: {response.status_code}"
            )
            self.record_fetch_error(error_msg)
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
        if not stored or self.manual:
            record_fetch_outcome(self.feed_id, 0, manual=self.manual)

    def process_articles(self, content: str) -> str:
        """Extract the feed title, and note whether the body is a feed at all."""
        try:
            feed = feedparser.parse(content)
        except Exception as e:
            logger.error(f"Error parsing feed for title: {e}")
            self.parse_problem = "unparseable"
            return ""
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
        """Update feed registry with title, resolved URL and favicon."""
        try:
            res = requests.get(f"{self.registry_url}/{feed_id}", timeout=10)
            if res.status_code == 200:
                self._update_existing_registry(
                    feed_id,
                    res.json(),
                    feed_title,
                    final_url,
                    is_redirect,
                    etag=etag,
                    last_modified=last_modified,
                )
            else:
                logger.error(
                    f"Error: Feed {feed_id} not found in registry. Cannot update."
                )
        except Exception as e:
            logger.error(f"Error checking registry for {feed_id}: {e}")

    def _update_existing_registry(
        self,
        feed_id: str,
        reg_doc: dict,
        feed_title: str,
        final_url: str,
        is_redirect: bool,
        etag: str | None = None,
        last_modified: str | None = None,
    ) -> None:
        needs_update = False
        if self.parse_problem:
            if reg_doc.get("last_fetch_problem") != self.parse_problem:
                reg_doc["last_fetch_problem"] = self.parse_problem
                needs_update = True
        elif "last_fetch_problem" in reg_doc:
            del reg_doc["last_fetch_problem"]
            needs_update = True

        if feed_title and reg_doc.get("title") != feed_title:
            reg_doc["title"] = feed_title
            needs_update = True

        if is_redirect and reg_doc.get("url") != final_url:
            reg_doc["url"] = final_url
            needs_update = True

        if etag and reg_doc.get("etag") != etag:
            reg_doc["etag"] = etag
            needs_update = True

        if last_modified and reg_doc.get("last_modified") != last_modified:
            reg_doc["last_modified"] = last_modified
            needs_update = True

        # Fetch and store favicon if not already present or if URL changed
        if not reg_doc.get("favicon_url") or (
            is_redirect and reg_doc.get("url") != final_url
        ):
            favicon_url = fetch_favicon_url(final_url)
            if favicon_url and reg_doc.get("favicon_url") != favicon_url:
                reg_doc["favicon_url"] = favicon_url
                needs_update = True

        if needs_update:
            logger.info(
                f"Updating registry for {reg_doc.get('original_url', feed_id)} "
                f"(Title: {feed_title}, URL: {final_url})"
            )
            requests.put(f"{self.registry_url}/{feed_id}", json=reg_doc, timeout=10)

    def _store_content(
        self,
        feed_id: str,
        response: requests.Response,
        final_url: str,
        is_redirect: bool,
    ) -> bool:
        """Store the latest feed content if it has changed.

        Returns whether a changed body was stored (and so will be read by the
        enrichment worker).
        """
        body_hash = hashlib.sha256(response.text.encode("utf-8")).hexdigest()
        doc = {
            "url": final_url,  # Store final resolved URL
            "feed_id": feed_id,  # Link content to stable feed_id
            "headers": dict(response.headers),
            "body": response.text,
            "body_hash": body_hash,
            "fetched_at": time.time(),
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
                    return False
                doc["_rev"] = current_doc["_rev"]

            # Update latest content
            res = requests.put(f"{self.content_url}/{feed_id}", json=doc, timeout=10)
            if res.status_code in (200, 201):
                logger.info(f"Stored latest content for {self.url}")
                return True
            logger.error(f"Failed to store content: {res.text}")
        except Exception as e:
            logger.error(f"Error updating content: {e}")
        return False

    def record_fetch_error(self, error_message: str) -> None:
        """Record a fetch error in the feed registry."""
        feed_id = self.feed_id
        try:
            res = requests.get(f"{self.registry_url}/{feed_id}", timeout=10)
            if res.status_code == 200:
                reg_doc = res.json()
                reg_doc["last_fetch_error"] = error_message
                reg_doc["last_fetch_at"] = datetime.now(timezone.utc).isoformat()
                requests.put(f"{self.registry_url}/{feed_id}", json=reg_doc, timeout=10)
                logger.info(
                    f"Recorded fetch error for "
                    f"{reg_doc.get('original_url', feed_id)}: {error_message}"
                )
        except Exception as e:
            logger.error(f"Failed to record fetch error for {feed_id}: {e}")

    def clear_fetch_error(self) -> None:
        """Clear any previous fetch error in the feed registry."""
        feed_id = self.feed_id
        try:
            res = requests.get(f"{self.registry_url}/{feed_id}", timeout=10)
            if res.status_code == 200:
                reg_doc = res.json()
                if "last_fetch_error" in reg_doc:
                    del reg_doc["last_fetch_error"]
                now = datetime.now(timezone.utc).isoformat()
                reg_doc["last_fetch_at"] = now
                reg_doc["last_success_at"] = now
                requests.put(f"{self.registry_url}/{feed_id}", json=reg_doc, timeout=10)
                logger.info(
                    f"Cleared fetch error for {reg_doc.get('original_url', feed_id)}"
                )
        except Exception as e:
            logger.error(f"Failed to clear fetch error for {feed_id}: {e}")
