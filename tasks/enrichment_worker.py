import threading
import time
import requests
import logging
from typing import Optional
from api.db_config import get_couchdb_uri
from .article_processor import ArticleProcessor
from .feed_state import parse_time, record_fetch_outcome

logger = logging.getLogger(__name__)


class EnrichmentWorker(threading.Thread):
    def __init__(self):
        threading.Thread.__init__(self)
        self.daemon = True
        self.db_name = "feed_content"
        self.registry_name = "feeds"
        self.processor = ArticleProcessor()
        self.last_seq = "0"
        self.running = True

    @property
    def couchdb_url(self):
        return get_couchdb_uri()

    def run(self):
        logger.info("EnrichmentWorker started.")
        # Try to get last sequence from DB config if possible, else start from now
        self.last_seq = self.get_last_seq()

        while self.running:
            self.process_changes()

    def get_last_seq(self):
        """Get the last processed sequence from the config DB."""
        try:
            res = requests.get(
                f"{self.couchdb_url}config/enrichment_last_seq", timeout=10
            )
            if res.status_code == 200:
                return res.json().get("value", "0")
            if res.status_code != 404:
                logger.error(
                    f"EnrichmentWorker: unexpected status {res.status_code} loading last_seq"
                )
        except requests.exceptions.RequestException as e:
            logger.error(f"EnrichmentWorker: failed to load last_seq: {e}")
        except ValueError as e:
            logger.error(f"EnrichmentWorker: invalid last_seq response: {e}")
        return "now"

    def save_last_seq(self, seq):
        """Save the last processed sequence to the config DB."""
        try:
            doc = {"_id": "enrichment_last_seq", "value": seq}
            res = requests.get(
                f"{self.couchdb_url}config/enrichment_last_seq", timeout=10
            )
            if res.status_code == 200:
                doc["_rev"] = res.json()["_rev"]
            elif res.status_code != 404:
                logger.error(
                    f"EnrichmentWorker: unexpected status {res.status_code} reading last_seq"
                )
            res = requests.put(
                f"{self.couchdb_url}config/enrichment_last_seq", json=doc, timeout=10
            )
            if res.status_code not in (200, 201):
                logger.error(
                    f"EnrichmentWorker: failed to save last_seq: {res.status_code} {res.text}"
                )
        except requests.exceptions.RequestException as e:
            logger.error(f"EnrichmentWorker: failed to save last_seq: {e}")
        except ValueError as e:
            logger.error(f"EnrichmentWorker: invalid last_seq response: {e}")

    def process_changes(self):
        changes_url = f"{self.couchdb_url}{self.db_name}/_changes"
        params = {
            "feed": "longpoll",
            "since": self.last_seq,
            "include_docs": "true",
            "timeout": 30000,
        }

        try:
            response = requests.get(changes_url, params=params, timeout=35)
        except requests.exceptions.RequestException as e:
            logger.error(f"EnrichmentWorker: changes feed error: {e}")
            time.sleep(5)
            return
        if response.status_code == 200:
            try:
                data = response.json()
            except ValueError as e:
                logger.error(f"EnrichmentWorker: invalid changes response: {e}")
                time.sleep(5)
                return
            results = data.get("results", [])

            for change in results:
                doc = change.get("doc")
                if not doc or doc.get("_id", "").startswith("_design/"):
                    continue

                self.process_feed_content(doc)

            if data.get("last_seq"):
                self.last_seq = data.get("last_seq")
                self.save_last_seq(self.last_seq)
        elif response.status_code == 404:
            # DB doesn't exist yet
            time.sleep(10)
        else:
            logger.error(f"EnrichmentWorker: Unexpected status {response.status_code}")
            time.sleep(10)

    def process_feed_content(self, content_doc):
        feed_url = content_doc.get("url")
        body = content_doc.get("body")
        content_doc_id = content_doc.get("_id")

        if not feed_url or not body or not content_doc_id:
            return

        logger.info(f"Enriching articles for feed: {feed_url}")

        feed_category = self.get_feed_category(content_doc_id)
        feed_title, articles = self.processor.process_feed(
            feed_url, body, feed_category
        )

        # Store each article; count the new ones for the feed's backoff and
        # keep the newest publication time for its health (#414, #416).
        new_articles = 0
        newest_published = None
        for article in articles:
            if self.processor.store_article(article) is True:
                new_articles += 1
                published = parse_time(article.get("published"))
                if published and (
                    newest_published is None or published > newest_published
                ):
                    newest_published = published

        logger.info(
            f"Asynchronously processed {len(articles)} articles for {feed_url} "
            f"({new_articles} new)"
        )
        record_fetch_outcome(
            content_doc_id,
            new_articles,
            newest_published.isoformat() if newest_published else None,
            # A body stored by a manual fetch keeps its reset (#414).
            manual=bool(content_doc.get("manual")),
        )

        # Update feed title in registry if it was missing
        if feed_title:
            self.update_feed_title(content_doc_id, feed_title)

    def get_feed_category(self, registry_doc_id: str) -> Optional[str]:
        """The feed's ``category`` from the registry, or None when unavailable.

        A section-specific category (``sports``, ``culture``, ``business``)
        is the strongest sectioning signal, so it is read per fetch rather
        than cached; the registry document is small.
        """
        registry_url = f"{self.couchdb_url}{self.registry_name}"
        try:
            res = requests.get(f"{registry_url}/{registry_doc_id}", timeout=10)
            if res.status_code == 200:
                return res.json().get("category")
        except requests.exceptions.RequestException as e:
            logger.warning(
                f"EnrichmentWorker: Could not read feed category for {registry_doc_id}: {e}"
            )
        return None

    def update_feed_title(self, registry_doc_id, feed_title):
        """Update the feed title in the registry if it is currently 'Pending Enrichment...' or empty.

        Args:
            registry_doc_id: The document ID from the feed_content document's _id field.
                            This corresponds to the hash of the original feed URL.
            feed_title: The title to set in the registry
        """
        registry_url = f"{self.couchdb_url}{self.registry_name}"
        try:
            res = requests.get(f"{registry_url}/{registry_doc_id}", timeout=10)
            if res.status_code == 200:
                reg_doc = res.json()
                current_title = reg_doc.get("title", "")

                if (
                    not current_title
                    or current_title == "Pending Enrichment..."
                    or current_title == "Unknown Feed"
                ):
                    reg_doc["title"] = feed_title
                    update_res = requests.put(
                        f"{registry_url}/{registry_doc_id}",
                        json=reg_doc,
                        timeout=10,
                    )
                    if update_res.status_code in (200, 201):
                        logger.info(
                            f"Updated registry title for {registry_doc_id} -> {feed_title}"
                        )
                    else:
                        logger.error(
                            f"Failed to update registry title: {update_res.status_code} {update_res.text}"
                        )
            elif res.status_code != 404:
                logger.error(
                    f"EnrichmentWorker: unexpected registry status {res.status_code} for {registry_doc_id}"
                )
        except requests.exceptions.RequestException as e:
            logger.error(f"Failed to update registry title: {e}")
        except ValueError as e:
            logger.error(f"Failed to parse registry response: {e}")


# Global instance
worker = EnrichmentWorker()
