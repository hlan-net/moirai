# MCP Tool Responses

Every MCP tool returns the same envelope, built with the helpers in `mcp_service/responses.py`. A tool never returns a bare string. This document is the contract; `tests/test_mcp_responses.py` and `tests/test_mcp_tool_responses.py` check it.

The migration of the tools from string responses to this envelope finished in v0.8.0; its guide is [archived](archive/mcp-tool-migration.md).

## Response Envelope Structure

All MCP tools return a dictionary with this structure:

```json
{
  "status": "success|error|partial",
  "data": {...},              // Response payload (null on error)
  "message": "...",            // Human-readable message
  "correlation_id": "uuid",    // Unique trace ID
  "timestamp": "ISO8601",      // Response timestamp

  // On error only:
  "error_code": "VALIDATION_ERROR",
  "retryable": true,
  "next_action": "retry|replan|escalate|continue|none",
  "retry_after_ms": 1000,      // Suggested retry delay
  "max_retries_hint": 3        // Suggested max attempts
}
```

---

## Building a response

```python
from ..responses import (
    success,
    error,
    validation_error,
    not_found_error,
    transient_error,
    conflict_error,
    internal_error,
    partial_success,
    MCPErrorCode,
    NextAction,
)

# Success: the payload under data, a short message for people
return success(
    data={"feed_id": doc_id, "title": title, "userspace": userspace},
    message=f"Feed '{title}' added successfully",
).to_dict()

# Bad input
return validation_error("Invalid userspace UUID").to_dict()

# Missing, or not the caller's
return not_found_error("feed", feed_id).to_dict()

# Already there
return error(
    error_code=MCPErrorCode.DUPLICATE_RESOURCE,
    message=f"Feed already exists in userspace {userspace}",
    retryable=False,
    next_action=NextAction.NONE,
).to_dict()

# Worth retrying: timeouts, connection errors
return transient_error(
    message="Database operation timed out", retry_after_ms=2000, max_retries=3
).to_dict()

# CouchDB revision conflict
return conflict_error(message="Document revision mismatch - refetch and retry").to_dict()

# Anything unexpected
return internal_error(message=f"Unexpected error: {e}").to_dict()
```

---

## Canonical Error Codes

Use these for consistent error classification:

| Error Code | Retryable | Next Action | Use Case |
|------------|-----------|-------------|----------|
| `VALIDATION_ERROR` | No | REPLAN | Invalid parameters, bad input |
| `INVALID_USERSPACE` | No | REPLAN | Userspace UUID validation failed |
| `PERMISSION_DENIED` | No | ESCALATE | Authorization failure |
| `FEED_NOT_FOUND` | No | REPLAN | Feed doesn't exist in userspace |
| `ISSUE_NOT_FOUND` | No | REPLAN | Issue doesn't exist in userspace |
| `DUPLICATE_RESOURCE` | No | NONE | Resource already exists |
| `CONFLICT_REVISION` | Yes | RETRY | CouchDB revision conflict |
| `TRANSIENT_NETWORK` | Yes | RETRY | Network timeout, connection error |
| `DATABASE_UNAVAILABLE` | Yes | RETRY | DB service down |
| `RATE_LIMITED` | Yes | RETRY | API rate limit hit |
| `INTERNAL_ERROR` | No | ESCALATE | Unexpected server error |

---

## Data Field Guidelines

### List Operations

Return structured data with count:

```python
return success(
    data={
        "feeds": [
            {"id": "...", "title": "...", "url": "..."},
            ...
        ],
        "count": 42,
        "userspace": userspace
    },
    message=f"Found {count} feed(s)"
).to_dict()
```

### Create Operations

Return the created resource with ID:

```python
return success(
    data={
        "feed_id": doc_id,
        "url": url,
        "title": title,
        "category": category,
        "added_at": timestamp
    },
    message=f"Feed '{title}' created successfully"
).to_dict()
```

### Update Operations

Return what changed:

```python
return success(
    data={
        "issue_id": issue_id,
        "updated_fields": ["longevity", "description"],
        "longevity": new_longevity
    },
    message="Issue updated successfully"
).to_dict()
```

### Delete Operations

Return confirmation with ID:

```python
return success(
    data={
        "feed_id": feed_id,
        "deleted": True
    },
    message=f"Feed {feed_id} deleted from userspace"
).to_dict()
```

---

---

## Callers

The agents call tools through `mcp_service/local_client.py`, which returns the envelope as a dict, and read it with `_handle_mcp_response()` in `tasks/agent_logic.py`: `success` and `partial` give the `data`, `error` is logged with its `error_code`, `retryable` and `next_action`. The chat (`api/chat_routes.py`) gives the envelope to the model as JSON.

See `mcp_service/tools/feeds.py` (`add_feed`, `list_feeds`) for typical tools.
