import logging
import json
import redis.exceptions
from api.db import query_couchdb, fetch_from_couchdb, query_view_keys
from api.db_constants import (
    EVENT_GROUP_ORIGIN,
    ISSUE_MEMBERS_DESIGN_DOC,
    ISSUE_MEMBERS_VIEW,
    MONGO_ELEM_MATCH,
    MONGO_IN,
)
from api.extensions import get_redis_client
from api.issue_fields import ARTICLE

logger = logging.getLogger(__name__)

# Cache TTL for enrichment data (5 minutes)
ENRICHMENT_CACHE_TTL = 300
ENRICHMENT_CACHE_KEY = "enrichment:feed_mappings"


def enrich_articles_with_issues(articles):
    """
    Enriches a list of articles with their associated issues.
    Expected article format: dictionary with 'link' and 'feed_url' fields.
    """
    if not articles:
        return articles

    article_links = [a.get("link") for a in articles if a.get("link")]
    if not article_links:
        return articles

    article_issue_map = _article_issue_map_from_index(article_links)
    if article_issue_map is None:
        # No index to ask (a database start-up has not reached, or a failed
        # request): read the Issues, as before the index.
        issues = _fetch_issues_of(article_links)
        article_issue_map = _build_article_issue_map(
            issues, _fetch_parent_issues(issues)
        )
    feed_title_map, feed_favicon_map = _feed_mappings()

    _apply_enrichment(
        articles,
        article_issue_map,
        feed_title_map,
        feed_favicon_map,
    )

    return articles


def _get_cached_feed_mappings():
    """
    Get cached feed title and favicon mappings.

    Returns:
        Tuple of (feed_title_map, feed_favicon_map), or (None, None) when
        nothing is cached or there is no Redis: a cache, never a reason to fail
    """
    try:
        redis_client = get_redis_client()
        if redis_client is None:
            return None, None
        cached = redis_client.get(ENRICHMENT_CACHE_KEY)

        if cached:
            data = json.loads(cached)
            return data.get("titles", {}), data.get("favicons", {})
    except (redis.exceptions.RedisError, json.JSONDecodeError) as e:
        logger.warning(f"Failed to get cached feed mappings: {e}")

    return None, None


def _cache_feed_mappings(feed_title_map, feed_favicon_map):
    """Cache feed mappings in Redis."""
    try:
        redis_client = get_redis_client()
        if redis_client is None:
            return
        data = {"titles": feed_title_map, "favicons": feed_favicon_map}
        redis_client.setex(ENRICHMENT_CACHE_KEY, ENRICHMENT_CACHE_TTL, json.dumps(data))
    except redis.exceptions.RedisError as e:
        logger.warning(f"Failed to cache feed mappings: {e}")


def invalidate_feed_mappings_cache():
    """Invalidate the feed mappings cache. Call when feeds are modified."""
    try:
        redis_client = get_redis_client()
        if redis_client is None:
            return
        redis_client.delete(ENRICHMENT_CACHE_KEY)
        logger.info("Invalidated feed mappings cache")
    except redis.exceptions.RedisError as e:
        logger.warning(f"Failed to invalidate feed mappings cache: {e}")


def _member_rows(member_type, member_ids):
    """Rows of the members view: the Issues that hold these articles or Issues."""
    return query_view_keys(
        "issues",
        ISSUE_MEMBERS_DESIGN_DOC,
        ISSUE_MEMBERS_VIEW,
        [[member_type, member_id] for member_id in member_ids],
    )


def issues_holding(issue_id):
    """The Issues that have this one as a member: the Trends of an Event.

    Read from the members view; empty when the view cannot answer, for this
    is said beside the Issue and is no reason to fail its read.
    """
    rows = _member_rows("issue", [issue_id])
    held_by = []
    for row in rows or []:
        summary = _summary_of_row(row)
        if summary["title"] and all(e["id"] != summary["id"] for e in held_by):
            held_by.append(
                {key: summary[key] for key in ("id", "title", "kind", "origin")}
            )
    return held_by


def _summary_of_row(row):
    value = row.get("value") or {}
    return {
        "id": row.get("id"),
        "title": value.get("title"),
        "kind": value.get("kind"),
        "status": value.get("status"),
        "origin": value.get("origin"),
        "sources": value.get("sources"),
        "languages": value.get("languages"),
    }


def _article_issue_map_from_index(article_links):
    """Article link -> the Issues that hold it, read from the members view.

    The Issues that hold the article itself, then the ones that hold one of
    those (the trends of events, one level up), each once and only if it
    has a name. None when the view cannot answer.
    """
    rows = _member_rows(ARTICLE, article_links)
    if rows is None:
        return None

    article_issue_map = {}
    links_by_issue = {}
    for row in rows:
        link, summary = row["key"][1], _summary_of_row(row)
        links_by_issue.setdefault(summary["id"], []).append(link)
        if summary["title"]:
            _add_issue_once(article_issue_map, link, summary)

    parent_rows = _member_rows("issue", sorted(links_by_issue))
    if parent_rows is None:
        return None
    for row in parent_rows:
        summary = _summary_of_row(row)
        if not summary["title"]:
            continue
        for link in links_by_issue.get(row["key"][1], []):
            _add_issue_once(article_issue_map, link, summary)
    return article_issue_map


def _fetch_issues_of(article_links):
    """The Issues with one of these article links among their members.

    CouchDB reads every Issue to answer this; used when the members view
    cannot be asked.
    """
    if not article_links:
        return []
    return query_couchdb(
        "issues",
        selector={"members": {MONGO_ELEM_MATCH: {"id": {MONGO_IN: article_links}}}},
        limit=1000,
    )


def _feed_mappings():
    """Feed url -> title and favicon, from the cache or the database."""
    feed_title_map, feed_favicon_map = _get_cached_feed_mappings()

    if feed_title_map is None or feed_favicon_map is None:
        # Cache miss - fetch from database
        feeds = fetch_from_couchdb("feeds")
        if feeds is None:
            # CouchDB did not answer: articles go out without feed titles
            # this once, and the empty answer is not cached.
            return {}, {}
        feed_title_map = {
            feed.get("url"): feed.get("title") for feed in feeds if feed.get("url")
        }
        feed_favicon_map = {
            feed.get("url"): feed.get("favicon_url")
            for feed in feeds
            if feed.get("url")
        }

        # Cache for next time
        _cache_feed_mappings(feed_title_map, feed_favicon_map)

    return feed_title_map, feed_favicon_map


def _fetch_parent_issues(issues):
    """Issues that have one of ``issues`` as a member: the trends of events.

    A trend usually holds events, not articles, so it is found through the
    events its articles belong to. One level up is resolved.
    """
    issue_ids = [issue["_id"] for issue in issues if issue.get("_id")]
    if not issue_ids:
        return []
    return query_couchdb(
        "issues",
        selector={
            "members": {
                MONGO_ELEM_MATCH: {"type": "issue", "id": {MONGO_IN: issue_ids}}
            }
        },
        limit=1000,
    )


def _issue_summary(issue):
    return {
        "id": issue.get("_id"),
        "title": issue.get("title"),
        "kind": issue.get("kind"),
        "status": issue.get("status"),
        "origin": issue.get("origin"),
        "sources": source_count(issue),
        "languages": language_count(issue),
    }


def language_count(issue):
    """In how many languages an Event of the grouping is reported (#469).

    The same count as the members view makes: the distinct codes of
    ``event.languages``, None for an Issue somebody made and for an Event
    stored before the grouping kept the list.
    """
    if issue.get("origin") != EVENT_GROUP_ORIGIN:
        return None
    event = issue.get("event")
    if not isinstance(event, dict) or not isinstance(event.get("languages"), list):
        return None
    return len({code for code in event["languages"] if isinstance(code, str) and code})


def source_count(issue):
    """How many publishers report an Event of the grouping; None for others.

    The same count as the members view makes (``ISSUE_MEMBERS_VIEWS``): only
    for an Issue marked as made by the grouping, and an empty publisher, as
    in the grouping, is not one.
    """
    if issue.get("origin") != EVENT_GROUP_ORIGIN:
        return None
    event = issue.get("event")
    if not isinstance(event, dict) or not isinstance(event.get("articles"), list):
        return None
    return len(
        {
            article["publisher"]
            for article in event["articles"]
            if isinstance(article, dict)
            and isinstance(article.get("publisher"), str)
            and article["publisher"]
        }
    )


def _article_links_by_issue(issues):
    """Issue id -> the article links among its members."""
    links_by_issue = {}
    for issue in issues:
        links = [
            member["id"]
            for member in issue.get("members", [])
            if member.get("type") == ARTICLE and member.get("id")
        ]
        if links:
            links_by_issue[issue.get("_id")] = links
    return links_by_issue


def _add_issue_once(article_issue_map, link, summary):
    linked = article_issue_map.setdefault(link, [])
    if all(entry["id"] != summary["id"] for entry in linked):
        linked.append(summary)


def _add_parent_issues(article_issue_map, issues, parent_issues):
    """Attach each parent issue to the articles of the issues it holds."""
    links_by_issue = _article_links_by_issue(issues)
    for parent in parent_issues:
        if not parent.get("title"):
            continue
        summary = _issue_summary(parent)
        held_ids = [
            member.get("id")
            for member in parent.get("members", [])
            if member.get("type") == "issue"
        ]
        for held_id in held_ids:
            for link in links_by_issue.get(held_id, []):
                _add_issue_once(article_issue_map, link, summary)


def _build_article_issue_map(issues, parent_issues=()):
    """Builds article link to issue titles and IDs mapping.

    ``parent_issues`` are issues that hold some of ``issues`` as members;
    they are attached to the articles of those issues.
    """
    article_issue_map = {}

    for issue in issues:
        issue_title = issue.get("title")
        if not issue_title:
            continue

        for member in issue.get("members", []):
            if member.get("type") == ARTICLE:
                link = member.get("id")
                if link:
                    # Map link -> issue summary info
                    article_issue_map.setdefault(link, []).append(_issue_summary(issue))

    _add_parent_issues(article_issue_map, issues, parent_issues)
    return article_issue_map


def _apply_enrichment(
    articles,
    article_issue_map,
    feed_title_map,
    feed_favicon_map,
):
    """Applies the enrichment data to the articles list in-place."""
    for article in articles:
        _enrich_article_feed(article, feed_title_map, feed_favicon_map)
        _enrich_article_issues(article, article_issue_map)


def _enrich_article_feed(article, feed_title_map, feed_favicon_map):
    """Enriches a single article with feed-specific info."""
    feed_url = article.get("feed_url")
    if feed_url:
        article["feed_title"] = feed_title_map.get(feed_url)
        favicon = feed_favicon_map.get(feed_url)
        if favicon:
            article["feed_favicon"] = favicon


def _enrich_article_issues(article, article_issue_map):
    """Enriches a single article with associated issues."""
    article_link = article.get("link")
    if article_link and article_link in article_issue_map:
        article["issues"] = article_issue_map[article_link]


def enrich_issues_with_constituents(issues, recursive=True, _seen=None):
    """
    Enriches a list of issues with their full member objects (articles or nested issues).

    A nested issue is expanded once: issues that hold each other, or one
    that holds itself, would otherwise be followed without end.
    """
    if not issues:
        return issues

    seen = set() if _seen is None else _seen
    seen.update(issue.get("_id") for issue in issues)

    for issue in issues:
        members = issue.get("members") or []
        enriched_members = []
        for member in members:
            doc = _fetch_member_doc(member, recursive, seen)
            if doc:
                enriched_members.append(doc)

        issue["enriched_members"] = enriched_members
    return issues


def _fetch_member_doc(member, recursive, seen):
    """Helper to fetch a single member document from CouchDB."""
    if not isinstance(member, dict):
        return None
    m_type = member.get("type")
    m_id = member.get("id")
    if not m_id:
        return None

    try:
        if m_type == ARTICLE:
            return fetch_from_couchdb("articles", m_id)
        elif m_type == "issue":
            doc = fetch_from_couchdb("issues", m_id)
            if doc and recursive and m_id not in seen:
                enrich_issues_with_constituents([doc], recursive=True, _seen=seen)
            return doc
    except Exception as e:
        logger.warning(f"Could not fetch member {m_id} of type {m_type}: {e}")

    return None
