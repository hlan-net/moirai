from mcp_service.core import mcp
from api import history
from api.db import (
    fetch_from_couchdb,
    update_couchdb_doc,
    query_couchdb,
    delete_from_couchdb,
)
from typing import Literal

from ..caller import current_caller

from ..responses import (
    success,
    not_found_error,
    internal_error,
    partial_success,
)

# Database names
ISSUES_DB = "issues"


def _by() -> dict:
    """Who the History says made a tool call: the caller, if there is one."""
    caller = current_caller() or {}
    return {"source": "mcp", "user": caller.get("sub")}


@mcp.tool(
    name="mark_entity_stale",
    description="Marks an issue (resonance) as stale or not stale. Maps event/trend to the kind of the issue.",
)
def mark_entity_stale(
    entity_type: Literal["event", "trend", "issue"],
    entity_id: str,
    is_stale: bool,
) -> dict:
    """
    Marks a specific issue with a stale flag.

    Args:
        entity_type: The type of entity ('event', 'trend', or 'issue').
        entity_id: The GUID of the entity.
        is_stale: Boolean value to set the staleness flag.

    Returns:
        Standardized MCPResponse as dict.
    """
    db_name = ISSUES_DB

    entity_doc = fetch_from_couchdb(db_name, entity_id)
    if not entity_doc:
        return not_found_error("issue", entity_id).to_dict()

    entity_doc["is_stale"] = is_stale

    if update_couchdb_doc(db_name, entity_id, entity_doc):
        return success(
            data={
                "entity_id": entity_id,
                "entity_type": entity_type,
                "is_stale": is_stale,
            },
            message=f"Issue {entity_id} staleness updated to {is_stale}.",
        ).to_dict()
    else:
        return internal_error(
            message=f"Failed to update staleness for issue {entity_id}."
        ).to_dict()


@mcp.tool(
    name="delete_stale_entities",
    description="Deletes all issues marked as stale for a given type (event/trend scale).",
)
def delete_stale_entities(entity_type: Literal["event", "trend", "issue"]) -> dict:
    """
    Deletes all issues that are currently marked as stale.

    Args:
        entity_type: The type of entity to delete ('event', 'trend', or 'issue').

    Returns:
        Standardized MCPResponse as dict.
    """
    db_name = ISSUES_DB

    # An event or a trend is the kind of the issue.
    selector = {"is_stale": True}
    if entity_type in ("event", "trend"):
        selector["kind"] = entity_type

    stale_entities = query_couchdb(db_name, selector=selector)

    deleted_count = 0
    errors = []

    for entity in stale_entities:
        try:
            ok = delete_from_couchdb(db_name, entity["_id"], entity["_rev"])
            if ok:
                history.record_issue_deleted(entity, "stale", _by())
                deleted_count += 1
            else:
                errors.append(
                    f"Failed to delete {entity_type} {entity['_id']}: Unknown error"
                )
        except Exception as e:
            errors.append(f"Error deleting {entity_type} {entity['_id']}: {e}")

    if errors and deleted_count > 0:
        return partial_success(
            data={
                "deleted_count": deleted_count,
                "error_count": len(errors),
                "errors": errors,
            },
            message=f"Deleted {deleted_count} stale {entity_type}s with {len(errors)} error(s)",
        ).to_dict()
    elif errors:
        return internal_error(
            message=f"Failed to delete stale {entity_type}s: {'; '.join(errors)}"
        ).to_dict()
    else:
        return success(
            data={"deleted_count": deleted_count, "entity_type": entity_type},
            message=f"Successfully deleted {deleted_count} stale {entity_type}(s).",
        ).to_dict()
