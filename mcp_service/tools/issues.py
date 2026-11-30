from datetime import datetime, timezone
from typing import Optional

from ..core import mcp, auth_required, resolve_userspace, validate_userspace
from ..db import store_doc, db_request, get_doc, update_doc, delete_doc
from api.db_constants import without_automatic_events
from api.issue_fields import (
    CLOSED_AT,
    CREATED_AT,
    ISSUE,
    KIND,
    KIND_EVENT,
    KIND_TREND,
    KINDS,
    MEMBERS,
    OLD_STATUSES,
    STATUS_ACTIVE,
    STATUS_CLOSED,
    TITLE,
    article_member,
    kind_of,
    new_issue,
    rename_issue,
    renamed_members,
)
from .userspace import build_userspace_selector, extract_userspace, with_userspace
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
    """The Issue with the new field names, even if stored with the old (#408).

    During an update a pod of the previous release may write an Issue that
    the scheduler has not renamed yet. Read as it is, its members would be
    missing, so an update would start from none, and its status "eternal"
    would not count as closed. ``update_doc`` merges into the stored
    document, so old names left there are renamed by the next start.
    """
    doc = get_doc("issues", issue_id)
    return (rename_issue(doc) or doc) if doc else doc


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


# --- Internal Logic (No Auth Decorators) ---


def _create_issue_internal(
    title: str,
    description: str,
    members: list[dict],
    userspace: str = "",
    kind: str = KIND_EVENT,
    public: bool = False,
) -> dict:
    userspace = resolve_userspace(userspace)
    valid, err = validate_userspace(userspace)
    if not valid:
        return validation_error(f"Invalid userspace: {err}").to_dict()

    if kind not in KINDS:
        return validation_error(INVALID_KIND).to_dict()

    members = renamed_members(members or [])
    issue_doc = new_issue(title, description, members, kind)
    issue_doc["public"] = public
    with_userspace(issue_doc, userspace)

    try:
        doc_id = store_doc("issues", issue_doc)
        return success(
            data={
                "issue_id": doc_id,
                TITLE: title,
                KIND: kind,
                "members_count": len(members),
                CREATED_AT: issue_doc[CREATED_AT],
                "userspace": userspace,
            },
            message=f"Issue '{title}' created ({kind}, {len(members)} members)",
        ).to_dict()
    except Exception as e:
        return internal_error(message=f"Error creating issue: {str(e)}").to_dict()


def _update_issue_internal(
    issue_id: str,
    userspace: str = "",
    kind: Optional[str] = None,
    description: Optional[str] = None,
    add_members: Optional[list[dict]] = None,
) -> dict:
    userspace = resolve_userspace(userspace)
    valid, err = validate_userspace(userspace)
    if not valid:
        return validation_error(f"Invalid userspace: {err}").to_dict()

    existing = _get_issue(issue_id)
    if not existing or extract_userspace(existing) != userspace:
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
        for member in renamed_members(add_members):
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

    ok, msg = update_doc("issues", issue_id, updates)
    if not ok:
        return _conflict_or_error(msg, "updating")
    return success(
        data={
            "issue_id": issue_id,
            "updated_fields": updated_fields,
            KIND: updates.get(KIND, existing.get(KIND)),
            "members_count": _members_count({**existing, **updates}),
        },
        message=f"Issue {issue_id} updated: {', '.join(updated_fields)}",
    ).to_dict()


def _close_issue_internal(issue_id: str, userspace: str = "") -> dict:
    userspace = resolve_userspace(userspace)
    valid, err = validate_userspace(userspace)
    if not valid:
        return validation_error(f"Invalid userspace: {err}").to_dict()

    existing = _get_issue(issue_id)
    if not existing or extract_userspace(existing) != userspace:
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
    ok, msg = update_doc(
        "issues", issue_id, {"status": STATUS_CLOSED, CLOSED_AT: closed_at}
    )
    if not ok:
        return _conflict_or_error(msg, "closing")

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
    userspace: str = "",
    kind: Optional[str] = None,
    status: Optional[str] = None,
    include_automatic: bool = False,
) -> dict:
    userspace = resolve_userspace(userspace)
    valid, err = validate_userspace(userspace)
    if not valid:
        return validation_error(f"Invalid userspace: {err}").to_dict()

    # The values of the previous release are read the same (#408).
    kind = (kind_of(kind) or kind) if kind else None
    status = OLD_STATUSES.get(status, status) if status else None

    selector = {"type": "issue", **build_userspace_selector(userspace)}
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
            for doc in (rename_issue(d) or d for d in res.json().get("docs", []))
        ]

        filters_desc = [f"{k}={v}" for k, v in ((KIND, kind), ("status", status)) if v]
        filter_str = f" ({', '.join(filters_desc)})" if filters_desc else ""
        return success(
            data={
                "issues": issues,
                "count": len(issues),
                "userspace": userspace,
                "filters": {KIND: kind, "status": status},
            },
            message=f"Found {len(issues)} issue(s) in userspace{filter_str}",
        ).to_dict()

    except Exception as e:
        return internal_error(
            message=f"Unexpected error listing issues: {str(e)}"
        ).to_dict()


def _read_issue_internal(issue_id: str, userspace: str = "") -> dict:
    userspace = resolve_userspace(userspace)
    valid, err = validate_userspace(userspace)
    if not valid:
        return validation_error(f"Invalid userspace: {err}").to_dict()

    doc = _get_issue(issue_id)
    if not doc or extract_userspace(doc) != userspace:
        return not_found_error("issue", issue_id).to_dict()

    return success(
        data=doc,
        message=f"Retrieved issue '{doc.get(TITLE, issue_id)}'",
    ).to_dict()


def _delete_issue_internal(issue_id: str, userspace: str = "") -> dict:
    userspace = resolve_userspace(userspace)
    valid, err = validate_userspace(userspace)
    if not valid:
        return validation_error(f"Invalid userspace: {err}").to_dict()

    existing = _get_issue(issue_id)
    if not existing or extract_userspace(existing) != userspace:
        return not_found_error("issue", issue_id).to_dict()

    ok, msg = delete_doc("issues", issue_id)
    if ok:
        return success(
            data={"issue_id": issue_id, "userspace": userspace},
            message=f"Issue {issue_id} deleted successfully.",
        ).to_dict()
    else:
        return internal_error(message=f"Error deleting issue: {msg}").to_dict()


# --- Issues ---


@mcp.tool()
@auth_required
def create_issue(
    title: str,
    description: str,
    members: list[dict],
    userspace: str = "",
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
        userspace: GUID of the userspace (optional; defaults to the deployment's userspace)
        kind: "event", "trend", or "epic"
        public: Whether this issue is visible on the public Mythology page

    Returns:
        Standardized MCPResponse as dict with:
        - status: success/error
        - data: {issue_id, title, kind, members_count, created_at}
        - error_code: canonical code on error
        - retryable: bool indicating if operation can be retried
    """
    return _create_issue_internal(title, description, members, userspace, kind, public)


@mcp.tool()
@auth_required
def update_issue(
    issue_id: str,
    userspace: str = "",
    kind: Optional[str] = None,
    description: Optional[str] = None,
    add_members: Optional[list[dict]] = None,
) -> dict:
    """
    Update an existing Issue: its kind, its description, or add members.

    Args:
        issue_id: ID of the issue to update
        userspace: GUID of the userspace (optional; defaults to the deployment's userspace)
        kind: New kind if changing - "event", "trend", or "epic"
        description: New description if updating
        add_members: Members to add, as in create_issue; one already held is skipped

    Returns:
        Standardized MCPResponse as dict with:
        - status: success/error
        - data: {issue_id, updated_fields, kind, members_count}
        - error_code: canonical code on error
    """
    return _update_issue_internal(issue_id, userspace, kind, description, add_members)


@mcp.tool()
@auth_required
def close_issue(
    issue_id: str,
    userspace: str = "",
) -> dict:
    """
    Close an active Issue: the story has ended. Its status becomes "closed"
    and the time is kept in closed_at.

    Args:
        issue_id: ID of the issue to close
        userspace: GUID of the userspace (optional; defaults to the deployment's userspace)

    Returns:
        Standardized MCPResponse as dict with:
        - status: success/error
        - data: {issue_id, title, created_at, closed_at, lifespan_days}
        - error_code: canonical code on error
    """
    return _close_issue_internal(issue_id, userspace)


@mcp.tool()
@auth_required
def list_issues(
    userspace: str = "",
    kind: Optional[str] = None,
    status: Optional[str] = None,
    include_automatic: bool = False,
    longevity: Optional[str] = None,
) -> dict:
    """
    List the Issues of a userspace.

    Args:
        userspace: GUID of the userspace (optional; defaults to the deployment's userspace)
        kind: Filter by kind - "event", "trend", or "epic"
        status: Filter by status - "active" or "closed"
        include_automatic: Also list the Events that the event grouping made
            from articles on one event (tens a day); left out by default
        longevity: The previous name of ``kind`` ("transient", "temporal",
            "epic"); read as kind, and removed in a later release

    Returns:
        Standardized MCPResponse as dict with:
        - status: success/error
        - data: {issues: [{id, title, kind, status, members_count}], count: int}
    """
    return _list_issues_internal(
        userspace, kind or longevity, status, include_automatic
    )


@mcp.tool()
@auth_required
def read_issue(issue_id: str, userspace: str = "") -> dict:
    """
    Read the full details of a specific Issue: all its members, metadata,
    and lifecycle info.

    Args:
        issue_id: ID of the issue to read
        userspace: GUID of the userspace (optional; defaults to the deployment's userspace)

    Returns:
        Standardized MCPResponse as dict with:
        - status: success/error
        - data: Complete issue document with all fields
    """
    return _read_issue_internal(issue_id, userspace)


@mcp.tool()
@auth_required
def delete_issue(issue_id: str, userspace: str = "") -> dict:
    """Irreversibly remove an issue record."""
    return _delete_issue_internal(issue_id, userspace)


# --- The tools of the previous release (#408), for one release ---


@mcp.tool()
@auth_required
def forge_issue(
    logos: str,
    description: str,
    premises: list[dict],
    userspace: str = "",
    longevity: str = "transient",
    public: bool = False,
) -> dict:
    """
    Deprecated: use create_issue. Takes the previous names: logos (title),
    premises (members), longevity "transient"/"temporal"/"epic" (kind).
    """
    kind = kind_of(longevity)
    if kind is None:
        return validation_error(
            "Invalid longevity. Use transient, temporal, or epic."
        ).to_dict()
    return _create_issue_internal(logos, description, premises, userspace, kind, public)


@mcp.tool()
@auth_required
def measure_issue(
    issue_id: str,
    userspace: str = "",
    longevity: Optional[str] = None,
    description: Optional[str] = None,
    add_premises: Optional[list[dict]] = None,
) -> dict:
    """
    Deprecated: use update_issue. Takes the previous names: longevity
    (kind) and add_premises (add_members).
    """
    kind = None
    if longevity:
        kind = kind_of(longevity)
        if kind is None:
            return validation_error(
                "Invalid longevity. Use transient, temporal, or epic."
            ).to_dict()
    return _update_issue_internal(issue_id, userspace, kind, description, add_premises)


@mcp.tool()
@auth_required
def seal_issue(issue_id: str, userspace: str = "") -> dict:
    """Deprecated: use close_issue."""
    return _close_issue_internal(issue_id, userspace)


# --- Events and Trends ---


@mcp.tool()
@auth_required
def add_event(
    name: str,
    description: str,
    article_links: list[str],
    userspace: str = "",
) -> dict:
    """
    Create a new Event from articles, by their links.
    """
    members = [article_member(link) for link in article_links]
    return _create_issue_internal(name, description, members, userspace, KIND_EVENT)


@mcp.tool()
@auth_required
def list_events(userspace: str = "", include_automatic: bool = False) -> dict:
    """
    List the Events (issues of kind "event").

    The Events that the event grouping made are left out unless
    include_automatic is true.
    """
    return _list_issues_internal(
        userspace, kind=KIND_EVENT, include_automatic=include_automatic
    )


@mcp.tool()
@auth_required
def read_event(event_id: str, userspace: str = "") -> dict:
    """
    (Alias for read_issue) Get details of a specific event.
    """
    return _read_issue_internal(event_id, userspace)


@mcp.tool()
@auth_required
def get_event(event_id: str, userspace: str = "") -> dict:
    """
    (Alias for read_issue) Returns the event document as a dictionary.
    """
    return _read_issue_internal(event_id, userspace)


@mcp.tool()
@auth_required
def update_event(
    event_id: str,
    userspace: str = "",
    name: str = None,
    description: str = None,
    article_links: list[str] = None,
) -> dict:
    """
    (Alias for update_issue) Update an existing event.
    """
    add_members = None
    if article_links:
        add_members = [article_member(link) for link in article_links]

    return _update_issue_internal(
        event_id, userspace, description=description, add_members=add_members
    )


@mcp.tool()
@auth_required
def delete_event(event_id: str, userspace: str = "") -> dict:
    """
    (Alias for delete_issue) Delete an event.
    """
    return _delete_issue_internal(event_id, userspace)


@mcp.tool()
@auth_required
def add_trend(
    name: str,
    description: str,
    event_ids: list[str],
    userspace: str = "",
) -> dict:
    """
    Create a new Trend from Events, by their ids.
    """
    members = [{"type": ISSUE, "id": eid} for eid in event_ids]
    return _create_issue_internal(name, description, members, userspace, KIND_TREND)


@mcp.tool()
@auth_required
def list_trends(userspace: str = "") -> dict:
    """
    List the Trends (issues of kind "trend").
    """
    return _list_issues_internal(userspace, kind=KIND_TREND)


@mcp.tool()
@auth_required
def read_trend(trend_id: str, userspace: str = "") -> dict:
    """
    (Alias for read_issue) Get details of a specific trend.
    """
    return _read_issue_internal(trend_id, userspace)


@mcp.tool()
@auth_required
def get_trend(trend_id: str, userspace: str = "") -> dict:
    """
    (Alias for read_issue) Returns the trend document as a dictionary.
    """
    return _read_issue_internal(trend_id, userspace)


@mcp.tool()
@auth_required
def update_trend(
    trend_id: str,
    userspace: str = "",
    name: str = None,
    description: str = None,
    event_ids: list[str] = None,
) -> dict:
    """
    (Alias for update_issue) Update an existing trend.
    """
    add_members = None
    if event_ids:
        add_members = [{"type": ISSUE, "id": eid} for eid in event_ids]

    return _update_issue_internal(
        trend_id, userspace, description=description, add_members=add_members
    )


@mcp.tool()
@auth_required
def delete_trend(trend_id: str, userspace: str = "") -> dict:
    """
    (Alias for delete_issue) Delete a trend.
    """
    return _delete_issue_internal(trend_id, userspace)
