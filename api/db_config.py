"""Shared database configuration and connection utilities.

This module provides centralized CouchDB connection configuration
to avoid code duplication across the application.
"""

import datetime
import logging
import os
from urllib.parse import quote

logger = logging.getLogger(__name__)

DEFAULT_ARTICLE_EXPIRATION_DAYS = 30
# Both readers build a timedelta from the value; a larger one overflows.
MAX_ARTICLE_EXPIRATION_DAYS = datetime.timedelta.max.days
# How long an automatic Event stays after its last article (#532).
DEFAULT_EVENT_ARCHIVE_DAYS = 365


def get_couchdb_uri():
    """
    Build and return the CouchDB connection URI with credentials.

    Returns:
        str: Complete CouchDB URI with embedded credentials if provided

    Environment Variables:
        COUCHDB_URI: Base CouchDB URI (default: http://localhost:5984/)
        COUCHDB_USER: Database username (optional)
        COUCHDB_PASSWORD: Database password (optional)
    """
    couchdb_uri = os.environ.get("COUCHDB_URI", "http://localhost:5984/").rstrip("/")
    user = os.environ.get("COUCHDB_USER")
    password = os.environ.get("COUCHDB_PASSWORD")

    # Inject credentials into URI if provided and not already present
    if user and password and "@" not in couchdb_uri:
        if "://" in couchdb_uri:
            scheme, host = couchdb_uri.split("://", 1)
        else:
            scheme, host = "http", couchdb_uri
        couchdb_uri = f"{scheme}://{quote(user)}:{quote(password)}@{host}"

    # Ensure trailing slash for consistent URL construction
    if not couchdb_uri.endswith("/"):
        couchdb_uri += "/"

    return couchdb_uri


def get_article_expiration_days() -> int:
    """Return how many days an article is kept, from ARTICLE_EXPIRATION_DAYS.

    Ingestion skips entries older than this and the cleanup deletes
    unreferenced articles older than this, so both read it here. A value
    that is not a whole number from 1 to MAX_ARTICLE_EXPIRATION_DAYS falls
    back to the default: a zero or negative limit would make the cleanup
    delete every article, and a larger one overflows a timedelta.
    """
    raw = os.environ.get("ARTICLE_EXPIRATION_DAYS")
    if raw is None:
        return DEFAULT_ARTICLE_EXPIRATION_DAYS
    try:
        days = int(raw)
    except ValueError:
        days = 0
    if not 1 <= days <= MAX_ARTICLE_EXPIRATION_DAYS:
        logger.warning(
            "ARTICLE_EXPIRATION_DAYS=%r is not a whole number from 1 to %s; using %s",
            raw,
            MAX_ARTICLE_EXPIRATION_DAYS,
            DEFAULT_ARTICLE_EXPIRATION_DAYS,
        )
        return DEFAULT_ARTICLE_EXPIRATION_DAYS
    return days


def get_event_archive_days() -> int:
    """Return how many days an automatic Event is kept, from EVENT_ARCHIVE_DAYS.

    Counted from the Event's last article. The articles themselves go at
    ARTICLE_EXPIRATION_DAYS; a value no larger than that (0 included) means
    the Event goes with them. A value that is not a whole number from 0 to
    MAX_ARTICLE_EXPIRATION_DAYS falls back to the default.
    """
    raw = os.environ.get("EVENT_ARCHIVE_DAYS")
    if raw is None:
        return DEFAULT_EVENT_ARCHIVE_DAYS
    try:
        days = int(raw)
    except ValueError:
        days = -1
    if not 0 <= days <= MAX_ARTICLE_EXPIRATION_DAYS:
        logger.warning(
            "EVENT_ARCHIVE_DAYS=%r is not a whole number from 0 to %s; using %s",
            raw,
            MAX_ARTICLE_EXPIRATION_DAYS,
            DEFAULT_EVENT_ARCHIVE_DAYS,
        )
        return DEFAULT_EVENT_ARCHIVE_DAYS
    return days
