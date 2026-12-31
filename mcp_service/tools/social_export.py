"""
Social export MCP tool.

Lets an admin, or an agent inside the server, share a Moirai Issue to Bluesky
from the deployment's account (#475).
"""

import logging

from api.bluesky_ops import (
    BLUESKY_MAX_CHARS,
    bluesky_credentials,
    bluesky_uri_to_url,
    SHARE_CLAIM_FAILED_MESSAGE,
    SHARE_CLAIMED,
    SHARE_FAILED,
    SHARE_IN_PROGRESS,
    SHARE_IN_PROGRESS_MESSAGE,
    SHARE_MISSING,
    SHARE_SHARED,
    SHARE_UNFINISHED,
    SHARE_UNFINISHED_MESSAGE,
    ShareClaim,
    claim_issue_share,
    existing_bluesky_post,
    post_was_refused,
    record_issue_share,
    release_issue_share,
    renew_issue_share,
    post_to_bluesky,
    propose_issue_post_text,
)
from api.article_ops import articles_of_issue
from api.db import fetch_from_couchdb
from api.llm.catalog import PURPOSE_SOCIAL_EXPORT
from api.llm.catalog import resolve_llm_config
from mcp_service.core import admin_required, experimental_tool

from ..responses import (
    MCPErrorCode,
    NextAction,
    error,
    partial_success,
    success,
    validation_error,
    not_found_error,
)

logger = logging.getLogger(__name__)


# Why a share is refused, where no earlier post is to be named (#506).
_REFUSALS = {
    SHARE_IN_PROGRESS: SHARE_IN_PROGRESS_MESSAGE,
    SHARE_UNFINISHED: SHARE_UNFINISHED_MESSAGE,
    SHARE_FAILED: SHARE_CLAIM_FAILED_MESSAGE,
}


def _claim_refusal(claim: ShareClaim, issue_id: str, handle: str) -> dict:
    """The answer to a share that could not claim its Issue."""
    if claim.state == SHARE_MISSING:
        return not_found_error("issue", issue_id).to_dict()
    if claim.state != SHARE_SHARED:
        refusal = validation_error(_REFUSALS[claim.state])
        refusal.data = {"issue_id": issue_id, "reason": claim.state}
        return refusal.to_dict()
    # Once only (#494). Another post is a person's choice, made in the side
    # column with the text in view; this path posts unseen and offers none.
    posted = existing_bluesky_post(claim.issue or {}) or ""
    posted_url = bluesky_uri_to_url(posted, handle) or posted
    refusal = validation_error(
        f"This Issue was already shared to Bluesky: {posted_url}. "
        "It is not posted again."
    )
    refusal.data = {"post_url": posted_url, "post_uri": posted, "issue_id": issue_id}
    return refusal.to_dict()


@experimental_tool()
@admin_required
def publish_to_bluesky(issue_id: str) -> dict:
    """Post an Issue to Bluesky, in public, from the deployment's account. (Admin only)

    The model of the social export purpose writes the post (at most 300
    characters) from the Issue and the titles of its articles, and the post is
    sent at once: nobody reviews the text before it is public. The account is
    the deployment's one Bluesky account (BLUESKY_HANDLE, BLUESKY_APP_PASSWORD),
    not the caller's. The post's URI is recorded in the Issue's
    ``social_posts.bluesky``. The chat's model is not given this tool
    (``CHAT_WITHHELD_TOOLS`` in ``api/chat_routes.py``): a reader posts
    from the side column, where the text is seen first.

    An Issue is posted once: one whose ``social_posts.bluesky`` is set is
    refused, and nothing is written or posted (a person can post it again
    from the side column). So is one that another share
    is posting right now, and one whose earlier share did not finish (its
    post may be out; a person looks at the account). When the model fails or
    answers with nothing, nothing is posted either: the Issue's title and
    description are never published in place of the model's text.

    Args:
        issue_id: The ``_id`` of the Issue to share.

    Returns:
        Standardized MCPResponse as dict: the post's URL and URI on success; a
        validation error when the account is not configured, or when the Issue
        was already shared (the message names that post, and ``data`` carries
        its ``post_url`` and ``post_uri``); a non-retryable error when the
        model could not write the post or the post failed.
    """
    issue = fetch_from_couchdb("issues", issue_id)
    if not issue:
        return not_found_error("issue", issue_id).to_dict()

    bluesky_handle, bluesky_app_password = bluesky_credentials()
    if not bluesky_handle or not bluesky_app_password:
        return validation_error(
            "Bluesky credentials not configured (BLUESKY_HANDLE, BLUESKY_APP_PASSWORD)."
        ).to_dict()

    # One share at a time (#506): the Issue is claimed before the model is
    # asked. This path posts unseen, so it never takes over a share that
    # did not finish: its post may be out.
    claim = claim_issue_share(issue, take_over=False)
    if claim.state != SHARE_CLAIMED:
        return _claim_refusal(claim, issue_id, bluesky_handle)

    llm_config = resolve_llm_config(PURPOSE_SOCIAL_EXPORT)
    proposal = propose_issue_post_text(issue, articles_of_issue(issue), llm_config)
    if not proposal.generated:
        logger.error("The model could not write the post of issue %s", issue_id)
        release_issue_share(claim)
        # Not retryable by itself (#495), as a failed post (#486): the agent
        # runtime would repeat the call without a new approval. Nothing was
        # posted; the title and description are not published in its place.
        return error(
            MCPErrorCode.INTERNAL_ERROR,
            "The model could not write the post (it failed or answered with "
            "nothing). Nothing was posted.",
            retryable=False,
            next_action=NextAction.ESCALATE,
        ).to_dict()
    post_text = proposal.text[:BLUESKY_MAX_CHARS]

    # The model may have been slow: post only while the claim is ours.
    claim = renew_issue_share(claim)
    if claim.state != SHARE_CLAIMED:
        return _claim_refusal(claim, issue_id, bluesky_handle)

    try:
        post_uri = post_to_bluesky(bluesky_handle, bluesky_app_password, post_text)
    except Exception as exc:
        logger.error("Bluesky post failed for issue %s: %s", issue_id, exc)
        # The claim is given back only when Bluesky refused the request;
        # otherwise the post may be out and the claim keeps the Issue (#506).
        if post_was_refused(exc):
            release_issue_share(claim)
        # Not retryable: a post whose answer was lost may be public already,
        # and the agent runtime repeats a retryable call by itself, without a
        # new approval. A human looks at the account before anyone posts again.
        return error(
            MCPErrorCode.TRANSIENT_NETWORK,
            f"Bluesky post failed: {exc}. The post may still have been "
            "published; check the account before trying again.",
            retryable=False,
            next_action=NextAction.ESCALATE,
        ).to_dict()

    # The post is out: the record replaces the claim.
    recorded = record_issue_share(claim, post_uri)

    post_url = bluesky_uri_to_url(post_uri, bluesky_handle) or post_uri
    if not recorded:
        logger.error(
            "Issue %s was posted to Bluesky (%s) but not marked", issue_id, post_uri
        )
        return partial_success(
            data={"post_url": post_url, "post_uri": post_uri, "issue_id": issue_id},
            message=(
                f"Shared to Bluesky: {post_url}, but the Issue could not be "
                "updated to record it. Do not post it again."
            ),
            next_action=NextAction.ESCALATE,
        ).to_dict()
    return success(
        data={
            "post_url": post_url,
            "post_uri": post_uri,
            "issue_id": issue_id,
        },
        message=f"Shared to Bluesky: {post_url}",
    ).to_dict()
