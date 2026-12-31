from flask import Blueprint, jsonify, abort, request, Response, g
import os
import re
import json
import version
import requests
import logging
from typing import Any
from datetime import datetime, timezone
from xml.sax.saxutils import escape as xml_escape, quoteattr as xml_quoteattr
from api.extensions import limiter, get_redis_client
from tasks.feed_state import clear_backoff
from api.feed_urls import find_registered, resolve_feed_url
from tasks.fetch_feed_task import FetchFeedTask
from tasks.favicon_fetcher import fetch_favicon_url
from tasks.scheduler_log import get_scheduler_logs
from api.db_config import get_couchdb_uri
from .db import (
    fetch_from_couchdb,
    delete_from_couchdb,
    update_couchdb_doc,
    update_couchdb_doc_safe,
    query_couchdb,
    fetch_docs_by_ids,
    store_to_couchdb,
    count_docs,
)
from .bluesky_ops import (
    bluesky_credentials,
    bluesky_uri_to_url,
    SHARE_CLAIM_FAILED_MESSAGE,
    SHARE_CLAIMED,
    SHARE_IN_PROGRESS,
    SHARE_IN_PROGRESS_MESSAGE,
    SHARE_MISSING,
    SHARE_NOT_SHARED,
    SHARE_NOT_SHARED_MESSAGE,
    SHARE_SHARED,
    SHARE_UNFINISHED,
    SHARE_UNFINISHED_MESSAGE,
    SHARE_UNFINISHED_WARNING,
    ShareClaim,
    claim_issue_share,
    existing_bluesky_post,
    issue_share_state,
    post_was_refused,
    record_issue_share,
    release_issue_share,
    renew_issue_share,
    fit_post_text,
    post_to_bluesky,
    propose_article_post_text,
    propose_issue_post_text,
    BLUESKY_MAX_CHARS,
)
from .llm.catalog import resolve_llm_config
from .llm.aisa import aisa_status
from .llm import catalog as llm_catalog
from .llm.catalog import PURPOSE_SOCIAL_EXPORT
from .auth import jwt_required, admin_required, verify_jwt_in_request
from pydantic import ValidationError
from .validation import (
    FeedCreateRequest,
    FeedUpdateRequest,
    ConfigUpdateRequest,
    IssueCreateRequest,
    request_json_object,
    ShareArticlePreviewRequest,
    ShareArticleRequest,
    ShareIssuePreviewRequest,
    ShareIssueRequest,
)
from .validation import LlmCatalogUpdateRequest
from .auth import get_auth_config

import uuid  # Import uuid

from api.enrichment import (
    enrich_articles_with_issues,
    invalidate_feed_mappings_cache,
    issues_holding,
    language_count,
    source_count,
)
from api.feed_ops import process_bulk_import_url
from api.rss_ops import MOIRAI_RSS_NS, generate_rss_item_xml
from tasks.sections import (
    SECTIONS,
    STREAM_CACHE_KEYS,
    parse_sections,
    sections_label,
    stream_cache_key,
)
from scripts import backfill_sections
from api.article_ops import (
    articles_of_issue,
    build_article_selector,
    paginate_results,
)
from api import history
from api.issue_fields import (
    ARTICLE,
    CREATED_AT,
    ISSUE,
    KIND,
    KIND_EVENT,
    MEMBERS,
    STATUS_ACTIVE,
    TITLE,
    article_member,
    new_issue,
    recorded_change,
)
from api.db_constants import (
    ARTICLE_SEARCH_INDEX,
    EVENT_GROUP_ORIGIN,
    ARTICLE_SEARCH_TEXT_FIELDS,
    MONGO_REGEX,
    MONGO_OR,
    MONGO_GT,
    MONGO_GTE,
    MONGO_IN,
    MONGO_LTE,
    without_automatic_events,
)

api_blueprint = Blueprint("api", __name__)

# Configure logger
logger = logging.getLogger(__name__)

# Basic Auth Removed
# ADMIN_USERNAME / ADMIN_PASSWORD removed
ALLOW_PUBLIC_READ_ENV = os.environ.get("ALLOW_PUBLIC_READ", "false").lower() == "true"
ITERATION_INTERVAL_ENV = int(os.environ.get("ITERATION_INTERVAL", 600))

# Constants for error messages
ERROR_FEED_NOT_FOUND = "Feed not found"
ERROR_ISSUE_NOT_FOUND = "Issue not found"
ERROR_LIMIT_INTEGER = "limit must be an integer"
ERROR_QUERY_REQUIRED = "Query parameter 'q' is required"
# Upper bound on the public issues the Mythology page lists in one response.
MYTHOLOGY_PUBLIC_ISSUES_LIMIT = 1000
ISSUE_LIST_PAGE = 1000

# Mongo Constants are now imported from api.db_constants


def parse_datetime_safe(date_str):
    """Parse datetime and ensure it's timezone-aware for comparison."""
    try:
        dt = datetime.fromisoformat(date_str.replace("Z", "+00:00"))
        # If naive (no timezone), assume UTC
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except (ValueError, AttributeError):
        # Return a very old date for invalid dates so they sort last
        return datetime.min.replace(tzinfo=timezone.utc)


# Auth helpers
def check_public_read_access():
    if get_public_read_setting():
        return True

    success, _ = verify_jwt_in_request()
    return success


def get_config_doc():
    """Helper to get the main config doc. Returns None if config doesn't exist or DB is unavailable."""
    return fetch_from_couchdb("config", "main")


def _fetch_json(url: str) -> dict[str, Any] | None:
    """Fetch JSON from a URL.

    Args:
        url: URL to fetch JSON from.

    Returns:
        Parsed JSON dict or None when unavailable.
    """
    try:
        response = requests.get(url, timeout=2)
        if response.ok:
            return response.json()
    except (requests.RequestException, ValueError) as exc:
        logger.warning("Version lookup failed for %s: %s", url, exc)
    return None


def _derive_mcp_health_url(mcp_server_url: str) -> str:
    """Derive MCP health URL from the MCP server URL.

    Args:
        mcp_server_url: MCP server URL (typically the SSE endpoint).

    Returns:
        MCP health URL.
    """
    normalized = mcp_server_url.rstrip("/")
    if normalized.endswith("/health"):
        return normalized
    if normalized.endswith("/sse"):
        return f"{normalized.rsplit('/', 1)[0]}/health"
    return f"{normalized}/health"


def get_component_versions() -> dict[str, str]:
    """Collect versions for core components.

    Returns:
        Dictionary of component version strings.
    """
    versions: dict[str, str] = {
        "api": version.get_version_string(),
    }

    mcp_server_url = os.environ.get("MCP_SERVER_URL", "").strip()
    if mcp_server_url:
        health_url = _derive_mcp_health_url(mcp_server_url)
        payload = _fetch_json(health_url)
        if payload and isinstance(payload.get("version"), str):
            versions["mcp"] = payload["version"]
        else:
            versions["mcp"] = "unknown"

    couchdb_url = get_couchdb_uri()
    if couchdb_url:
        payload = _fetch_json(couchdb_url)
        if payload and isinstance(payload.get("version"), str):
            versions["couchdb"] = payload["version"]
        else:
            versions["couchdb"] = "unknown"

    try:
        redis_client = get_redis_client()
        if redis_client:
            info = redis_client.info("server")
            versions["redis"] = info.get("redis_version", "unknown")
    except Exception:
        versions["redis"] = "unknown"

    return versions


def get_public_read_setting():
    """Checks DB for config, falls back to env var."""
    config = get_config_doc()
    if config and "allow_public_read" in config:
        return config["allow_public_read"]
    return ALLOW_PUBLIC_READ_ENV


def get_iteration_interval_setting():
    """Checks DB for config, falls back to env var."""
    config = get_config_doc()
    if config and "iteration_interval" in config:
        try:
            return int(config["iteration_interval"])
        except (ValueError, TypeError):
            pass
    return ITERATION_INTERVAL_ENV


def get_chat_export_verbose_setting() -> bool:
    """Checks DB for chat export verbosity setting, defaults to False."""
    config = get_config_doc()
    if config and "chat_export_verbose" in config:
        return bool(config["chat_export_verbose"])
    return False


@api_blueprint.after_request
def add_security_headers(response):
    """Add security headers to all responses."""
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["X-XSS-Protection"] = "1; mode=block"
    response.headers["Strict-Transport-Security"] = (
        "max-age=31536000; includeSubDomains"
    )
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; script-src 'self'; style-src 'self' https://fonts.googleapis.com; font-src 'self' https://fonts.gstatic.com; img-src 'self' data: *; connect-src 'self';"
    )
    return response


@api_blueprint.route("/health", methods=["GET"])
@limiter.exempt
def health_check():
    return jsonify({"status": "healthy"})


# --- Feeds ---
@api_blueprint.route("/feeds", methods=["POST"])
@admin_required
def create_feed():
    payload = request.json or {}
    raw_url = payload.get("url")
    if not raw_url or not str(raw_url).startswith(("http://", "https://")):
        abort(400, description="Only HTTP/HTTPS URLs are allowed")
    try:
        validated = FeedCreateRequest(**payload)
    except ValidationError as e:
        abort(400, description=str(e))

    feed_url = str(validated.url)

    # The same feed under another spelling of its address, or an address that
    # redirects to a registered one, is refused like the same address (#416).
    feeds = fetch_from_couchdb("feeds")
    if feeds is None:
        abort(503, description="Could not check whether the feed is registered.")
    registered = find_registered(feeds, [feed_url]) or find_registered(
        feeds, [resolve_feed_url(feed_url)]
    )
    if registered:
        abort(
            409,
            description=(
                "Feed with this URL already exists: "
                f"{registered.get('title') or registered.get('url')}."
            ),
        )

    # Generate a GUID for the feed_id
    feed_id = str(uuid.uuid4())

    # Fetch favicon for the feed
    favicon_url = fetch_favicon_url(feed_url)

    feed_doc = {
        "_id": feed_id,
        "url": feed_url,  # Current URL, can change due to redirects
        "original_url": feed_url,  # Original URL, for uniqueness check and reference
        "title": validated.title,
        "category": validated.category or "general",
        "added_at": datetime.now(timezone.utc).isoformat(),
        "favicon_url": favicon_url,
    }

    if update_couchdb_doc("feeds", feed_id, feed_doc):
        # Invalidate feed mappings cache
        try:
            invalidate_feed_mappings_cache()
        except Exception as e:
            logger.error(f"Failed to invalidate feed mappings cache: {e}")
        return jsonify(feed_doc), 201
    else:
        abort(500, description="Failed to create feed")


@api_blueprint.route("/feeds", methods=["GET"])
@limiter.limit("10 per minute")
def list_feeds():
    if not check_public_read_access():
        response = jsonify({"message": "Unauthorized"})
        response.status_code = 401
        return response
    feeds = fetch_from_couchdb("feeds")
    if feeds is None:
        abort(503, description="Could not read the feeds.")
    return jsonify(feeds)


@api_blueprint.route("/feeds/<feed_id>", methods=["DELETE"])
@admin_required
def delete_feed(feed_id):
    feed = fetch_from_couchdb("feeds", feed_id)
    if not feed:
        abort(404, description=ERROR_FEED_NOT_FOUND)

    if delete_from_couchdb("feeds", feed_id, feed["_rev"]):
        invalidate_feed_mappings_cache()
        return jsonify({"status": "deleted"})
    else:
        abort(500, description="Failed to delete feed")


@api_blueprint.route("/feeds/<feed_id>", methods=["PUT"])
@admin_required
def update_feed(feed_id):
    feed = fetch_from_couchdb("feeds", feed_id)
    if not feed:
        abort(404, description=ERROR_FEED_NOT_FOUND)

    # Validate input
    try:
        validated = FeedUpdateRequest(**request_json_object())
    except ValidationError as e:
        abort(400, description=str(e))

    # The fetch task and the enrichment worker write the same document (#414,
    # #416): a write that loses to one of them is redone on a fresh read.
    for _ in range(FEED_EDIT_ATTEMPTS):
        previous_url, category_changed = _apply_feed_edit(feed, validated)
        if update_couchdb_doc("feeds", feed_id, feed):
            break
        feed = fetch_from_couchdb("feeds", feed_id)
        if not feed:
            abort(404, description=ERROR_FEED_NOT_FOUND)
    else:
        abort(500, description="Failed to update feed")

    invalidate_feed_mappings_cache()
    if category_changed:
        # Stored articles carry the URL they were fetched from, so a URL
        # replaced in this same request is re-filed too.
        backfill_sections.start_feed_refile(
            list(
                dict.fromkeys([feed.get("url"), previous_url, feed.get("original_url")])
            )
        )
    return jsonify(feed)


FEED_EDIT_ATTEMPTS = 3


def _apply_feed_edit(
    feed: dict, validated: FeedUpdateRequest
) -> tuple[str | None, bool]:
    """Apply an edit to a feed document; the URL it had and whether its
    section changed."""
    if validated.title is not None:
        feed["title"] = validated.title

    # If a new URL is provided (e.g., from a redirect), update it
    previous_url = feed.get("url")
    if validated.new_url:
        feed["url"] = str(validated.new_url)

    # Section/category change (#266). New articles pick it up at ingestion;
    # existing ones are re-filed in the background, since the worker's
    # startup backfill never moves feed-decided articles.
    category_changed = False
    if validated.category is not None:
        new_category = validated.category or "general"
        category_changed = new_category != feed.get("category")
        feed["category"] = new_category

    # An edit of the feed puts it back in the normal cycle (#414).
    clear_backoff(feed)
    return previous_url, category_changed


@api_blueprint.route("/feeds/refresh", methods=["POST"])
@admin_required
def refresh_feeds():
    """Triggers a background refresh of all registered feeds."""
    feeds = fetch_from_couchdb("feeds")
    if not feeds:
        return jsonify({"status": "no feeds found", "count": 0})

    count = 0
    for feed in feeds:
        feed_id = feed.get("_id")
        url = feed.get("url")
        original_url = feed.get("original_url")
        if feed_id and url and original_url:
            # Run in background thread (FetchFeedTask inherits from threading.Thread)
            task = FetchFeedTask(feed_id, url, original_url, manual=True)
            task.start()
            count += 1

    return jsonify({"status": "started", "count": count})


@api_blueprint.route("/feeds/refresh/<path:feed_url>", methods=["POST"])
@admin_required
@limiter.limit("10 per minute")
def refresh_single_feed(feed_url):
    """Triggers a background refresh of a single feed by URL."""
    # Validate the feed exists efficiently
    selector = {"url": feed_url}
    existing_feeds = query_couchdb("feeds", selector=selector, limit=1)

    if not existing_feeds:
        # Also check original_url if not found by current url
        selector = {"original_url": feed_url}
        existing_feeds = query_couchdb("feeds", selector=selector, limit=1)
        if not existing_feeds:
            abort(404, description=ERROR_FEED_NOT_FOUND)

    feed = existing_feeds[0]
    feed_id = feed.get("_id")
    current_url = feed.get("url")
    original_url = feed.get("original_url")

    # Run in background thread
    task = FetchFeedTask(feed_id, current_url, original_url, manual=True)
    task.start()

    return jsonify({"status": "started", "url": feed_url})


@api_blueprint.route("/feeds/bulk", methods=["POST"])
@admin_required
@limiter.limit("5 per minute")  # Strict rate limit for bulk operations
def bulk_import_feeds():
    """Import multiple feeds from a list of URLs. Limited to 50 URLs per request."""
    # Validate request body
    if not request.json:
        abort(400, description="Request body must be JSON")

    data = request.json
    urls = data.get("urls", [])

    if not urls or not isinstance(urls, list):
        abort(400, description="Expected 'urls' as an array")

    # Security: Limit bulk import size to prevent DoS
    MAX_BULK_IMPORT_SIZE = 50
    if len(urls) > MAX_BULK_IMPORT_SIZE:
        abort(
            400,
            description=f"Too many URLs. Maximum {MAX_BULK_IMPORT_SIZE} URLs per request.",
        )

    results = {
        "total": len(urls),
        "success": 0,
        "failed": 0,
        "skipped": 0,
        "errors": [],
    }

    for url_str in urls:
        result = process_bulk_import_url(url_str)
        if result["status"] == "success":
            results["success"] += 1
        elif result["status"] == "skipped":
            results["skipped"] += 1
        elif result["status"] == "failed":
            results["failed"] += 1
            results["errors"].append({"url": url_str, "error": result["error"]})

    return jsonify(results), 200


def _get_cached_articles_view(is_default_view):
    """Try to get default articles view from Redis."""
    if not is_default_view:
        return None
    try:
        redis_client = get_redis_client()
        if redis_client:
            cached_resp = redis_client.get("articles_default_json")
            if cached_resp:
                return Response(cached_resp, mimetype="application/json")
    except Exception as e:
        logger.error(f"Redis error in list_articles: {e}")
    return None


# --- Articles ---
@api_blueprint.route("/articles", methods=["GET"])
def list_articles():
    if not check_public_read_access():
        return jsonify({"message": "Unauthorized"}), 401

    # Pagination parameters
    try:
        limit = int(request.args.get("limit", 50))
        skip = int(request.args.get("skip", 0))
    except ValueError:
        abort(400, description="limit and skip must be integers")

    since = request.args.get("since")
    feed_id = request.args.get("feed_id")
    issue_id = request.args.get("issue_id")

    # Validate pagination params
    limit = min(max(limit, 1), 200)
    skip = max(skip, 0)

    # Caching
    is_default_view = (
        limit == 50 and skip == 0 and not since and not feed_id and not issue_id
    )
    cached = _get_cached_articles_view(is_default_view)
    if cached:
        return cached

    selector = build_article_selector(since, feed_id, issue_id)

    # If selector indicates no match (e.g., non-existent event/trend), return empty
    if selector.get("_id", {}).get("$eq") == "no_match":
        return jsonify(
            {
                "articles": [],
                "total_count": 0,
                "has_more": False,
                "limit": limit,
                "skip": skip,
            }
        )

    # Query CouchDB
    articles = query_couchdb(
        "articles",
        selector=selector,
        limit=limit + 1,
        skip=skip,
        sort=[{"published": "desc"}],
    )

    paginated_articles, has_more, total_count = paginate_results(articles, limit, skip)
    enrich_articles_with_issues(paginated_articles)

    response_data = {
        "articles": paginated_articles,
        "total_count": total_count,
        "has_more": has_more,
        "limit": limit,
        "skip": skip,
    }

    if is_default_view:
        _cache_articles_view(response_data)

    return jsonify(response_data)


def _cache_articles_view(response_data):
    """Store default view in Redis."""
    try:
        redis_client = get_redis_client()
        if redis_client:
            redis_client.setex("articles_default_json", 3600, json.dumps(response_data))
    except Exception as e:
        logger.error(f"Redis cache set error: {e}")


def _feed_title_map() -> dict:
    """Feed URL -> feed title, for the <source> of an RSS item."""
    return {
        feed.get("url"): feed.get("title")
        for feed in fetch_from_couchdb("feeds") or []
        if feed.get("url")
    }


def _rss_items_xml(rss_articles: list) -> str:
    """The <item> elements of the articles, with their issues attached."""
    enrich_articles_with_issues(rss_articles)
    feed_title_map = _feed_title_map()
    return "\n".join(
        generate_rss_item_xml(article, feed_title_map, parse_datetime_safe)
        for article in rss_articles
    )


def _rss_response(
    items_xml: str, channel_title: str, channel_description: str
) -> Response:
    """An RSS 2.0 document around the given items.

    Every interpolated value is escaped: request.url carries the query
    string, and its "&" made the feed malformed for any request with two
    parameters, which is every request of the Stream page (#343).
    """
    build_date = datetime.now(timezone.utc).strftime("%a, %d %b %Y %H:%M:%S %z")
    rss_xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:atom="http://www.w3.org/2005/Atom" xmlns:moirai="{MOIRAI_RSS_NS}">
  <channel>
    <title>{xml_escape(channel_title)}</title>
    <link>{xml_escape(request.host_url)}</link>
    <description>{xml_escape(channel_description)}</description>
    <language>en</language>
    <lastBuildDate>{build_date}</lastBuildDate>
    <atom:link href={xml_quoteattr(request.url)} rel="self" type="application/rss+xml" />

{items_xml}

  </channel>
</rss>"""
    return Response(rss_xml, mimetype="application/rss+xml")


# The Stream page asks for the stream every two minutes for as long as it is
# open, and again on every section change. The default limits (50 an hour,
# 200 a day) cut off one open tab within hours; an own limit replaces them.
STREAM_RATE_LIMIT = "30 per minute"


@api_blueprint.route("/stream.rss", methods=["GET"])
@limiter.limit(STREAM_RATE_LIMIT)
def rss_feed():
    """Generate RSS 2.0 feed for the aggregated article stream. Public endpoint (no auth required)."""
    if not check_public_read_access():
        response = jsonify({"message": "Unauthorized"})
        response.status_code = 401
        return response

    # Fetch all data (reuse logic from list_articles)
    limit = int(request.args.get("limit", 100))  # Default to 100 items for RSS
    limit = min(max(limit, 1), 500)  # Clamp between 1-500

    # Stream sections (#266): one or several, comma-separated (#344). No
    # parameter, or every section, is the full stream, so existing
    # subscribers are unaffected.
    try:
        sections = parse_sections(request.args.get("section"))
    except ValueError:
        abort(
            400,
            description=(
                "section must be one or more of: "
                f"{', '.join(SECTIONS)} (comma-separated)"
            ),
        )
    # Caching: the RSS default limit and the Stream page's limit are cached,
    # per section (#308); any other limit is served uncached. Only the items
    # are cached: the channel header carries the request's own URL, so it is
    # built for every response instead of being served from whoever happened
    # to fill the cache.
    cache_key = stream_cache_key(sections, limit)
    redis_client = None
    items_xml = None
    if cache_key is not None:
        try:
            redis_client = get_redis_client()
            if redis_client:
                items_xml = redis_client.get(cache_key)
        except Exception as e:
            logger.error(f"Redis error in rss_feed: {e}")

    if items_xml is None:
        # Query CouchDB directly for RSS
        # Requires index on 'published' (or 'section', 'published') field
        selector = {"published": {MONGO_GT: None}}
        if len(sections) == 1:
            selector = {"section": sections[0], "published": {MONGO_GT: None}}
        elif sections:
            selector = {
                "section": {MONGO_IN: list(sections)},
                "published": {MONGO_GT: None},
            }
        rss_articles = query_couchdb(
            "articles",
            selector=selector,
            limit=limit,
            sort=[{"published": "desc"}],
        )

        items_xml = _rss_items_xml(rss_articles)

        if redis_client:
            try:
                redis_client.setex(cache_key, 3600, items_xml)
            except Exception as e:
                logger.error(f"Redis cache set error: {e}")

    channel_title = "Moirai Aggregated Stream"
    channel_description = "Aggregated news stream with AI-synthesized Events and Trends"
    if sections:
        label = sections_label(sections)
        noun = "section" if len(sections) == 1 else "sections"
        channel_title = f"{channel_title} — {label}"
        channel_description = f"{channel_description} ({label} {noun})"

    return _rss_response(items_xml, channel_title, channel_description)


@api_blueprint.route("/articles/<article_id>", methods=["DELETE"])
@admin_required
def delete_article(article_id):
    article = fetch_from_couchdb("articles", article_id)
    if not article:
        abort(404, description="Article not found")

    if delete_from_couchdb("articles", article_id, article["_rev"]):
        # Invalidate cache
        try:
            redis_client = get_redis_client()
            if redis_client:
                redis_client.delete(*STREAM_CACHE_KEYS)
        except Exception as e:
            logger.error(f"Redis invalidation error: {e}")
        return jsonify({"status": "deleted"})
    else:
        abort(500, description="Failed to delete article")


def _resolve_feed_url(feed_filter):
    """Resolve feed filter to actual feed URL."""
    if feed_filter.startswith(("http://", "https://")):
        return feed_filter
    feed_doc = fetch_from_couchdb("feeds", feed_filter)
    return feed_doc.get("url") if feed_doc else feed_filter


def _filter_issues_by_feed(selector, resolved_feed_url):
    """Filter issues by feed URL and selector."""
    articles = query_couchdb(
        "articles",
        selector={"feed_url": resolved_feed_url},
        fields=["link"],
        limit=10000,
    )
    links = [a.get("link") for a in articles if a.get("link")]
    if not links:
        return []

    issues = _all_issues(selector)
    link_set = set(links)
    return [
        issue
        for issue in issues
        if not (issue.get(MEMBERS) or [])
        or any((m or {}).get("id") in link_set for m in issue.get(MEMBERS, []))
    ]


def _all_issues(selector: dict) -> list[dict]:
    """Every Issue that matches the selector, read a page at a time.

    The pages follow `_id`, so an Issue written or deleted between two pages
    neither repeats nor pushes another out of the answer. A page that cannot
    be read raises `requests.RequestException`: a part of the list is not
    returned as the whole of it.
    """
    issues: list[dict] = []
    after = None  # in CouchDB's collation null sorts before every id
    while True:
        page = query_couchdb(
            "issues",
            selector={"$and": [selector, {"_id": {MONGO_GT: after}}]},
            sort=[{"_id": "asc"}],
            limit=ISSUE_LIST_PAGE,
            raise_on_error=True,
        )
        issues.extend(page)
        if len(page) < ISSUE_LIST_PAGE:
            return issues
        after = page[-1]["_id"]


def _wants_automatic_events() -> bool:
    """Whether the caller asked for the Events of the event grouping too."""
    return request.args.get("include_automatic", "").lower() in ("1", "true", "yes")


# --- Issues (Synthesized Resonances) ---
@api_blueprint.route("/issues", methods=["GET"])
def list_issues():
    if not check_public_read_access():
        response = jsonify({"message": "Unauthorized"})
        response.status_code = 401
        return response

    feed_filter = request.args.get("feed_url")
    kind = request.args.get(KIND)  # event, trend, epic
    status = request.args.get("status")  # active, closed

    selector = {}
    if kind:
        selector[KIND] = kind
    if status:
        selector["status"] = status
    # The event grouping makes tens of Events a day (#378); the list is of
    # the Issues somebody made unless the caller asks for the others too.
    if not _wants_automatic_events():
        selector = without_automatic_events(selector)

    # A query, not a read of the whole database: the filter runs in CouchDB,
    # and the design documents of the indexes stay out of the answer. The
    # answer is still the whole list, read in pages.
    try:
        if feed_filter:
            resolved_feed_url = _resolve_feed_url(feed_filter)
            return jsonify(_filter_issues_by_feed(selector, resolved_feed_url))
        return jsonify(_all_issues(selector))
    except requests.exceptions.RequestException:
        abort(503, description="The issues could not be read.")


@api_blueprint.route("/issues", methods=["POST"])
@jwt_required
@limiter.limit("30 per minute")
def create_issue():
    try:
        validated = IssueCreateRequest(**request_json_object())
    except ValidationError as e:
        abort(400, description=str(e))

    members = [article_member(link) for link in validated.article_links]
    issue_doc = new_issue(
        validated.title, validated.description, members, validated.kind
    )
    issue_doc["public"] = validated.public

    # CouchDB's answer to the POST: {"ok": true, "id": ..., "rev": ...}.
    stored = store_to_couchdb("issues", issue_doc)
    if not stored or not stored.get("id"):
        abort(500, description="Failed to create issue")
    history.record_issue_write(None, {**issue_doc, "_id": stored["id"]}, _history_by())

    return jsonify({"issue_id": stored["id"], "title": validated.title}), 201


@api_blueprint.route("/issues/<issue_id>", methods=["GET"])
def get_issue(issue_id):
    # Same rule as the list above. The route had no check at all, and the
    # stream feed now carries issue ids (#376).
    if not check_public_read_access():
        response = jsonify({"message": "Unauthorized"})
        response.status_code = 401
        return response

    issue = fetch_from_couchdb("issues", issue_id)
    if not issue:
        abort(404, description=ERROR_ISSUE_NOT_FOUND)
    if request.args.get("expand") == "issues":
        issue["nested_issues"] = _nested_issue_summaries(issue)
        issue["parent_issues"] = issues_holding(issue_id)
    return jsonify(issue)


# Upper bound on the nested issues one GET /api/issues/<id>?expand=issues resolves.
NESTED_ISSUES_LIMIT = 50


def _nested_issue_summaries(issue: dict) -> list[dict]:
    """The issues an issue holds as members, each with its article links.

    A trend's articles are those of its events; the Stream page's side column
    asks for them with ``?expand=issues`` (#376). One level is resolved.

    An Event of the grouping comes with when it was reported, by how many
    publishers and in how many languages, which is what the side column
    draws a Trend's timeline from (#393). An Event that no longer exists is
    listed as the Trend remembers it, marked ``gone``.
    """
    held_ids = [
        str(member["id"])
        for member in issue.get(MEMBERS) or []
        if member.get("type") == ISSUE and member.get("id")
    ][:NESTED_ISSUES_LIMIT]
    if not held_ids:
        return []

    # One query for all of them, then back into the order of the members.
    children = query_couchdb(
        "issues", selector={"_id": {MONGO_IN: held_ids}}, limit=len(held_ids)
    )
    children_by_id = {child.get("_id"): child for child in children}

    remembered = _remembered_events(issue)
    summaries = []
    for held_id in held_ids:
        child = children_by_id.get(held_id)
        if child:
            summaries.append(_nested_summary(child))
        elif held_id in remembered:
            summaries.append(remembered[held_id])
    return summaries


def _nested_summary(child: dict) -> dict:
    summary = {
        "id": child.get("_id"),
        TITLE: child.get(TITLE),
        KIND: child.get(KIND),
        "article_links": [
            m["id"]
            for m in child.get(MEMBERS) or []
            if m.get("type") == ARTICLE and m.get("id")
        ],
    }
    event = child.get("event")
    if child.get("origin") == EVENT_GROUP_ORIGIN and isinstance(event, dict):
        summary.update(
            {
                "first_published": event.get("first_published"),
                "last_published": event.get("last_published"),
                "sources": source_count(child),
                "languages": language_count(child),
                "archived": bool(event.get("archived_at")),
            }
        )
    return summary


def _remembered_events(issue: dict) -> dict[str, dict]:
    """The Events an automatic Trend lists, as it knew them, by id.

    The Trend outlives its Events (#532), and a timeline with holes in it
    says less than one that names what was there.
    """
    trend = issue.get("trend")
    listed = trend.get("events") if isinstance(trend, dict) else None
    remembered = {}
    for entry in listed if isinstance(listed, list) else []:
        if not isinstance(entry, dict) or not entry.get("id"):
            continue
        remembered[str(entry["id"])] = {
            "id": str(entry["id"]),
            TITLE: entry.get(TITLE),
            KIND: KIND_EVENT,
            "article_links": [],
            "first_published": entry.get("first_published"),
            "last_published": entry.get("last_published"),
            "gone": True,
        }
    return remembered


@api_blueprint.route("/issues/<issue_id>", methods=["DELETE"])
@admin_required
def delete_issue(issue_id):
    issue = fetch_from_couchdb("issues", issue_id)
    if not issue:
        abort(404)
    if delete_from_couchdb("issues", issue_id, issue["_rev"]):
        history.record_issue_deleted(issue, "deleted", _history_by())
        return jsonify({"status": "deleted"})
    abort(500)


@api_blueprint.route("/issues/<issue_id>/members", methods=["DELETE"])
@admin_required
def remove_issue_member(issue_id):
    """Remove a specific member (an article or a nested issue) from an issue."""
    member_id = (request.get_json(silent=True) or {}).get("id")
    if not member_id:
        abort(400, description="The id of the member is required")

    issue = fetch_from_couchdb("issues", issue_id)
    if not issue:
        abort(404)
    members = issue.get(MEMBERS)
    if not isinstance(members, list):
        abort(500, description="Failed to update issue")
    kept = [m for m in members if (m or {}).get("id") != member_id]
    before = dict(issue)
    issue.update(recorded_change(issue, {MEMBERS: kept}))
    if not update_couchdb_doc("issues", issue_id, issue):
        abort(500, description="Failed to update issue")
    history.record_issue_write(before, issue, _history_by())
    return jsonify(issue)


@api_blueprint.route("/issues/<issue_id>", methods=["PATCH"])
@admin_required
def patch_issue(issue_id):
    """Partial update for an issue — currently supports toggling `public`."""
    data = request.json or {}
    issue = fetch_from_couchdb("issues", issue_id)
    if not issue:
        abort(404, description=ERROR_ISSUE_NOT_FOUND)

    updates = {}
    if "public" in data:
        updates["public"] = bool(data["public"])

    if not updates:
        return jsonify(issue)

    written = recorded_change(issue, updates)
    if update_couchdb_doc_safe("issues", issue_id, written):
        history.record_issue_write(issue, {**issue, **written}, _history_by())
        updated = fetch_from_couchdb("issues", issue_id)
        return jsonify(updated)
    abort(500, description="Failed to update issue")


@api_blueprint.route("/mythology", methods=["GET"])
@limiter.limit("60 per minute")
def get_mythology():
    """Public endpoint returning platform stats and public issues for the Mythology page.

    The stats are document counts and the issue list is a query for public
    issues only: the handler never loads whole databases (#369).
    """
    public = query_couchdb(
        "issues",
        selector={"public": True},
        limit=MYTHOLOGY_PUBLIC_ISSUES_LIMIT,
        fields=[
            "_id",
            TITLE,
            "description",
            KIND,
            "status",
            CREATED_AT,
            MEMBERS,
            # The old names too, for an Issue not yet renamed (#408).
        ],
    )

    public_issues = [
        {
            "_id": i["_id"],
            TITLE: i.get(TITLE, ""),
            "description": i.get("description", ""),
            KIND: i.get(KIND, KIND_EVENT),
            "status": i.get("status", STATUS_ACTIVE),
            CREATED_AT: i.get(CREATED_AT),
            "members_count": len(i.get(MEMBERS) or []),
        }
        for i in public
    ]

    return jsonify(
        {
            "stats": {
                "feeds": count_docs("feeds") or 0,
                "articles": count_docs("articles") or 0,
                "issues": count_docs("issues") or 0,
            },
            "public_issues": public_issues,
        }
    )


# A failed call does not say the post is not out: the answer may have been
# lost after Bluesky published it (#494).
BLUESKY_POST_FAILED = (
    "Bluesky post failed. It may still have been published; "
    "check the account before trying again."
)


def _issue_to_share(issue_id: str, model):
    """Check a share request for an Issue (#474): the validated request, the
    Issue and the deployment's Bluesky credentials, or the error response.

    An Issue that was already shared is refused with 409 and the URL of its
    post (#494), and one that another share is posting right now with 409
    and no post (#506): nothing is proposed and nothing is posted. With
    ``repost_of``, the latest post, the reader wants another one (#494).
    """
    try:
        validated = model(**request_json_object())
    except ValidationError as exc:
        return None, None, None, (jsonify({"error": str(exc)}), 400)

    handle, app_password = bluesky_credentials()
    if not handle or not app_password:
        error = {"error": "Bluesky credentials not configured"}
        return None, None, None, (jsonify(error), 400)

    issue = fetch_from_couchdb("issues", issue_id)
    if not issue:
        abort(404, description=ERROR_ISSUE_NOT_FOUND)

    state = issue_share_state(issue, repost_of=validated.repost_of)
    refusal = _share_refusal(state, issue, handle)
    if refusal:
        return None, None, None, refusal
    return validated, issue, (handle, app_password), None


def _share_refusal(state: str, issue: dict | None, handle: str):
    """The 409 of an Issue that is not shared now, or None: it was shared
    (with its post, #494), or another share of it is under way (#506).
    ``reason`` tells the two apart. An unfinished share is the caller's to
    decide: a reviewed text may take it over."""
    if state == SHARE_SHARED:
        posted = existing_bluesky_post(issue or {}) or ""
        error = {
            "error": "This Issue was already shared to Bluesky",
            "reason": SHARE_SHARED,
            "uri": posted,
            "url": bluesky_uri_to_url(posted, handle) or posted,
        }
        return jsonify(error), 409
    if state == SHARE_NOT_SHARED:
        error = {"error": SHARE_NOT_SHARED_MESSAGE, "reason": SHARE_NOT_SHARED}
        return jsonify(error), 409
    if state == SHARE_IN_PROGRESS:
        error = {"error": SHARE_IN_PROGRESS_MESSAGE, "reason": SHARE_IN_PROGRESS}
        return jsonify(error), 409
    return None


def _claim_refusal(claim: ShareClaim, handle: str, reviewed: bool):
    """The answer to a share that could not claim its Issue (#506), or None
    when it did. A reader with a text (``reviewed``) is told what to check
    before posting; a share that posts unseen, that a person is needed."""
    if claim.state == SHARE_CLAIMED:
        return None
    if claim.state == SHARE_MISSING:
        abort(404, description=ERROR_ISSUE_NOT_FOUND)
    if claim.state == SHARE_UNFINISHED:
        message = SHARE_UNFINISHED_WARNING if reviewed else SHARE_UNFINISHED_MESSAGE
        error = {"error": message, "reason": SHARE_UNFINISHED}
        return jsonify(error), 409
    refusal = _share_refusal(claim.state, claim.issue, handle)
    return refusal or (jsonify({"error": SHARE_CLAIM_FAILED_MESSAGE}), 503)


def _unseen_post_text(issue: dict) -> str | None:
    """The model's post of an Issue, to send without a review; None when the
    model did not write it (#495)."""
    llm_config = resolve_llm_config(PURPOSE_SOCIAL_EXPORT)
    proposal = propose_issue_post_text(issue, articles_of_issue(issue), llm_config)
    return proposal.text[:BLUESKY_MAX_CHARS] if proposal.generated else None


@api_blueprint.route("/issues/<issue_id>/share/preview", methods=["POST"])
@admin_required
@limiter.limit("10/minute")
def share_issue_preview(issue_id: str):
    """Propose the text of a post about an Issue; nothing is posted.

    ``generated`` is false when the model could not write it and the text is
    the Issue's title and description (#495): the reader decides. The model's
    text is not cut, so the reader sees all of it and shortens it to fit.
    """
    validated, issue, _, error = _issue_to_share(issue_id, ShareIssuePreviewRequest)
    if error:
        return error

    llm_config = resolve_llm_config(PURPOSE_SOCIAL_EXPORT)
    proposal = propose_issue_post_text(issue, articles_of_issue(issue), llm_config)
    body = {
        "text": proposal.text,
        "generated": proposal.generated,
        "max_chars": BLUESKY_MAX_CHARS,
    }
    warnings = []
    if not proposal.generated:
        warnings.append(
            "The model could not write the post. The text is the Issue's "
            "title and description."
        )
    state = issue_share_state(issue, repost_of=validated.repost_of)
    if state == SHARE_UNFINISHED:
        # The reader decides, having looked at the account (#506).
        body["unfinished"] = True
        warnings.append(SHARE_UNFINISHED_WARNING)
    if warnings:
        body["warning"] = " ".join(warnings)
    return jsonify(body)


@api_blueprint.route("/issues/<issue_id>/share", methods=["POST"])
@admin_required
@limiter.limit("10/minute")
def share_issue(issue_id: str):
    """Share an Issue to Bluesky, from the deployment's account.

    With ``text``, exactly that is posted (the review step of the side
    column, #474). Without it the model writes the post and it is sent
    unseen; if the model fails, nothing is posted (502, #495). The post is
    text only: an Issue has no address a reader outside the deployment can
    open. The post's URI is recorded in the Issue's ``social_posts``.

    One share of an Issue at a time (#506): the Issue is claimed before the
    model is asked, and a second share that overlaps is refused with 409. A
    share that did not finish may have posted, so the answer after it is 409
    until a reader who was told so sends ``text`` with ``after_unfinished``.

    An Issue that was shared is posted again only with a reviewed ``text``
    and ``repost_of``, the URI of its latest post (#494).
    """
    validated, issue, credentials, error = _issue_to_share(issue_id, ShareIssueRequest)
    if error:
        return error

    claim = claim_issue_share(
        issue, take_over=validated.after_unfinished, repost_of=validated.repost_of
    )
    reviewed = validated.text is not None
    refusal = _claim_refusal(claim, credentials[0], reviewed)
    if refusal:
        return refusal

    post_text = validated.text
    if post_text is None:
        post_text = _unseen_post_text(issue)
    if post_text is None:
        release_issue_share(claim)
        error = {"error": "The model could not write the post; nothing was posted"}
        return jsonify(error), 502

    # The model may have been slow: post only while the claim is ours.
    claim = renew_issue_share(claim)
    refusal = _claim_refusal(claim, credentials[0], reviewed)
    if refusal:
        return refusal

    try:
        post_uri = post_to_bluesky(*credentials, post_text)
    except Exception as exc:
        # The post may be public already (a timeout after Bluesky accepted
        # it), so the answer does not say that nothing was posted. The claim
        # stays then; it is given back only when Bluesky refused the request.
        logger.error("Bluesky post failed", exc_info=True)
        if post_was_refused(exc):
            release_issue_share(claim)
        return jsonify({"error": BLUESKY_POST_FAILED}), 502

    # The post is out: the record replaces the claim.
    recorded = record_issue_share(claim, post_uri)

    post_url = bluesky_uri_to_url(post_uri, credentials[0]) or post_uri
    body = {"status": "shared", "uri": post_uri, "url": post_url}
    if not recorded:
        # The post is public; only the record is missing. The claim is still
        # on the Issue, so a share that posts unseen is refused and a reader
        # is warned (#506). Said here too, so that nobody posts it again.
        # The id logged is the stored document's, not the request path's.
        logger.error(
            "Issue %s was posted to Bluesky (%s) but not marked",
            issue.get("_id"),
            post_uri,
        )
        body["warning"] = (
            "Shared, but the Issue could not be updated to record it. "
            "Do not post it again."
        )
    return jsonify(body)


def _article_to_share(model):
    """Check a share request for an article (#379): the validated request,
    the article it names and the deployment's Bluesky credentials, or the
    error response to return.

    The stream knows an article by its link (its `_id` there is the feed
    item's guid, which is the link), not by the CouchDB id, a hash that no
    feed carries; so the article is named in the body, not in the path.
    """
    try:
        validated = model(**request_json_object())
    except ValidationError as exc:
        return None, None, None, (jsonify({"error": str(exc)}), 400)

    handle, app_password = bluesky_credentials()
    if not handle or not app_password:
        error = {"error": "Bluesky credentials not configured"}
        return None, None, None, (jsonify(error), 400)

    found = query_couchdb("articles", {"link": validated.link}, limit=1)
    if not found:
        abort(404, description="Article not found")
    return validated, found[0], (handle, app_password), None


@api_blueprint.route("/articles/share/preview", methods=["POST"])
@admin_required
@limiter.limit("10/minute")
def share_article_preview():
    """Propose the text of a post about an article; nothing is posted."""
    validated, article, _, error = _article_to_share(ShareArticlePreviewRequest)
    if error:
        return error

    link = article.get("link", validated.link)
    llm_config = resolve_llm_config(PURPOSE_SOCIAL_EXPORT)
    proposal = propose_article_post_text(article, llm_config)
    try:
        text = fit_post_text(proposal.text) if proposal.text else ""
    except ValueError:
        text = ""
    body = {
        "text": text,
        "link": link,
        "max_chars": BLUESKY_MAX_CHARS,
        "generated": proposal.generated,
    }
    if not text:
        # Neither the model nor the title gave a text: the reader writes it.
        body["warning"] = "No text could be proposed: write the post yourself."
    elif not proposal.generated:
        body["warning"] = (
            "The model could not write the post: this is the article's title."
        )
    return jsonify(body)


@api_blueprint.route("/articles/share", methods=["POST"])
@admin_required
@limiter.limit("10/minute")
def share_article():
    """Post exactly the text the reader reviewed, with the article's link
    as a link card beside it. Nothing is stored on the article."""
    validated, article, credentials, error = _article_to_share(ShareArticleRequest)
    if error:
        return error

    link = article.get("link", validated.link)
    try:
        text = fit_post_text(validated.text)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    try:
        post_uri = post_to_bluesky(
            *credentials,
            text,
            link=link,
            link_title=article.get("title") or "",
            link_description=article.get("summary") or "",
        )
    except Exception:
        logger.error("Bluesky post failed", exc_info=True)
        return jsonify({"error": BLUESKY_POST_FAILED}), 502

    post_url = bluesky_uri_to_url(post_uri, credentials[0]) or post_uri
    return jsonify({"status": "shared", "uri": post_uri, "url": post_url})


# --- Config ---
# Settings of the Google and Microsoft Entra sign-in, removed in #453.
REMOVED_CONFIG_KEYS = ("google_client_id", "entra_client_id", "entra_tenant_id")


@api_blueprint.route("/config", methods=["GET"])
@admin_required
def get_config():
    # Helper to return the effective config
    return jsonify(
        {
            "allow_public_read": get_public_read_setting(),
            "chat_export_verbose": get_chat_export_verbose_setting(),
            "iteration_interval": get_iteration_interval_setting(),
            "version": version.get_version_string(),
            "components": get_component_versions(),
            "default_llm_provider": os.environ.get("DEFAULT_LLM_PROVIDER", "ollama"),
            "default_model_name": os.environ.get("MODEL_NAME", "llama3.1"),
            # In-cluster AISA proxy status (never includes the key)
            "aisa": aisa_status(),
            # Include public auth config
            **get_auth_config(),
        }
    )


@api_blueprint.route("/config", methods=["PUT"])
@admin_required
def update_config():
    # Validate input
    body = request_json_object()
    try:
        validated = ConfigUpdateRequest(**body)
    except ValidationError as e:
        abort(400, description=str(e))

    # Fetch existing to get rev
    current_doc = get_config_doc()

    new_doc = {"_id": "main"}

    if current_doc:
        new_doc.update(current_doc)

    # Written by releases before 1.0, read by nothing since #453: a save of
    # the settings takes them out of the document and of the answer.
    for removed_key in REMOVED_CONFIG_KEYS:
        new_doc.pop(removed_key, None)

    if validated.allow_public_read is not None:
        new_doc["allow_public_read"] = validated.allow_public_read

    if validated.chat_export_verbose is not None:
        new_doc["chat_export_verbose"] = validated.chat_export_verbose

    if validated.iteration_interval is not None:
        new_doc["iteration_interval"] = validated.iteration_interval

    # Taken when the key is sent at all, so that an empty value clears it.
    if "github_client_id" in body:
        new_doc["github_client_id"] = body["github_client_id"]

    if "github_client_secret" in body:
        new_doc["github_client_secret"] = body["github_client_secret"]

    if update_couchdb_doc("config", "main", new_doc):
        return jsonify({"status": "updated", "config": new_doc})
    else:
        abort(500, description="Failed to update config")


def _llm_catalog_payload() -> dict:
    """Active model catalog plus what the editor needs (never any API key)."""
    doc = llm_catalog.load_catalog_doc(force=True)
    file_data = llm_catalog.read_catalog_file()
    active = doc if doc is not None else (file_data or {})
    parsed = llm_catalog.load_catalog()
    return {
        "source": llm_catalog.catalog_source(),
        "catalog": active.get("catalog") or {},
        "purposes": active.get("purposes") or {},
        "updated_at": (doc or {}).get("updated_at"),
        "updated_by": (doc or {}).get("updated_by"),
        "file": file_data,
        # Entries the running services ignore (e.g. aisa without a model).
        "skipped": [
            name
            for name in active.get("catalog") or {}
            if not parsed or name not in parsed.entries
        ],
        "purpose_info": [
            {
                "id": purpose,
                "needs": needs,
                "description": llm_catalog.PURPOSE_DESCRIPTIONS.get(purpose, ""),
            }
            for purpose, needs in llm_catalog.PURPOSE_CAPABILITIES.items()
        ],
        "providers": sorted(llm_catalog.KNOWN_PROVIDERS),
        "capabilities": sorted(llm_catalog.KNOWN_CAPABILITIES),
    }


@api_blueprint.route("/llm/catalog", methods=["GET"])
@admin_required
def get_llm_catalog():
    return jsonify(_llm_catalog_payload())


@api_blueprint.route("/llm/catalog", methods=["PUT"])
@admin_required
@limiter.limit("20 per minute")
def update_llm_catalog():
    try:
        validated = LlmCatalogUpdateRequest(**(request.get_json(silent=True) or {}))
    except ValidationError as e:
        errors = [
            ".".join(str(part) for part in err["loc"]) + ": " if err["loc"] else ""
            for err in e.errors()
        ]
        errors = [
            prefix + err["msg"].removeprefix("Value error, ")
            for prefix, err in zip(errors, e.errors())
        ]
        return jsonify({"error": "Invalid model catalog", "details": errors}), 400
    except TypeError:
        return jsonify({"error": "Invalid model catalog"}), 400

    doc = validated.to_document()
    doc["updated_at"] = datetime.now(timezone.utc).isoformat()
    doc["updated_by"] = getattr(g, "user_email", None) or getattr(g, "user_id", None)
    existing = fetch_from_couchdb(llm_catalog.CATALOG_DB, llm_catalog.CATALOG_DOC_ID)
    if existing:
        doc["_rev"] = existing["_rev"]
    if not update_couchdb_doc(llm_catalog.CATALOG_DB, llm_catalog.CATALOG_DOC_ID, doc):
        abort(500, description="Failed to store model catalog")
    llm_catalog.invalidate_catalog_cache()
    logger.info(
        "Model catalog updated by %s: %d entries",
        doc["updated_by"],
        len(doc["catalog"]),
    )
    return jsonify(_llm_catalog_payload())


@api_blueprint.route("/llm/catalog", methods=["DELETE"])
@admin_required
def reset_llm_catalog():
    """Drop the admin-edited catalog so the Helm values (file) apply again."""
    existing = fetch_from_couchdb(llm_catalog.CATALOG_DB, llm_catalog.CATALOG_DOC_ID)
    if existing and not delete_from_couchdb(
        llm_catalog.CATALOG_DB, llm_catalog.CATALOG_DOC_ID, existing["_rev"]
    ):
        abort(500, description="Failed to reset model catalog")
    llm_catalog.invalidate_catalog_cache()
    return jsonify(_llm_catalog_payload())


@api_blueprint.route("/scheduler/logs", methods=["GET"])
@admin_required
def list_scheduler_logs():
    logs = get_scheduler_logs()
    limit = request.args.get("limit")
    if limit:
        try:
            limit_value = int(limit)
        except ValueError:
            abort(400, description="Invalid limit")
        if limit_value > 0:
            logs = logs[-limit_value:]
    return jsonify({"logs": logs})


# --- Stats ---


@api_blueprint.route("/stats", methods=["GET"])
@jwt_required
def get_stats():
    """Retrieve aggregation statistics from CouchDB MapReduce views."""
    from .db import query_couchdb_view

    try:
        # 1. Article Language Stats
        lang_rows = query_couchdb_view("articles", "stats", "by_language", group=True)
        lang_stats = {row["key"]: row["value"] for row in lang_rows}

        # 2. Feed Health Stats
        health_rows = query_couchdb_view("feeds", "health", "status", group=True)
        health_stats = {row["key"]: row["value"] for row in health_rows}

        return jsonify(
            {
                "articles": {
                    "by_language": lang_stats,
                    "total": sum(lang_stats.values()),
                },
                "feeds": {"health": health_stats, "total": sum(health_stats.values())},
            }
        )
    except requests.exceptions.HTTPError as e:
        # CouchDB returned an HTTP error (401, 403, 5xx, etc.)
        # Log detailed error internally but return user-friendly message
        # Truncate response text to avoid excessive logging
        response_preview = e.response.text[:200] if e.response.text else ""
        logger.error(
            f"CouchDB HTTP error in /stats: {e.response.status_code} {response_preview}"
        )

        # Return appropriate message based on error type
        if 400 <= e.response.status_code < 500:
            abort(502, description="Unable to retrieve statistics")
        else:
            abort(502, description="Statistics temporarily unavailable")
    except requests.exceptions.RequestException as e:
        # Network or connection error
        logger.error(f"CouchDB connection error in /stats: {e}")
        abort(503, description="Database unavailable")

    # Fallback return to avoid implicit None; should be unreachable
    return jsonify(
        {
            "articles": {"by_language": {}, "total": 0},
            "feeds": {"health": {}, "total": 0},
        }
    )


# --- Search Endpoints ---


SEARCH_RESULT_LIMIT = 200
SEARCH_FIELDS = ARTICLE_SEARCH_TEXT_FIELDS
# A search reads the whole index. One attempt with room to finish: a retry of
# a slow search only adds a second scan.
SEARCH_TIMEOUT_SECONDS = 20
ERROR_SEARCH_FORMAT = "format must be json or rss"
ERROR_SEARCH_UNAVAILABLE = "The search could not be completed. Try again."
ERROR_SEARCH_DATE = (
    "Invalid {name} format. Use ISO format: YYYY-MM-DD or YYYY-MM-DDTHH:MM:SS"
)


def _search_date(name: str) -> str | None:
    """The ISO form of the `from` or `to` parameter, or None when it is absent."""
    value = request.args.get(name, "")
    if not value:
        return None
    try:
        return datetime.fromisoformat(value).isoformat()
    except ValueError:
        abort(400, description=ERROR_SEARCH_DATE.format(name=f"date_{name}"))


def _search_selector(query: str) -> dict:
    """Articles whose title, summary or content holds the text, newest first.

    The text is matched literally and without regard to case. `published`
    is always part of the selector, so the sort can use its index.

    The selector reads only fields of the search index (#387), so CouchDB
    answers from the index and loads no document.
    """
    pattern = f"(?i){re.escape(query)}"
    published = {MONGO_GT: None}
    date_from = _search_date("from")
    date_to = _search_date("to")
    if date_from:
        published = {MONGO_GTE: date_from}
    if date_to:
        published[MONGO_LTE] = date_to
    selector = {
        "published": published,
        MONGO_OR: [{field: {MONGO_REGEX: pattern}} for field in SEARCH_FIELDS],
    }
    # Naming every indexed field lets CouchDB choose the search index, which
    # holds only the documents that have them all.
    for field in SEARCH_FIELDS:
        selector[field] = {MONGO_GT: None}
    return selector


@api_blueprint.route("/articles/search", methods=["GET"])
@jwt_required
@limiter.limit("20 per minute")
def search_articles_endpoint():
    """Search articles by keyword with optional date filters, newest first.

    `format=rss` answers with the items of /api/stream.rss (section,
    annotations, events and trends), so the Stream page shows the results as
    its own rows (#377); the default is a JSON summary.
    """
    query = request.args.get("q", "").strip()
    if not query:
        abort(400, description=ERROR_QUERY_REQUIRED)

    result_format = request.args.get("format", "json")
    if result_format not in ("json", "rss"):
        abort(400, description=ERROR_SEARCH_FORMAT)

    try:
        limit = int(request.args.get("limit", 50))
    except ValueError:
        abort(400, description=ERROR_LIMIT_INTEGER)
    limit = min(max(limit, 1), SEARCH_RESULT_LIMIT)

    # A failed or timed-out search must not read as "nothing mentions this".
    # Two steps (#387): the ids of the matches from the search index, then
    # those documents by id. Asking for the documents in the first step would
    # make CouchDB load every article to test it.
    try:
        hits = query_couchdb(
            "articles",
            selector=_search_selector(query),
            limit=limit,
            sort=[{"published": "desc"}],
            fields=["_id", "published"],
            use_index=ARTICLE_SEARCH_INDEX,
            timeout=SEARCH_TIMEOUT_SECONDS,
            retry=False,
            raise_on_error=True,
        )
        articles = fetch_docs_by_ids(
            "articles", [hit["_id"] for hit in hits], raise_on_error=True
        )
    except requests.exceptions.RequestException:
        abort(503, description=ERROR_SEARCH_UNAVAILABLE)

    if result_format == "rss":
        return _rss_response(
            _rss_items_xml(articles),
            f"Moirai Search — {query}",
            f"Articles that mention {query}",
        )

    results = [
        {
            "_id": article.get("_id"),
            "title": article.get("title", "Untitled"),
            "link": article.get("link", ""),
            "published": article.get("published", ""),
            "feed_url": article.get("feed_url", ""),
            "feed_title": article.get("feed_title", "Unknown"),
            "description": (article.get("summary") or "")[:200],
        }
        for article in articles
    ]

    return jsonify({"total": len(results), "query": query, "results": results})


@api_blueprint.route("/articles/recent", methods=["GET"])
@jwt_required
@limiter.limit("20 per minute")
def get_recent_articles_endpoint():
    """Get most recent articles"""
    try:
        hours = int(request.args.get("hours", 24))
        limit = int(request.args.get("limit", 50))
    except ValueError:
        abort(400, description="hours and limit must be integers")

    if hours > 168:  # Max 1 week
        hours = 168
    if limit > 200:
        limit = 200

    from datetime import timedelta

    # Calculate cutoff timestamp
    cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)
    cutoff_str = cutoff.isoformat()

    # Use Mango query to filter at database level
    selector = {"published": {MONGO_GTE: cutoff_str}}

    # Query with sort by published date descending
    articles = query_couchdb(
        "articles",
        selector=selector,
        limit=limit * 2,  # Fetch extra to account for parsing issues
        sort=[{"published": "desc"}],
    )

    results = []
    for article in articles:
        pub_str = article.get("published", "")
        if pub_str:
            try:
                pub_dt = parse_datetime_safe(pub_str)
                # Double-check in case CouchDB string comparison differs from parsed date
                if pub_dt >= cutoff:
                    results.append(
                        {
                            "_id": article.get("_id"),
                            "title": article.get("title", "Untitled"),
                            "link": article.get("link", ""),
                            "published": pub_str,
                            "feed_title": article.get("feed_title", "Unknown"),
                            "description": article.get("description", "")[:200],
                            "_sort_date": pub_dt,
                        }
                    )
            except (ValueError, AttributeError):
                # Skip articles with invalid/unparseable date formats rather than failing the entire request.
                # This allows the API to return valid articles even if some have malformed timestamps.
                pass

        if len(results) >= limit:
            break

    # Sort by published date descending (in case CouchDB sort isn't perfect)
    results.sort(
        key=lambda x: x.get("_sort_date", datetime.min.replace(tzinfo=timezone.utc)),
        reverse=True,
    )
    for r in results:
        r.pop("_sort_date", None)

    return jsonify({"total": len(results), "hours": hours, "results": results[:limit]})


def _history_by() -> dict:
    """Who the History says made a request: the signed-in user."""
    return {"source": "api", "user": getattr(g, "user_id", None)}


def _history_time(name: str) -> datetime | None:
    """A time of the query string, None when it is not given; 400 when unreadable."""
    raw = request.args.get(name, "").strip()
    if not raw:
        return None
    raw = raw.replace("Z", "+00:00")
    # A "+" of an offset arrives as a space when it was not encoded; a space
    # between the date and the time is read as it is.
    for text in (raw.replace(" ", "+"), raw):
        try:
            return datetime.fromisoformat(text)
        except ValueError:
            continue
    return abort(400, description=f"'{name}' is not a time in ISO 8601.")


@api_blueprint.route("/history", methods=["GET"])
@jwt_required
@limiter.limit("30 per minute")
def read_history():
    """The History (#532): what happened to the Issues, newest first.

    ``since`` and ``until`` are ISO 8601 times, ``limit`` at most
    ``history.READ_LIMIT``, ``order=asc`` gives the oldest first.
    Entries about the feasts of every year are left out unless
    ``include_recurring=true``.
    """
    try:
        limit = int(request.args.get("limit", 100))
    except ValueError:
        abort(400, description=ERROR_LIMIT_INTEGER)
    since, until = _history_time("since"), _history_time("until")
    newest_first = request.args.get("order", "desc").lower() != "asc"
    recurring = request.args.get("include_recurring", "").lower() in (
        "1",
        "true",
        "yes",
    )
    try:
        entries = history.read(since, until, limit, newest_first, recurring)
    except requests.exceptions.RequestException:
        abort(503, description="The history could not be read.")
    for entry in entries:
        entry.pop("_rev", None)
    return jsonify({"entries": entries})


@api_blueprint.route("/issues/search", methods=["GET"])
@jwt_required
@limiter.limit("20 per minute")
def search_issues_endpoint():
    """Search issues by keyword using CouchDB query"""
    query = request.args.get("q", "").strip()
    if not query:
        abort(400, description=ERROR_QUERY_REQUIRED)

    safe_query = re.escape(query)

    try:
        limit = int(request.args.get("limit", 20))
    except ValueError:
        abort(400, description=ERROR_LIMIT_INTEGER)

    if limit > 100:
        limit = 100

    # Use Mango query with regex for case-insensitive search
    selector = {
        "$or": [
            {TITLE: {"$regex": f"(?i){safe_query}"}},
            {"description": {"$regex": f"(?i){safe_query}"}},
        ]
    }

    if not _wants_automatic_events():
        selector = without_automatic_events(selector)

    issues = query_couchdb("issues", selector=selector, limit=limit)

    results = []
    for issue in issues:
        results.append(
            {
                "_id": issue.get("_id"),
                TITLE: issue.get(TITLE, "Untitled"),
                "description": issue.get("description", ""),
                KIND: issue.get(KIND, KIND_EVENT),
                "status": issue.get("status", STATUS_ACTIVE),
                "members_count": len(issue.get(MEMBERS, [])),
            }
        )

    return jsonify({"total": len(results), "query": query, "results": results})


# --- Bluesky account (#483) ---
# One sign-in against Bluesky per call: few are needed, and Bluesky limits
# sign-ins per account, so the rate is kept below that of the share route.
# The deployment has one account, so the count is one for all callers, not
# one per token (_bluesky_account_rate_limit_key): a second admin, or a
# new token, gets no fresh budget. It is shared across processes and
# replicas when the limiter counts in Redis (REDIS_HOST, the Helm default);
# without Redis each API process counts on its own. The limit is checked
# after admin_required, so a caller who is not an admin cannot use it up.
BLUESKY_ACCOUNT_TEST_RATE_LIMIT = "3/minute;20/hour"


def _bluesky_account_rate_limit_key() -> str:
    """One key for every caller: the budget is the account's, not a token's."""
    return "bluesky-account"


@api_blueprint.route("/bluesky/account/test", methods=["POST"])
@admin_required
@limiter.limit(
    BLUESKY_ACCOUNT_TEST_RATE_LIMIT, key_func=_bluesky_account_rate_limit_key
)
def test_bluesky_account():
    """Sign in with the deployment's Bluesky credentials and show the account.

    The credentials come from the environment (the Secret) only; nothing is
    stored or taken from the request. The answer names the account as
    Bluesky sees it, never the app password, and a failed sign-in answers
    without the exception's text, which may quote the request.
    """
    from .bluesky_ops import bluesky_account, sign_in_failure

    handle, app_password = bluesky_credentials()
    if not handle or not app_password:
        return (
            jsonify(
                {
                    "error": "Bluesky credentials not configured: set BLUESKY_HANDLE "
                    "and BLUESKY_APP_PASSWORD"
                }
            ),
            400,
        )

    try:
        account = bluesky_account(handle, app_password)
    except Exception as exc:
        # The type only: the message of an atproto error can carry the request.
        logger.error("Bluesky sign-in test failed: %s", type(exc).__name__)
        reason, message = sign_in_failure(exc)
        return (
            jsonify({"error": message, "reason": reason, "handle": handle}),
            502,
        )

    return jsonify({"status": "ok", **account})
