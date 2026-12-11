from datetime import datetime, timezone
from api.db_constants import MONGO_GT, MONGO_IN
from api.db import fetch_from_couchdb, query_couchdb
from api.issue_fields import ARTICLE, ISSUE, MEMBERS


def _get_article_ids_from_issue(issue_id, _seen=None):
    """
    Recursively extract article IDs (article links) from an issue and its nested issues.

    None when the issue does not exist. An issue is read once: one that
    holds itself, directly or through another, does not recurse for ever.
    """
    seen = set() if _seen is None else _seen
    if not isinstance(issue_id, str) or not issue_id or issue_id in seen:
        return None
    seen.add(issue_id)

    issue = fetch_from_couchdb("issues", issue_id)
    if not isinstance(issue, dict):
        return None

    article_links = []
    for member in issue.get(MEMBERS) or []:
        if not isinstance(member, dict):
            continue
        if member.get("type") == ARTICLE:
            article_links.append(member.get("id"))
        elif member.get("type") == ISSUE:
            nested_links = _get_article_ids_from_issue(member.get("id"), seen)
            if nested_links:
                article_links.extend(nested_links)

    return list(set(article_links))


LOOKUPS_PER_ARTICLE = 3


def articles_of_issue(issue: dict, limit: int = 10) -> list[dict]:
    """The newest stored articles an Issue holds itself, in member order.

    A member of type ``article`` names the article by its link; a document's
    ``_id`` is a hash, so a query by ``_id`` finds nothing (#473). Members are
    appended over time and articles expire, so the links are walked from the
    newest until *limit* articles are found (#482), with at most
    ``LOOKUPS_PER_ARTICLE * limit`` lookups, so that an Issue with many
    expired members stays cheap. Each lookup is by equality so that the index
    on ``link`` answers it (``$in`` is filtered in memory). A link that
    several feeds carry is stored once per feed; the first document is taken.
    The articles of nested Issues are not included.
    """
    if limit <= 0:
        return []
    links = [
        member.get("id")
        for member in issue.get(MEMBERS) or []
        if isinstance(member, dict) and member.get("type") == ARTICLE
    ]

    newest_first: list[dict] = []
    asked: set[str] = set()
    for link in reversed(links):
        if not isinstance(link, str) or not link or link in asked:
            continue
        if len(asked) == LOOKUPS_PER_ARTICLE * limit:
            break
        asked.add(link)
        found = query_couchdb("articles", {"link": link}, limit=1)
        if found:
            newest_first.append(found[0])
            if len(newest_first) == limit:
                break
    return newest_first[::-1]


def build_article_selector(since=None, feed_id=None, issue_id=None):
    """Build selector for efficient DB querying of articles."""
    selector = {"published": {MONGO_GT: None}}

    if since:
        try:
            since_dt = datetime.fromisoformat(since.replace("Z", "+00:00"))
            if since_dt.tzinfo is None:
                since_dt = since_dt.replace(tzinfo=timezone.utc)
            selector["published"] = {MONGO_GT: since_dt.isoformat()}
        except (ValueError, AttributeError):
            pass

    article_ids = []
    if issue_id:
        found_ids = _get_article_ids_from_issue(issue_id)
        if found_ids is None:
            return {"_id": {"$eq": "no_match"}}
        article_ids = found_ids

    if article_ids:
        # Note: 'id' of a member is actually the article 'link' in our current article schema
        # but articles are stored with URL-based IDs. Let's ensure consistency.
        selector["link"] = {MONGO_IN: list(set(article_ids))}
    elif issue_id:
        return {"_id": {"$eq": "no_match"}}

    if feed_id:
        selector["feed_id"] = feed_id

    return selector


def paginate_results(results, limit, skip):
    """Handle has_more logic and calculate total count."""
    has_more = False
    if len(results) > limit:
        has_more = True
        results = results[:limit]

    # Total count is not available efficiently with Mango queries
    total_count = len(results) + skip + (1 if has_more else 0)

    return results, has_more, total_count
