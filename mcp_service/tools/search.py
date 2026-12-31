import logging
import re

import requests
from datetime import datetime, timedelta, timezone
from typing import Any, Optional
from ..core import mcp
from ..db import db_request
from api.db import query_couchdb
from api.db_constants import (
    ARTICLE_SEARCH_INDEX,
    ARTICLE_SEARCH_TEXT_FIELDS,
    MONGO_GT,
    MONGO_OR,
    MONGO_REGEX,
    without_automatic_events,
)
from api.issue_fields import (
    KIND,
    MEMBERS,
    TITLE,
)
from ..responses import (
    success,
    validation_error,
    transient_error,
    internal_error,
)

logger = logging.getLogger(__name__)

# An article search reads the whole search index (#387). One attempt with
# room to finish: the default of 10 seconds and three attempts ran a search
# that needed 11 to 14 seconds three times and answered none of them.
ARTICLE_SEARCH_TIMEOUT_SECONDS = 30

# Database names
ISSUES_DB = "issues"
ARTICLES_DB = "articles"
COUCHDB_FIND_ENDPOINT = "/_find"

# ===== INTERNAL LOGIC =====


def _process_article_docs(docs):
    """Common logic to format article documents for tool output."""
    results = []
    for doc in docs:
        description = doc.get("description") or doc.get("summary", "")
        results.append(
            {
                "_id": doc.get("_id"),
                "title": doc.get("title", "Untitled"),
                "link": doc.get("link", ""),
                "published": doc.get("published", ""),
                "feed_title": doc.get("feed_title", "Unknown"),
                "description": description[:200],
                "language": doc.get("language", ""),
            }
        )
    return results


# What `_process_article_docs` reads of an article.
ARTICLE_OUTPUT_FIELDS = [
    "_id",
    "title",
    "link",
    "published",
    "feed_title",
    "description",
    "summary",
    "language",
]


def _articles_for_output(ids: list[str]) -> list[dict]:
    """These articles in the order of the ids, without their `content`.

    The answer shows a title and the start of a summary, so the bodies of up
    to 200 articles are not sent from the database. A failed request raises.
    """
    if not ids:
        return []
    docs = query_couchdb(
        ARTICLES_DB,
        selector={"_id": {"$in": ids}},
        limit=len(ids),
        fields=ARTICLE_OUTPUT_FIELDS,
        raise_on_error=True,
    )
    by_id = {doc["_id"]: doc for doc in docs}
    return [by_id[doc_id] for doc_id in ids if doc_id in by_id]


def _build_date_filter(date_from, date_to):
    """Build date range filter for Mango selector."""
    date_filter = {}
    if date_from:
        from_dt = datetime.fromisoformat(date_from)
        if from_dt.tzinfo is None:
            from_dt = from_dt.replace(tzinfo=timezone.utc)
        date_filter["published"] = {"$gte": from_dt.isoformat()}

    if date_to:
        to_dt = datetime.fromisoformat(date_to)
        if to_dt.tzinfo is None:
            to_dt = to_dt.replace(tzinfo=timezone.utc)
        if "published" in date_filter:
            date_filter["published"]["$lte"] = to_dt.isoformat()
        else:
            date_filter["published"] = {"$lte": to_dt.isoformat()}

    return date_filter


def _search_issues_internal(
    query: str,
    kind: Optional[str] = None,
    limit: int = 50,
    include_automatic: bool = False,
) -> dict:
    """Internal implementation of issue search."""
    if not query.strip():
        return validation_error("Query cannot be empty").to_dict()

    limit = min(limit, 100)
    safe_query = re.escape(query)

    # Mango selector
    text_selector: dict[str, Any] = {
        MONGO_OR: [
            {TITLE: {MONGO_REGEX: f"(?i){safe_query}"}},
            {"description": {MONGO_REGEX: f"(?i){safe_query}"}},
        ],
    }

    if kind:
        text_selector[KIND] = kind

    selector = text_selector
    if not include_automatic:
        selector = without_automatic_events(selector)

    try:
        query_payload = {
            "selector": selector,
            "limit": limit,
            "fields": [
                "_id",
                TITLE,
                "description",
                MEMBERS,
                KIND,
                "status",
            ],
        }

        resp = db_request(
            "POST", ISSUES_DB, COUCHDB_FIND_ENDPOINT, json_data=query_payload
        )

        if resp.status_code >= 500:
            return transient_error(
                message=f"Database error searching issues: HTTP {resp.status_code}",
                retry_after_ms=2000,
            ).to_dict()

        if resp.status_code != 200:
            return internal_error(message=f"Search failed: {resp.text}").to_dict()

        docs = resp.json().get("docs", [])

        results = []
        for doc in docs:
            results.append(
                {
                    "_id": doc.get("_id"),
                    TITLE: doc.get(TITLE, "Untitled"),
                    "description": doc.get("description", ""),
                    KIND: doc.get(KIND),
                    "status": doc.get("status"),
                    "members_count": len(doc.get(MEMBERS) or []),
                }
            )

        return success(
            data={"results": results, "count": len(results), "query": query},
            message=f"Found {len(results)} issue(s) matching '{query}'",
        ).to_dict()

    except Exception as e:
        return internal_error(message=f"Search execution error: {str(e)}").to_dict()


# ===== SEARCH TOOLS =====


@mcp.tool()
def search_articles(
    query: str,
    date_from: str = "",
    date_to: str = "",
    limit: int = 50,
) -> dict:
    """
    Search articles by keyword across the shared global article corpus.

    Searches title, summary, and content fields, newest first. Multi-word queries
    match documents containing ALL terms (in any field, in any order).

    Args:
        query: Search keywords (space-separated for AND logic)
        date_from: Optional ISO 8601 date to filter from
        date_to: Optional ISO 8601 date to filter to
        limit: Max results to return (capped at 200)

    Returns:
        Standardized MCPResponse as dict with:
        - status: success/error
        - data: {articles: [{id, title, link, published, feed_title, description}], count: int, query: str}
        - error_code: canonical code on error
    """
    if not query.strip():
        return validation_error("Query cannot be empty").to_dict()

    # At least one: a limit of 0 is left out of the query, which then answers
    # CouchDB's default page.
    limit = min(max(limit, 1), 200)

    # Split multi-word queries into individual terms so that e.g. "TPS ice hockey"
    # matches documents containing all three words (in any field, in any order),
    # rather than requiring the exact phrase "TPS ice hockey" to appear verbatim.
    term_selectors = [
        {
            MONGO_OR: [
                {field: {MONGO_REGEX: f"(?i){re.escape(term)}"}}
                for field in ARTICLE_SEARCH_TEXT_FIELDS
            ]
        }
        for term in query.strip().split()
    ]

    try:
        date_filter = _build_date_filter(date_from, date_to)
    except ValueError:
        return validation_error(
            "Invalid date format - use ISO 8601 (YYYY-MM-DD)"
        ).to_dict()

    # The selector reads only fields of the search index and names them all,
    # so CouchDB answers from the index and loads no document (#387), as
    # `GET /api/articles/search` does. `published` is always part of it, so
    # the newest come first.
    selector: dict[str, Any] = {
        "published": date_filter.get("published", {MONGO_GT: None}),
        "$and": term_selectors,
    }
    for field in ARTICLE_SEARCH_TEXT_FIELDS:
        selector[field] = {MONGO_GT: None}

    # Two steps: the ids of the matches from the index, then those documents.
    try:
        hits = query_couchdb(
            ARTICLES_DB,
            selector=selector,
            limit=limit,
            sort=[{"published": "desc"}],
            fields=["_id", "published"],
            use_index=ARTICLE_SEARCH_INDEX,
            timeout=ARTICLE_SEARCH_TIMEOUT_SECONDS,
            retry=False,
            raise_on_error=True,
        )
        docs = _articles_for_output([hit["_id"] for hit in hits])
    except requests.exceptions.ReadTimeout:
        logger.warning(
            "search_articles: no answer from the database in %s s",
            ARTICLE_SEARCH_TIMEOUT_SECONDS,
        )
        # Not a transient error: asking again only runs the same scan again.
        return internal_error(
            message=(
                "The article search took too long and was stopped. "
                "This does not mean that nothing matches."
            )
        ).to_dict()
    except requests.exceptions.RequestException as e:
        logger.warning("search_articles: the database request failed: %s", e)
        return transient_error(
            message="Database error searching articles",
            retry_after_ms=2000,
        ).to_dict()
    except Exception as e:
        logger.exception("search_articles failed")
        return internal_error(message=f"Search execution error: {str(e)}").to_dict()

    results = _process_article_docs(docs)

    return success(
        data={
            "articles": results,
            "count": len(results),
            "query": query,
            "date_from": date_from if date_from else None,
            "date_to": date_to if date_to else None,
        },
        message=f"Found {len(results)} article(s) matching '{query}'",
    ).to_dict()


@mcp.tool()
def get_recent_articles(hours: int = 24, limit: int = 50) -> dict:
    """
    Get most recent articles from the shared global article corpus.

    Returns:
        Standardized MCPResponse as dict.
    """
    hours = min(hours, 168)
    limit = min(limit, 200)

    cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)

    selector = {"published": {"$gte": cutoff.isoformat()}}

    try:
        query_payload = {
            "selector": selector,
            "limit": limit,
            "sort": [{"published": "desc"}],
            "fields": [
                "_id",
                "title",
                "link",
                "published",
                "feed_title",
                "description",
                "summary",
                "language",
            ],
        }

        resp = db_request(
            "POST", ARTICLES_DB, COUCHDB_FIND_ENDPOINT, json_data=query_payload
        )

        if resp.status_code >= 500:
            return transient_error(
                message=f"Database error fetching recent articles: HTTP {resp.status_code}",
                retry_after_ms=2000,
            ).to_dict()

        if resp.status_code != 200:
            return internal_error(message=f"Fetch failed: {resp.text}").to_dict()

        results = _process_article_docs(resp.json().get("docs", []))

        return success(
            data={
                "articles": results,
                "count": len(results),
                "hours": hours,
            },
            message=f"Found {len(results)} article(s) from the last {hours} hours",
        ).to_dict()

    except Exception as e:
        return internal_error(message=f"Fetch execution error: {str(e)}").to_dict()


@mcp.tool()
def search_issues(
    query: str,
    kind: Optional[str] = None,
    limit: int = 50,
    include_automatic: bool = False,
) -> dict:
    """
    Search Issues by keyword in their title and description.

    kind narrows the search to "event", "trend", or "epic". The Events that
    the event grouping made, and the Trends that link them, are left out
    unless include_automatic is true.

    Returns:
        Standardized MCPResponse as dict.
    """
    return _search_issues_internal(query, kind, limit, include_automatic)
