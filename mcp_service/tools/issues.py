from datetime import datetime, timezone
from typing import Optional

from ..caller import current_caller
from ..core import mcp
from ..db import store_doc, db_request, get_doc, update_doc, delete_doc
from api import history
from api.db_constants import without_automatic_events
from api.issue_fields import (
    CLOSED_AT,
    CREATED_AT,
    KIND,
    ARTICLE,
    ISSUE,
    KIND_EVENT,
    KINDS,
    MEMBERS,
    STATUS_ACTIVE,
    STATUS_CLOSED,
    TITLE,
    new_issue,
    recorded_change,
)
from ..responses import (
    success,
    error,
    validation_error,
    not_found_error,
    transient_error,
    internal_error,
    MCPErrorCode,
    NextAction,
)

INVALID_KIND = "Invalid kind. Use event, trend, or epic."


def _get_issue(issue_id: str) -> Optional[dict]:
    return get_doc("issues", issue_id)


def _invalid_member(members: list) -> Optional[str]:
    """Why a member cannot be stored, or None if all can.

    A member is ``{"type": "article", "id": <link>}`` or ``{"type": "issue",
    "id": <issue id>}``. Since 1.0 no reader translates another type, so one
    would be stored but not seen as held (#408).
    """
    for member in members:
        if not isinstance(member, dict) or member.get("type") not in (ARTICLE, ISSUE):
            return (
                f"Invalid member {member!r}: the type must be "
                f"'{ARTICLE}' or '{ISSUE}'."
            )
        if not isinstance(member.get("id"), str) or not member["id"]:
            return f"Invalid member {member!r}: it needs an id."
    return None


def _members_count(doc: dict) -> int:
    members = doc.get(MEMBERS)
    return len(members) if isinstance(members, list) else 0


def _conflict_or_error(msg: str, what: str) -> dict:
    if "conflict" in msg.lower():
        return error(
            error_code=MCPErrorCode.CONFLICT_REVISION,
            message="Document was modified - refetch and retry",
            retryable=True,
            next_action=NextAction.RETRY,
            retry_after_ms=500,
        ).to_dict()
    return internal_error(message=f"Error {what} issue: {msg}").to_dict()


def _by() -> dict:
    """Who the History says made a tool call: the caller, if there is one."""
    caller = current_caller() or {}
    return {"source": "mcp", "user": caller.get("sub")}


# --- Internal Logic (No Auth Decorators) ---


def _create_issue_internal(
    title: str,
    description: str,
    members: list[dict],
    kind: str = KIND_EVENT,
    public: bool = False,
) -> dict:
    if kind not in KINDS:
        return validation_error(INVALID_KIND).to_dict()

    members = list(members or [])
    invalid = _invalid_member(members)
    if invalid:
        return validation_error(invalid).to_dict()
    issue_doc = new_issue(title, description, members, kind)
    issue_doc["public"] = public

    try:
        doc_id = store_doc("issues", issue_doc)
        # store_doc answers with a sentence instead when the id was taken.
        if doc_id == issue_doc.get("_id"):
            history.record_issue_write(None, issue_doc, _by())
        return success(
            data={
                "issue_id": doc_id,
                TITLE: title,
                KIND: kind,
                "members_count": len(members),
                CREATED_AT: issue_doc[CREATED_AT],
            },
            message=f"Issue '{title}' created ({kind}, {len(members)} members)",
        ).to_dict()
    except Exception as e:
        return internal_error(message=f"Error creating issue: {str(e)}").to_dict()


def _update_issue_internal(
    issue_id: str,
    kind: Optional[str] = None,
    description: Optional[str] = None,
    add_members: Optional[list[dict]] = None,
) -> dict:
    invalid = _invalid_member(list(add_members or []))
    if invalid:
        return validation_error(invalid).to_dict()
    if any(m["type"] == ISSUE and m["id"] == issue_id for m in add_members or []):
        return validation_error("An issue cannot be a member of itself.").to_dict()

    existing = _get_issue(issue_id)
    if not existing:
        return not_found_error("issue", issue_id).to_dict()

    updates = {}
    updated_fields = []
    if kind:
        if kind not in KINDS:
            return validation_error(INVALID_KIND).to_dict()
        updates[KIND] = kind
        updated_fields.append(KIND)

    if description:
        updates["description"] = description
        updated_fields.append("description")

    if add_members:
        current = list(existing.get(MEMBERS) or [])
        existing_ids = {m.get("id") for m in current if isinstance(m, dict)}
        new_count = 0
        for member in add_members:
            if member.get("id") not in existing_ids:
                current.append(member)
                existing_ids.add(member.get("id"))
                new_count += 1
        updates[MEMBERS] = current
        if new_count > 0:
            updated_fields.append(f"members (+{new_count})")

    if not updates:
        return validation_error(
            "No updates specified - provide kind, description, or add_members"
        ).to_dict()

    written = recorded_change(existing, updates)
    ok, msg = update_doc("issues", issue_id, written)
    if not ok:
        return _conflict_or_error(msg, "updating")
    history.record_issue_write(existing, {**existing, **written}, _by())
    return success(
        data={
            "issue_id": issue_id,
            "updated_fields": updated_fields,
            KIND: updates.get(KIND, existing.get(KIND)),
            "members_count": _members_count({**existing, **updates}),
        },
        message=f"Issue {issue_id} updated: {', '.join(updated_fields)}",
    ).to_dict()


def _close_issue_internal(issue_id: str) -> dict:
    existing = _get_issue(issue_id)
    if not existing:
        return not_found_error("issue", issue_id).to_dict()

    if existing.get("status") == STATUS_CLOSED:
        # Already closed - not an error, just acknowledge
        return success(
            data={
                "issue_id": issue_id,
                TITLE: existing.get(TITLE),
                "status": STATUS_CLOSED,
                CLOSED_AT: existing.get(CLOSED_AT),
            },
            message=f"Issue '{issue_id}' was already closed",
        ).to_dict()

    closed_at = datetime.now(timezone.utc).isoformat()
    written = recorded_change(existing, {"status": STATUS_CLOSED, CLOSED_AT: closed_at})
    ok, msg = update_doc("issues", issue_id, written)
    if not ok:
        return _conflict_or_error(msg, "closing")
    history.record_issue_write(existing, {**existing, **written}, _by())

    created_at = existing.get(CREATED_AT)
    lifespan_days = None
    if created_at:
        try:
            created = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
            closed = datetime.fromisoformat(closed_at.replace("Z", "+00:00"))
            lifespan_days = (closed - created).days
        except (ValueError, AttributeError, TypeError):
            pass  # Invalid date format - lifespan_days remains None

    return success(
        data={
            "issue_id": issue_id,
            TITLE: existing.get(TITLE),
            CREATED_AT: created_at,
            CLOSED_AT: closed_at,
            "lifespan_days": lifespan_days,
            "status": STATUS_CLOSED,
        },
        message=f"Issue '{existing.get(TITLE) or issue_id}' closed",
    ).to_dict()


def _list_issues_internal(
    kind: Optional[str] = None,
    status: Optional[str] = None,
    include_automatic: bool = False,
) -> dict:
    selector = {"type": "issue"}
    if kind:
        selector[KIND] = kind
    if status:
        selector["status"] = status
    if not include_automatic:
        selector = without_automatic_events(selector)

    try:
        res = db_request(
            "POST", "issues", path="/_find", json_data={"selector": selector}
        )

        if res.status_code >= 500:
            return transient_error(
                message=f"Database error fetching issues: HTTP {res.status_code}",
                retry_after_ms=2000,
            ).to_dict()

        if res.status_code != 200:
            return internal_error(
                message=f"Error fetching issues: {res.text}"
            ).to_dict()

        issues = [
            {
                "id": doc["_id"],
                TITLE: doc.get(TITLE, "Unnamed"),
                "description": doc.get("description", ""),
                KIND: doc.get(KIND, KIND_EVENT),
                "status": doc.get("status", STATUS_ACTIVE),
                "members_count": _members_count(doc),
                CREATED_AT: doc.get(CREATED_AT),
                CLOSED_AT: doc.get(CLOSED_AT),
                "public": doc.get("public", False),
            }
            for doc in res.json().get("docs", [])
        ]

        filters_desc = [f"{k}={v}" for k, v in ((KIND, kind), ("status", status)) if v]
        filter_str = f" ({', '.join(filters_desc)})" if filters_desc else ""
        return success(
            data={
                "issues": issues,
                "count": len(issues),
                "filters": {KIND: kind, "status": status},
            },
            message=f"Found {len(issues)} issue(s){filter_str}",
        ).to_dict()

    except Exception as e:
        return internal_error(
            message=f"Unexpected error listing issues: {str(e)}"
        ).to_dict()


def _read_issue_internal(issue_id: str) -> dict:
    doc = _get_issue(issue_id)
    if not doc:
        return not_found_error("issue", issue_id).to_dict()

    return success(
        data=doc,
        message=f"Retrieved issue '{doc.get(TITLE, issue_id)}'",
    ).to_dict()


def _delete_issue_internal(issue_id: str) -> dict:
    existing = _get_issue(issue_id)
    if not existing:
        return not_found_error("issue", issue_id).to_dict()

    ok, msg = delete_doc("issues", issue_id)
    if ok:
        history.record_issue_deleted(existing, "deleted", _by())
        return success(
            data={"issue_id": issue_id},
            message=f"Issue {issue_id} deleted successfully.",
        ).to_dict()
    else:
        return internal_error(message=f"Error deleting issue: {msg}").to_dict()


# --- Issues ---


@mcp.tool()
def create_issue(
    title: str,
    description: str,
    members: list[dict],
    kind: str = KIND_EVENT,
    public: bool = False,
) -> dict:
    """
    Create a new Issue: an Event, a Trend or an Epic that the news is tracked under.

    Args:
        title: The title of the issue
        description: What this issue represents
        members: What the issue holds: {"type": "article", "id": <article link>}
            for an article, {"type": "issue", "id": <issue id>} for another issue
        kind: "event", "trend", or "epic"
        public: Whether this issue is visible on the public Mythology page

    Returns:
        Standardized MCPResponse as dict with:
        - status: success/error
        - data: {issue_id, title, kind, members_count, created_at}
        - error_code: canonical code on error
        - retryable: bool indicating if operation can be retried
    """
    return _create_issue_internal(title, description, members, kind, public)


@mcp.tool()
def update_issue(
    issue_id: str,
    kind: Optional[str] = None,
    description: Optional[str] = None,
    add_members: Optional[list[dict]] = None,
) -> dict:
    """
    Update an existing Issue: its kind, its description, or add members.

    Args:
        issue_id: ID of the issue to update
        kind: New kind if changing - "event", "trend", or "epic"
        description: New description if updating
        add_members: Members to add, as in create_issue; one already held is skipped

    Returns:
        Standardized MCPResponse as dict with:
        - status: success/error
        - data: {issue_id, updated_fields, kind, members_count}
        - error_code: canonical code on error
    """
    return _update_issue_internal(issue_id, kind, description, add_members)


@mcp.tool()
def close_issue(
    issue_id: str,
) -> dict:
    """
    Close an active Issue: the story has ended. Its status becomes "closed"
    and the time is kept in closed_at.

    Args:
        issue_id: ID of the issue to close

    Returns:
        Standardized MCPResponse as dict with:
        - status: success/error
        - data: {issue_id, title, created_at, closed_at, lifespan_days}
        - error_code: canonical code on error
    """
    return _close_issue_internal(issue_id)


@mcp.tool()
def list_issues(
    kind: Optional[str] = None,
    status: Optional[str] = None,
    include_automatic: bool = False,
) -> dict:
    """
    List the Issues.

    Args:
        kind: Filter by kind - "event", "trend", or "epic"
        status: Filter by status - "active" or "closed"
        include_automatic: Also list the Events that the event grouping made
            from articles on one event (tens a day) and the Trends that
            link them; left out by default

    Returns:
        Standardized MCPResponse as dict with:
        - status: success/error
        - data: {issues: [{id, title, kind, status, members_count}], count: int}
    """
    return _list_issues_internal(kind, status, include_automatic)


@mcp.tool()
def read_issue(issue_id: str) -> dict:
    """
    Read the full details of a specific Issue: all its members, metadata,
    and lifecycle info.

    Args:
        issue_id: ID of the issue to read

    Returns:
        Standardized MCPResponse as dict with:
        - status: success/error
        - data: Complete issue document with all fields
    """
    return _read_issue_internal(issue_id)


@mcp.tool()
def delete_issue(issue_id: str) -> dict:
    """Irreversibly remove an issue record."""
    return _delete_issue_internal(issue_id)
