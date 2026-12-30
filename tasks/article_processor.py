import feedparser
import hashlib
import json
import requests
import logging
from typing import Any, Optional
from urllib.parse import urlsplit
from datetime import datetime, timedelta, timezone
from langdetect import detect, DetectorFactory
from langdetect.lang_detect_exception import LangDetectException
from api.db_config import get_article_expiration_days, get_couchdb_uri
from api.db_constants import ARTICLE_SEARCH_BACKFILL_FIELDS
from api.extensions import get_redis_client
from tasks.sections import STREAM_CACHE_KEYS, resolve_section

# Ensure consistent results for language detection
DetectorFactory.seed = 0

logger = logging.getLogger(__name__)


def _ensure_text_fields(article: dict) -> None:
    """Write an empty string for a text field that is absent or not a string.

    The search index holds only articles that have every text field (#387):
    an absent or null one would hide the article from search altogether.
    """
    for field in ARTICLE_SEARCH_BACKFILL_FIELDS:
        if not isinstance(article.get(field), str):
            article[field] = ""


def entry_guid(entry: Any) -> str:
    """The id the feed gives the entry (RSS ``<guid>``, Atom ``<id>``), or ""."""
    guid = entry.get("id", "")
    return guid.strip() if isinstance(guid, str) else ""


def _sha256(payload: dict) -> str:
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True).encode("utf-8")
    ).hexdigest()


def legacy_article_id(article: dict) -> str:
    """The id an article had before feeds' own ids were used: title, link and feed.

    Still the id of an entry whose feed gives it none, and the id under which
    articles stored by earlier releases are found.
    """
    return _sha256(
        {
            "title": article["title"],
            "link": article["link"],
            "feed_url": article["feed_url"],
        }
    )


def _site(article: dict) -> str:
    """The host an article is on, without ``www.``; its feed's when it has no link.

    The whole host, not the registrable domain: telling that apart needs the
    Public Suffix List, and a wrong guess would give two sites one name. Too
    narrow a name only stores an article twice; too wide a one loses one.
    """
    for url in (article.get("link"), article.get("feed_url")):
        try:
            host = (urlsplit(url or "").hostname or "").lower().rstrip(".")
        except ValueError:  # a malformed address, such as "https://[bad"
            continue
        if host:
            return host[4:] if host.startswith("www.") else host
    return ""


def article_id(article: dict) -> str:
    """The id of an article's document: what makes two feed entries one article.

    The feed's own id for the entry, within its site. A publisher keeps the
    id when it edits the headline and gives it in each of its feeds that
    carry the article, so neither makes a second article; entries that share
    a link but are separate (a live report's updates, releases that all link
    to a front page) have ids of their own and stay apart. The site is part
    of it because an id need only be unique within one site. An entry
    without an id is told apart as before (``legacy_article_id``).
    """
    guid = article.get("guid")
    if isinstance(guid, str) and guid:
        return _sha256({"guid": guid, "site": _site(article)})
    return legacy_article_id(article)


class ArticleProcessor:
    def __init__(self):
        self.couchdb_url = get_couchdb_uri() + "articles"
        self.expiration_days = get_article_expiration_days()

    def detect_language(self, text):
        """Detect language of a given text."""
        if not text or len(text.strip()) < 10:
            return None
        try:
            return detect(text)
        except LangDetectException:
            return None

    def _extract_entry_data(
        self,
        entry: Any,
        feed_url: str,
        feed_title: str,
        feed_lang: Optional[str],
        feed_category: Optional[str] = None,
    ) -> Optional[dict]:
        """Helper to extract data from a single feed entry."""
        published_date = None
        if hasattr(entry, "published_parsed") and entry.published_parsed:
            try:
                # feedparser gives the date as a UTC struct_time.
                published_date = datetime(
                    *entry.published_parsed[:6], tzinfo=timezone.utc
                )
            except (ValueError, TypeError) as err:
                logger.warning(
                    f"Could not parse date for article '{entry.get('title', 'No Title')}': {err}"
                )

        if published_date and (datetime.now(timezone.utc) - published_date) > timedelta(
            days=self.expiration_days
        ):
            return None

        content_value = (
            entry.content[0].value if "content" in entry else entry.get("summary", "")
        )
        text_to_detect = entry.get("title", "") + " " + entry.get("summary", "")
        detected_lang = self.detect_language(text_to_detect)
        article_lang = detected_lang or feed_lang or "xx"

        link = entry.get("link", "")
        section, section_source = resolve_section(feed_category, link)

        return {
            "feed_url": feed_url,
            "feed_title": feed_title,
            "title": entry.get("title", "No Title"),
            "link": link,
            # The feed's own name for the entry (RSS <guid>, Atom <id>).
            "guid": entry_guid(entry),
            "section": section,
            "section_source": section_source,
            "published": (
                published_date.isoformat()
                if published_date
                else datetime.now(timezone.utc).isoformat()
            ),
            "summary": entry.get("summary", ""),
            "content": content_value,
            "language": article_lang,
        }

    def process_feed(
        self, feed_url: str, feed_content: str, feed_category: Optional[str] = None
    ) -> tuple[str, list[dict]]:
        """Parses the feed content and extracts articles.

        ``feed_category`` is the registry's ``category`` for this feed; a
        section-specific value (``sports``, ``culture``, ``business``) files
        every article of the feed under that section.
        """
        articles = []
        try:
            parsed_feed = feedparser.parse(feed_content)
            feed_title = parsed_feed.feed.get("title", "Unknown Feed")
            feed_lang = (
                parsed_feed.feed.get("language", "").split("-")[0].lower()
                if parsed_feed.feed.get("language")
                else None
            )

            for entry in parsed_feed.entries:
                article = self._extract_entry_data(
                    entry, feed_url, feed_title, feed_lang, feed_category
                )
                if article:
                    articles.append(article)

            return feed_title, articles
        except Exception as err:
            logger.error(f"Error parsing feed {feed_url}: {err}")
            return "Unknown Feed", []

    def _is_stored(self, doc_id: str) -> Optional[bool]:
        """Whether the document exists; None when CouchDB did not say.

        Only 404 means it does not: after another answer a write could
        store an article that is there already.
        """
        response = requests.head(f"{self.couchdb_url}/{doc_id}", timeout=10)
        if response.status_code == 200:
            return True
        if response.status_code == 404:
            return False
        logger.error(
            f"Could not tell whether article {doc_id} is stored: "
            f"HTTP {response.status_code}"
        )
        return None

    def store_article(self, article: dict) -> bool:
        """Stores the article in CouchDB if it doesn't already exist.

        Returns whether the article was new and was stored.
        """
        article_hash = article_id(article)
        article["_id"] = article_hash

        _ensure_text_fields(article)

        if "section" not in article:
            article["section"], article["section_source"] = resolve_section(
                link=article.get("link")
            )

        try:
            # Stored unless CouchDB says it is not: an answer that does not
            # tell leaves the article for the next fetch.
            if self._is_stored(article_hash) is not False:
                return False
            # An article stored by an earlier release is under its old id.
            legacy = legacy_article_id(article)
            if legacy != article_hash and self._is_stored(legacy) is not False:
                return False

            response = requests.post(self.couchdb_url, json=article, timeout=10)
            if response.status_code == 409:
                return False  # stored meanwhile: not new
            if response.status_code not in (200, 201):
                logger.error(
                    f"Failed to store article {article_hash}: {response.status_code} {response.text}"
                )
                return False
            else:
                # Invalidate cache on new article
                try:
                    redis_client = get_redis_client()
                    if redis_client:
                        redis_client.delete(*STREAM_CACHE_KEYS)
                except Exception as e:
                    logger.error(f"Redis invalidation error: {e}")
                return True
        except requests.exceptions.RequestException as err:
            logger.error(f"Error storing article {article_hash}: {err}")
        except Exception as err:
            logger.error(f"Unexpected error storing article {article_hash}: {err}")
        return False
