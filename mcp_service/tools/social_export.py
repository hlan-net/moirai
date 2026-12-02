"""
Social export MCP tool.

Allows agents to share Moirai Issues to Bluesky.
"""

import logging

from api.bluesky_ops import (
    bluesky_credentials,
    bluesky_uri_to_url,
    generate_bluesky_post_text,
    post_to_bluesky,
)
from api.db import fetch_from_couchdb, query_couchdb, update_couchdb_doc_safe
from api.llm.catalog import PURPOSE_SOCIAL_EXPORT
from api.userspace_ops import resolve_llm_config
from mcp_service.core import mcp

from ..responses import (
    success,
    validation_error,
    not_found_error,
    transient_error,
)

logger = logging.getLogger(__name__)


@mcp.tool()
def publish_to_bluesky(issue_id: str) -> dict:
    """Share a Moirai Issue to Bluesky.

    Fetches the issue and its linked articles, generates a post via the
    social export model (<=300 chars), posts it with the deployment's account
    (BLUESKY_HANDLE, BLUESKY_APP_PASSWORD), submits it via atproto, and records the
    post URI on the issue document.

    Returns:
        Standardized MCPResponse as dict.
    """
    issue = fetch_from_couchdb("issues", issue_id)
    if not issue:
        return not_found_error("issue", issue_id).to_dict()

    bluesky_handle, bluesky_app_password = bluesky_credentials()
    if not bluesky_handle or not bluesky_app_password:
        return validation_error(
            "Bluesky credentials not configured (BLUESKY_HANDLE, BLUESKY_APP_PASSWORD)."
        ).to_dict()

    # Fetch linked articles in a single bulk query
    members = issue.get("members") or []
    article_ids = [
        m.get("id") if isinstance(m, dict) else m
        for m in members[:10]
        if (m.get("id") if isinstance(m, dict) else m)
    ]
    articles = (
        query_couchdb("articles", {"_id": {"$in": article_ids}}) if article_ids else []
    )

    llm_config = resolve_llm_config(PURPOSE_SOCIAL_EXPORT)
    post_text = generate_bluesky_post_text(issue, articles, llm_config)

    try:
        post_uri = post_to_bluesky(bluesky_handle, bluesky_app_password, post_text)
    except Exception as exc:
        logger.error("Bluesky post failed for issue %s: %s", issue_id, exc)
        return transient_error(
            message=f"Bluesky post failed: {exc}",
            retry_after_ms=5000,
        ).to_dict()

    # Store post URI on the issue document
    social_posts = issue.get("social_posts") or {}
    social_posts["bluesky"] = post_uri
    update_couchdb_doc_safe("issues", issue_id, {"social_posts": social_posts})

    post_url = bluesky_uri_to_url(post_uri, bluesky_handle) or post_uri
    return success(
        data={
            "post_url": post_url,
            "post_uri": post_uri,
            "issue_id": issue_id,
        },
        message=f"Shared to Bluesky: {post_url}",
    ).to_dict()
