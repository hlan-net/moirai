"""
Userspace operations — fetch userspace documents and resolve LLM config.

LLM configuration is deployment-wide: the model catalog (``api/llm/catalog.py``)
decides which model serves each purpose, and the environment variables
(DEFAULT_LLM_PROVIDER, MODEL_NAME, ...) serve a purpose the catalog does not
list. A userspace document carries no LLM configuration.
"""

import logging
import os
import uuid
from typing import Optional

from api.db import (
    fetch_from_couchdb,
    query_couchdb,
    remove_couchdb_doc_fields_safe,
    store_to_couchdb,
)
from api.llm.catalog import configured_models, default_entry

logger = logging.getLogger(__name__)

USERSPACES_DB = "userspaces"

_default_userspace_cache: str | None = None


def get_userspace(userspace_id: str) -> Optional[dict]:
    """Fetch a userspace document by its ID."""
    return fetch_from_couchdb(USERSPACES_DB, userspace_id)


def resolve_llm_config(purpose: Optional[str] = None) -> dict:
    """Return the LLM config for *purpose*, as an ``llm_config`` dict.

    The first model usable for *purpose* (the catalog's list, or without one
    the environment default), with the rest under ``fallbacks``. Without a
    purpose, the environment default. Empty when no model has the capability
    the purpose needs.
    """
    if not purpose:
        return default_entry().to_llm_config()
    entries = configured_models(purpose)
    if not entries:
        return {}
    config = entries[0].to_llm_config()
    config["fallbacks"] = [e.to_llm_config() for e in entries[1:]]
    return config


def get_default_userspace() -> str | None:
    """Return the deployment's single implicit userspace UUID.

    Moirai runs as a single-tenant deployment: everything belongs to one
    default userspace. Resolution order:

    1. ``DEFAULT_USERSPACE`` env var (must be a UUID).
    2. The only document in the ``userspaces`` database, when exactly one exists.

    Returns None when neither yields a value; the result is cached once found.
    """
    global _default_userspace_cache
    if _default_userspace_cache:
        return _default_userspace_cache

    configured = os.environ.get("DEFAULT_USERSPACE", "").strip()
    if configured:
        try:
            _default_userspace_cache = str(uuid.UUID(configured))
            return _default_userspace_cache
        except ValueError:
            logger.error("DEFAULT_USERSPACE is not a valid UUID: %r", configured)
            return None

    docs = [
        doc
        for doc in (fetch_from_couchdb(USERSPACES_DB) or [])
        if not doc.get("_id", "").startswith("_design/")
    ]
    if len(docs) == 1:
        _default_userspace_cache = docs[0]["_id"]
        return _default_userspace_cache

    logger.warning(
        "Cannot resolve default userspace: DEFAULT_USERSPACE unset and %d userspace "
        "documents exist",
        len(docs),
    )
    return None


def can_access_userspace(
    userspace_id: str, user_id: str | None, role: str | None
) -> bool:
    """Return True if the user may read or act on data in the given userspace.

    Moirai is single-tenant: any authenticated user may use the deployment's
    default userspace. Other (legacy) userspaces stay limited to their owner
    and admins. A user's own id is their userspace too: the migration gives a
    user's userspace the user's id (``ensure_user_userspace``),
    and where no default resolves, Issues and chats are stored under it.
    """
    if role == "admin" or userspace_id == get_default_userspace():
        return True
    if user_id and userspace_id == user_id:
        return True
    doc = get_userspace(userspace_id)
    return bool(doc) and doc.get("owner_user_id") == user_id


def usable_userspaces(user_id: str | None, role: str | None) -> list[str] | None:
    """The userspaces a user may use, by the rule of ``can_access_userspace``.

    None means every userspace (an admin). Otherwise the deployment's default
    userspace, the user's own id and the userspaces the user owns; an
    anonymous reader gets the default.
    """
    if role == "admin":
        return None
    allowed = []
    default = get_default_userspace()
    if default:
        allowed.append(default)
    if user_id:
        if user_id not in allowed:
            allowed.append(user_id)
        owned = query_couchdb(
            USERSPACES_DB, selector={"owner_user_id": user_id}, fields=["_id"]
        )
        allowed += [d["_id"] for d in owned if d.get("_id") not in allowed]
    return allowed


def drop_stored_llm_config() -> int:
    """Remove the ``llm_config`` block from every userspace document.

    Up to 0.13 a userspace carried its own LLM configuration, API keys
    included. Nothing reads it any more (#424), so it is not kept. Safe to run
    at every start: a document without the block is left alone. Returns the
    number of documents changed.
    """
    changed = 0
    for doc in fetch_from_couchdb(USERSPACES_DB) or []:
        if doc.get("_id", "").startswith("_design/") or "llm_config" not in doc:
            continue
        # Removed from the latest revision, so a concurrent change is kept.
        if remove_couchdb_doc_fields_safe(USERSPACES_DB, doc["_id"], ("llm_config",)):
            changed += 1
        else:
            logger.error("Could not remove llm_config from userspace %s", doc["_id"])
    return changed


def ensure_user_userspace(user_doc: dict) -> bool:
    """Create a userspace document for a user if one does not exist yet.

    The userspace ``_id`` is the user's ``_id``, so data stored under that
    UUID resolves to it. Returns True if a new document was created.
    """
    user_id = user_doc.get("_id")
    if not user_id:
        return False

    if get_userspace(user_id):
        return False

    userspace_doc = {
        "_id": user_id,
        "type": "userspace",
        "owner_user_id": user_id,
        "name": "Default",
        "preferences": {},
    }

    result = store_to_couchdb(USERSPACES_DB, userspace_doc)
    if result and result.get("ok"):
        logger.info("Created userspace document for user %s", user_id)
        return True
    logger.error("Failed to create userspace document for user %s", user_id)
    return False
