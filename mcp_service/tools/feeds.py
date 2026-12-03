import hashlib
import logging
import requests
from datetime import datetime, timezone
from scripts import backfill_sections
from api.feed_urls import find_registered, resolve_feed_url
from ..core import mcp
from ..db import db_request, store_doc, get_doc, delete_doc, update_doc
from ..responses import (
    success,
    error,
    not_found_error,
    transient_error,
    internal_error,
    MCPErrorCode,
    NextAction,
)

logger = logging.getLogger(__name__)

# CouchDB's Mango query endpoint, relative to a database.
FIND_PATH = "/_find"


@mcp.tool()
def add_feed(url: str, title: str, category: str = "general") -> dict:
    """
    Register a new RSS feed.

    Args:
        url: The RSS feed URL.
        title: Human-readable title for the feed.
        category: Optional category (e.g., 'tech', 'finance').

    Returns:
        Standardized MCPResponse as dict with:
        - status: success/error
        - data: {feed_id, url, title, category} on success
        - error_code: canonical code on error
        - retryable: bool indicating if operation can be retried
        - next_action: suggested next step for agent
    """
    feed_id = hashlib.sha256(url.encode("utf-8")).hexdigest()

    feed_doc = {
        "_id": feed_id,
        "url": url,
        "original_url": url,
        "title": title,
        "category": category,
        "added_at": datetime.now(timezone.utc).isoformat(),
        "type": "feed",
    }

    try:
        # Registered before, by this tool or by the REST API (other ids), or
        # under another spelling of the address or one it redirects to (#416).
        if get_doc("feeds", feed_id) or _feeds_of(url) or _registered_elsewhere(url):
            return error(
                error_code=MCPErrorCode.DUPLICATE_RESOURCE,
                message=f"Feed '{title}' is already registered",
                retryable=False,
                next_action=NextAction.NONE,  # Not an error - feed already registered
            ).to_dict()

        doc_id = store_doc("feeds", feed_doc)
        return success(
            data={
                "feed_id": doc_id,
                "url": url,
                "title": title,
                "category": category,
            },
            message=f"Feed '{title}' added",
        ).to_dict()

    except FeedLookupFailed as e:
        return transient_error(
            message=f"Could not check whether the feed is registered: {e}",
            retry_after_ms=2000,
            max_retries=3,
        ).to_dict()

    except requests.exceptions.Timeout:
        return transient_error(
            message="Database operation timed out while adding feed",
            retry_after_ms=2000,
            max_retries=3,
        ).to_dict()

    except requests.exceptions.ConnectionError:
        return transient_error(
            message="Failed to connect to database while adding feed",
            retry_after_ms=5000,
            max_retries=3,
        ).to_dict()

    except Exception as e:
        return internal_error(
            message=f"Unexpected error adding feed: {str(e)}"
        ).to_dict()


@mcp.tool()
def list_feeds() -> dict:
    """
    List all registered RSS feeds.


    Returns:
        Standardized MCPResponse as dict with:
        - status: success/error
        - data: {feeds: [{id, title, url, category, added_at}], count: int}
        - error_code: canonical code on error
    """
    try:
        res = db_request(
            "POST",
            "feeds",
            path=FIND_PATH,
            json_data={"selector": {"_id": {"$gt": None}}, "limit": 10000},
        )

        if res.status_code == 404:
            return not_found_error("database", "feeds", None).to_dict()

        if res.status_code >= 500:
            return transient_error(
                message=f"Database error fetching feeds: HTTP {res.status_code}",
                retry_after_ms=2000,
            ).to_dict()

        if res.status_code != 200:
            return internal_error(
                message=f"Unexpected error fetching feeds: {res.text}"
            ).to_dict()

        docs = res.json().get("docs", [])
        feeds = []
        for doc in docs:
            feeds.append(
                {
                    "id": doc["_id"],
                    "title": doc.get("title", "Untitled"),
                    "url": doc.get("url", ""),
                    "category": doc.get("category", "general"),
                    "added_at": doc.get("added_at"),
                }
            )

        return success(
            data={
                "feeds": feeds,
                "count": len(feeds),
            },
            message=f"Found {len(feeds)} feed(s)",
        ).to_dict()

    except requests.exceptions.Timeout:
        return transient_error(
            message="Database operation timed out while listing feeds",
            retry_after_ms=2000,
        ).to_dict()

    except requests.exceptions.ConnectionError:
        return transient_error(
            message="Failed to connect to database while listing feeds",
            retry_after_ms=5000,
        ).to_dict()

    except Exception as e:
        return internal_error(
            message=f"Unexpected error listing feeds: {str(e)}"
        ).to_dict()


@mcp.tool()
def delete_feed(feed_id: str) -> dict:
    """
    Remove a feed.

    Args:
        feed_id: The ID of the feed to delete.

    Returns:
        Standardized MCPResponse as dict.
    """
    try:
        existing = get_doc("feeds", feed_id)
        if not existing:
            return not_found_error("feed", feed_id).to_dict()

        ok, msg = delete_doc("feeds", feed_id)
        if ok:
            return success(
                data={"feed_id": feed_id},
                message=f"Feed {feed_id} deleted",
            ).to_dict()
        else:
            return internal_error(message=f"Error deleting feed: {msg}").to_dict()

    except requests.exceptions.Timeout:
        return transient_error(
            message="Database operation timed out while deleting feed",
            retry_after_ms=2000,
        ).to_dict()

    except requests.exceptions.ConnectionError:
        return transient_error(
            message="Failed to connect to database while deleting feed",
            retry_after_ms=5000,
        ).to_dict()

    except Exception as e:
        return internal_error(
            message=f"Unexpected error deleting feed: {str(e)}"
        ).to_dict()


class FeedLookupFailed(RuntimeError):
    """The registry could not be read: not the same as no feed there."""


def _feeds_of(url: str) -> list[dict]:
    """The registered feeds whose ``url`` or ``original_url`` is ``url``.

    Raises FeedLookupFailed when CouchDB does not answer: an empty list
    would let ``add_feed`` register the address a second time.

    Feeds added through the UI or the REST API have a ``uuid4`` id, and those
    added here before #438 one made with their userspace, so the registry is
    searched by address.
    """
    res = db_request(
        "POST",
        "feeds",
        path=FIND_PATH,
        json_data={
            "selector": {"$or": [{"url": url}, {"original_url": url}]},
            "limit": 25,
        },
    )
    if res.status_code != 200:
        raise FeedLookupFailed(f"feeds{FIND_PATH} answered HTTP {res.status_code}")
    return res.json().get("docs", [])


def _registered_elsewhere(url: str) -> bool:
    """Whether the feed is registered under another spelling of ``url``, or
    under the address ``url`` redirects to.

    Raises FeedLookupFailed when the registry cannot be read.
    """
    res = db_request(
        "POST",
        "feeds",
        path=FIND_PATH,
        json_data={
            "selector": {"_id": {"$gt": None}},
            "fields": ["url", "original_url"],
            "limit": 10000,
        },
    )
    if res.status_code != 200:
        raise FeedLookupFailed(f"feeds{FIND_PATH} answered HTTP {res.status_code}")
    feeds = res.json().get("docs", [])
    if find_registered(feeds, [url]):
        return True
    return find_registered(feeds, [resolve_feed_url(url)]) is not None


def _registered_feed_category(url: str) -> str | None:
    """The ``category`` of the registered feed for ``url``, if any."""
    registered = get_doc("feeds", hashlib.sha256(url.encode("utf-8")).hexdigest())
    if registered:
        return registered.get("category")
    for doc in _feeds_of(url):
        return doc.get("category")
    return None


@mcp.tool()
def read_feed(url: str, limit: int = 20) -> dict:
    """
    Fetch and process articles from a specific RSS feed URL.
    This triggers a live fetch and returns the latest articles.

    Args:
        url: The RSS feed URL to fetch
        limit: Max number of articles to return (default: 20)

    Returns:
        Standardized MCPResponse as dict.
    """
    try:
        from tasks.article_processor import ArticleProcessor

        headers = {"User-Agent": "MoiraiBot/1.0"}
        response = requests.get(url, headers=headers, timeout=30)

        if response.status_code != 200:
            return transient_error(
                message=f"Failed to fetch feed: HTTP {response.status_code}",
                retry_after_ms=5000,
            ).to_dict()

        processor = ArticleProcessor()

        # A registered feed's category is the strongest sectioning signal
        # (#266), but only a hint: a failed lookup must not fail the read.
        try:
            feed_category = _registered_feed_category(url)
        except Exception as e:
            logger.warning(f"read_feed: feed category lookup failed for {url}: {e}")
            feed_category = None

        feed_title, articles = processor.process_feed(url, response.text, feed_category)

        # Store articles
        count = 0
        for article in articles:
            processor.store_article(article)
            count += 1

        results = articles[:limit]

        return success(
            data={
                "feed_title": feed_title,
                "articles": [
                    {
                        "title": a["title"],
                        "link": a["link"],
                        "language": a.get("language", "unknown"),
                    }
                    for a in results
                ],
                "total_processed": len(articles),
                "stored_count": count,
                "returned_count": len(results),
            },
            message=f"Processed {len(articles)} articles from '{feed_title}', stored {count}",
        ).to_dict()

    except requests.exceptions.Timeout:
        return transient_error(
            message="Feed fetch timed out",
            retry_after_ms=5000,
        ).to_dict()

    except requests.exceptions.ConnectionError:
        return transient_error(
            message=f"Failed to connect to feed URL: {url}",
            retry_after_ms=5000,
        ).to_dict()

    except Exception as e:
        return internal_error(message=f"Error reading feed: {str(e)}").to_dict()


@mcp.tool()
def update_feed_category(feed_id: str, new_category: str) -> dict:
    """
    Update the category of an existing feed.

    Args:
        feed_id: The ID of the feed to update.
        new_category: New category name.

    Returns:
        Standardized MCPResponse as dict.
    """
    try:
        existing = get_doc("feeds", feed_id)
        if not existing:
            return not_found_error("feed", feed_id).to_dict()

        ok, msg = update_doc("feeds", feed_id, {"category": new_category})
        if ok:
            # Stored articles keep their feed-decided section until re-filed
            # (#266), exactly as for a change made through the REST API.
            if new_category != existing.get("category"):
                backfill_sections.start_feed_refile(
                    [existing.get("url"), existing.get("original_url")]
                )
            return success(
                data={
                    "feed_id": feed_id,
                    "category": new_category,
                },
                message=f"Feed {feed_id} category updated to '{new_category}'",
            ).to_dict()
        else:
            return internal_error(message=f"Error updating feed: {msg}").to_dict()

    except requests.exceptions.Timeout:
        return transient_error(
            message="Database operation timed out while updating feed category",
            retry_after_ms=2000,
        ).to_dict()

    except requests.exceptions.ConnectionError:
        return transient_error(
            message="Failed to connect to database while updating feed category",
            retry_after_ms=5000,
        ).to_dict()

    except Exception as e:
        return internal_error(
            message=f"Unexpected error updating feed category: {str(e)}"
        ).to_dict()
