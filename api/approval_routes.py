"""REST API for agent approval workflow.

Operators can list pending approval requests for destructive tool calls
and approve or deny them.  The approval gate in :class:`TracingMCPClient`
polls Redis for decisions.
"""

import logging

from flask import Blueprint, abort, jsonify

from api.auth import jwt_required
from api.extensions import get_redis_client

logger = logging.getLogger(__name__)

_APPROVAL_PENDING_PREFIX = "approval:pending:"
_APPROVAL_DECISION_PREFIX = "approval:decision:"
_APPROVAL_QUEUE_KEY = "approval:queue"
_APPROVAL_TTL = 600

approval_blueprint = Blueprint("approvals", __name__)


@approval_blueprint.route("/approvals/pending", methods=["GET"])
@jwt_required
def list_pending_approvals():
    """List pending approval requests."""
    redis_client = get_redis_client()
    if not redis_client:
        return jsonify([])

    queue_key = _APPROVAL_QUEUE_KEY
    try:
        request_ids = redis_client.lrange(queue_key, 0, 49)
    except Exception:
        logger.exception("Failed to read approval queue")
        return jsonify([])

    if not request_ids:
        return jsonify([])

    pending = [
        entry
        for rid in request_ids
        if (entry := _read_pending_request(redis_client, rid)) is not None
    ]
    return jsonify(pending)


def _read_pending_request(redis_client, rid) -> dict | None:
    """Read a single pending approval request from Redis, or return None."""
    if isinstance(rid, bytes):
        rid = rid.decode("utf-8")
    pending_key = f"{_APPROVAL_PENDING_PREFIX}{rid}"
    decision_key = f"{_APPROVAL_DECISION_PREFIX}{rid}"
    try:
        data = redis_client.hgetall(pending_key)
        if not data:
            return None
        if redis_client.exists(decision_key):
            return None
        return {
            (k.decode("utf-8") if isinstance(k, bytes) else k): (
                v.decode("utf-8") if isinstance(v, bytes) else v
            )
            for k, v in data.items()
        }
    except Exception:
        logger.exception("Failed to read approval request")
        return None


@approval_blueprint.route("/approvals/<request_id>/approve", methods=["POST"])
@jwt_required
def approve_request(request_id: str):
    """Approve a pending destructive action."""
    return _decide(request_id, "approved")


@approval_blueprint.route("/approvals/<request_id>/deny", methods=["POST"])
@jwt_required
def deny_request(request_id: str):
    """Deny a pending destructive action."""
    return _decide(request_id, "denied")


def _decide(request_id: str, decision: str):
    """Write an approval decision to Redis."""
    redis_client = get_redis_client()
    if not redis_client:
        abort(503, description="Redis unavailable")

    pending_key = f"{_APPROVAL_PENDING_PREFIX}{request_id}"
    try:
        data = redis_client.hgetall(pending_key)
    except Exception:
        logger.exception("Failed to read approval request")
        abort(500, description="Failed to read approval request")

    if not data:
        abort(404, description="Approval request not found or expired")

    decision_key = f"{_APPROVAL_DECISION_PREFIX}{request_id}"
    redis_client.set(decision_key, decision, ex=_APPROVAL_TTL)

    logger.info("Approval decision recorded")

    return jsonify({"request_id": request_id, "decision": decision})
