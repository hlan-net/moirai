"""
Social export MCP tool.

Lets an admin, or an agent inside the server, share a Moirai Issue to Bluesky
from the deployment's account (#475).
"""

import logging

from api.bluesky_ops import (
    bluesky_credentials,
    bluesky_uri_to_url,
    generate_bluesky_post_text,
    post_to_bluesky,
)
from api.article_ops import articles_of_issue
from api.db import fetch_from_couchdb, update_couchdb_doc_safe
from api.llm.catalog import PURPOSE_SOCIAL_EXPORT
from api.llm.catalog import resolve_llm_config
from mcp_service.core import admin_required, experimental_tool

from ..responses import (
    success,
    validation_error,
    not_found_error,
    transient_error,
)

logger = logging.getLogger(__name__)


@experimental_tool()
@admin_required
def publish_to_bluesky(issue_id: str) -> dict:
    """Post an Issue to Bluesky, in public, from the deployment's account. (Admin only)

    The model of the social export purpose writes the post (at most 300
    characters) from the Issue and the titles of its articles, and the post is
    sent at once: nobody reviews the text before it is public. The account is
    the deployment's one Bluesky account (BLUESKY_HANDLE, BLUESKY_APP_PASSWORD),
    not the caller's. The post's URI is recorded in the Issue's
    ``social_posts.bluesky``.

    Args:
        issue_id: The ``_id`` of the Issue to share.

    Returns:
        Standardized MCPResponse as dict: the post's URL and URI on success; a
        validation error when the account is not configured.
    """
    issue = fetch_from_couchdb("issues", issue_id)
    if not issue:
        return not_found_error("issue", issue_id).to_dict()

    bluesky_handle, bluesky_app_password = bluesky_credentials()
    if not bluesky_handle or not bluesky_app_password:
        return validation_error(
            "Bluesky credentials not configured (BLUESKY_HANDLE, BLUESKY_APP_PASSWORD)."
        ).to_dict()

    llm_config = resolve_llm_config(PURPOSE_SOCIAL_EXPORT)
    post_text = generate_bluesky_post_text(issue, articles_of_issue(issue), llm_config)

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
