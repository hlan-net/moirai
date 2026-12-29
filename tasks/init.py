import os
import requests
import datetime
import logging
from api.db_config import get_couchdb_uri
from api.auth_utils import ADMIN_EMAIL_DOMAIN, admin_email_of
from api.db import (
    _request,
    create_user,
    get_user_by_email,
    update_couchdb_doc_safe,
)
from api.db_constants import (
    ARTICLE_SEARCH_BACKFILL_FIELDS,
    ARTICLE_SEARCH_GAPS_INDEX,
    ARTICLE_SEARCH_GAPS_SELECTOR,
    ARTICLE_SEARCH_INDEX,
    ARTICLE_SEARCH_INDEX_FIELDS,
    ISSUE_MEMBERS_DESIGN_DOC,
    ISSUE_MEMBERS_VIEWS,
    MONGO_GT,
)
from api.issue_fields import OLD_NAMES_SELECTOR, rename_issue
from api.passwords import hash_password
from .annotator import ANNOTATION_DESIGN_DOC, ANNOTATION_VIEWS
from .cleanup_task import CleanupTask
from .feed_state import backfill_last_article_at
from tenacity import retry, stop_after_delay, wait_fixed, retry_if_exception_type

logger = logging.getLogger(__name__)

# initialise the CouchDB database if they don't yet exists

ARTICLE_VALIDATE_DOC = r"""
function(newDoc, oldDoc, userCtx, secObj) {
  if (newDoc._deleted) {
    return;
  }
  if (newDoc._id && newDoc._id.indexOf('_design/') === 0) {
    return;
  }

  var required = ['feed_url', 'title', 'link', 'published', 'language'];
  for (var i = 0; i < required.length; i++) {
    var field = required[i];
    if (!newDoc[field]) {
      throw({forbidden: 'Missing required field: ' + field});
    }
  }

  if (typeof newDoc.feed_url !== 'string' || newDoc.feed_url.length === 0) {
    throw({forbidden: 'feed_url must be a non-empty string'});
  }
  if (typeof newDoc.title !== 'string' || newDoc.title.length === 0) {
    throw({forbidden: 'title must be a non-empty string'});
  }
  if (typeof newDoc.link !== 'string' || newDoc.link.length === 0) {
    throw({forbidden: 'link must be a non-empty string'});
  }

  if (typeof newDoc.language !== 'string' || !/^[A-Za-z]{2}$/.test(newDoc.language)) {
    throw({forbidden: 'language must be a 2-character ISO code'});
  }

  var isoDate = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:\d{2})?$/;
  if (typeof newDoc.published !== 'string' || !isoDate.test(newDoc.published)) {
    throw({forbidden: 'published must be an ISO 8601 datetime'});
  }

  if (newDoc.section !== undefined && newDoc.section !== null) {
    var sections = ['main', 'sports', 'culture', 'business'];
    if (sections.indexOf(newDoc.section) === -1) {
      throw({forbidden: 'section must be one of: ' + sections.join(', ')});
    }
  }
}
"""

FEED_VALIDATE_DOC = r"""
function(newDoc, oldDoc, userCtx, secObj) {
  if (newDoc._deleted) {
    return;
  }
  if (newDoc._id && newDoc._id.indexOf('_design/') === 0) {
    return;
  }

  var required = ['url', 'original_url', 'category', 'added_at'];
  for (var i = 0; i < required.length; i++) {
    var field = required[i];
    if (!newDoc[field]) {
      throw({forbidden: 'Missing required field: ' + field});
    }
  }

  if (typeof newDoc.url !== 'string' || newDoc.url.length === 0) {
    throw({forbidden: 'url must be a non-empty string'});
  }
  if (typeof newDoc.original_url !== 'string' || newDoc.original_url.length === 0) {
    throw({forbidden: 'original_url must be a non-empty string'});
  }
  if (typeof newDoc.category !== 'string' || newDoc.category.length === 0) {
    throw({forbidden: 'category must be a non-empty string'});
  }
  if (newDoc.title !== undefined && newDoc.title !== null && typeof newDoc.title !== 'string') {
    throw({forbidden: 'title must be a string when provided'});
  }

  var isoDate = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:\d{2})?$/;
  if (typeof newDoc.added_at !== 'string' || !isoDate.test(newDoc.added_at)) {
    throw({forbidden: 'added_at must be an ISO 8601 datetime'});
  }
}
"""

ARTICLE_STATS_VIEWS = {
    "by_language": {
        "map": "function(doc) { if (doc.language) emit(doc.language, 1); }",
        "reduce": "_count",
    }
}

FEED_HEALTH_VIEWS = {
    "status": {
        "map": "function(doc) { if (doc.last_fetch_error) { emit('error', 1); } else { emit('success', 1); } }",
        "reduce": "_count",
    }
}


def ensure_db(db_name):
    try:
        response = _request("PUT", f"{get_couchdb_uri()}{db_name}", timeout=10)
        if response.status_code in (200, 201):
            logger.info(f"Database '{db_name}' created.")
        elif response.status_code == 412:
            # Database already exists
            pass
        else:
            logger.error(f"Failed to ensure database '{db_name}': {response.text}")
    except Exception as e:
        logger.error(f"Error ensuring database '{db_name}': {e}")


def create_index(db_name, fields, name, ddoc=None, partial_filter=None):
    url = f"{get_couchdb_uri()}{db_name}/_index"
    payload = {"index": {"fields": fields}, "name": name, "type": "json"}
    if ddoc:
        # A named design document, so that a query can ask for this index.
        payload["ddoc"] = ddoc
    if partial_filter:
        # Only the documents that match are in the index.
        payload["index"]["partial_filter_selector"] = partial_filter
    try:
        # Ensure DB exists before index creation
        ensure_db(db_name)

        response = _request("POST", url, json=payload, timeout=10)
        if response.status_code in (200, 201):
            logger.info(f"Index '{name}' created/verified on '{db_name}'")
        else:
            logger.error(
                f"Failed to create index '{name}' on '{db_name}': {response.text}"
            )
    except Exception as e:
        logger.error(f"Error creating index on '{db_name}': {e}")


SEARCH_BACKFILL_BATCH = 500
SEARCH_BACKFILL_MAX_BATCHES = 200


def _search_gap_batch(base: str) -> list[dict]:
    """The next articles that the search index cannot hold."""
    query = {
        "selector": {"published": {MONGO_GT: None}, **ARTICLE_SEARCH_GAPS_SELECTOR},
        "use_index": ARTICLE_SEARCH_GAPS_INDEX,
        "limit": SEARCH_BACKFILL_BATCH,
    }
    response = _request("POST", f"{base}_find", json=query, timeout=30)
    response.raise_for_status()
    return response.json().get("docs", [])


def _save_search_gaps(base: str, docs: list[dict]) -> int:
    """Give each article its text fields as strings; the number that was saved."""
    for doc in docs:
        for field in ARTICLE_SEARCH_BACKFILL_FIELDS:
            if not isinstance(doc.get(field), str):
                doc[field] = ""
    response = _request("POST", f"{base}_bulk_docs", json={"docs": docs}, timeout=30)
    response.raise_for_status()
    return sum(1 for row in response.json() if row.get("ok"))


def _backfill_search_gaps(base: str) -> int:
    changed = 0
    for _ in range(SEARCH_BACKFILL_MAX_BATCHES):
        docs = _search_gap_batch(base)
        if not docs:
            break
        saved = _save_search_gaps(base, docs)
        changed += saved
        if not saved:
            # Refused (validation) or changed by another process; the same
            # articles would come back, so stop instead of looping.
            logger.warning(
                "Search backfill: %d articles could not be updated and "
                "stay out of the search index",
                len(docs),
            )
            break
    return changed


def backfill_search_text() -> int:
    """Give articles without a text `summary` or `content` an empty one (#387).

    The search index holds only articles that have every text field, so one
    where a field is absent or null would never be found, not even by its
    title; a value that is not a string cannot be searched and breaks the
    rendering of the result. The partial index `ARTICLE_SEARCH_GAPS_INDEX`
    lists exactly those articles and is normally empty, so this is one small
    request at every start. A value that is not a string is replaced, not
    converted: ingestion never writes one.

    Returns the number of articles changed. Never raises: a start must not
    fail on it.
    """
    changed = 0
    try:
        changed = _backfill_search_gaps(f"{get_couchdb_uri()}articles/")
    except Exception:
        logger.exception("Search backfill failed")
    if changed:
        logger.info("Search backfill: %d articles given an empty text field", changed)
    return changed


ISSUE_RENAME_INDEX = "idx_issue_old_names"
ISSUE_RENAME_BATCH = 200
ISSUE_RENAME_MAX_BATCHES = 100


def _rename_batch(base: str) -> list[dict]:
    """The next Issues that carry an old name (#408)."""
    query = {
        "selector": {"_id": {MONGO_GT: None}, **OLD_NAMES_SELECTOR},
        "use_index": ISSUE_RENAME_INDEX,
        "limit": ISSUE_RENAME_BATCH,
    }
    response = _request("POST", f"{base}_find", json=query, timeout=30)
    response.raise_for_status()
    return response.json().get("docs", [])


def _rename_issues(base: str) -> int:
    changed = 0
    for _ in range(ISSUE_RENAME_MAX_BATCHES):
        docs = [d for d in map(rename_issue, _rename_batch(base)) if d]
        if not docs:
            break
        response = _request(
            "POST", f"{base}_bulk_docs", json={"docs": docs}, timeout=30
        )
        response.raise_for_status()
        saved = sum(1 for row in response.json() if row.get("ok"))
        changed += saved
        if not saved:
            # Each one changed by another process meanwhile; the next run
            # takes them again.
            break
    return changed


def rename_issue_fields() -> int:
    """Rewrite the Issues that carry the old field names to the new (#408).

    Runs at every start, the scheduler's runs included, so an Issue that a
    pod of the previous release writes during an update is renamed within
    one run of the scheduler. The partial index lists exactly the Issues with
    an old name and is empty once they are renamed, so the call is cheap.

    Returns the number of Issues renamed. Never raises: a start must not
    fail on it.
    """
    changed = 0
    try:
        create_index(
            "issues",
            ["_id"],
            ISSUE_RENAME_INDEX,
            ddoc=ISSUE_RENAME_INDEX,
            partial_filter=OLD_NAMES_SELECTOR,
        )
        changed = _rename_issues(f"{get_couchdb_uri()}issues/")
    except Exception:
        logger.exception("Renaming the Issue fields failed")
    if changed:
        logger.info("Renamed the fields of %d Issues", changed)
    return changed


def ensure_design_doc(db_name, design_doc_name, views=None, validate_doc_update=None):
    url = f"{get_couchdb_uri()}{db_name}/_design/{design_doc_name}"
    desired_views = views if views is not None else {}

    # Check if exists to get current rev
    try:
        response = _request("GET", url, timeout=10)

        # Start from existing design doc (if present) to preserve other fields
        if response.status_code == 200:
            current = response.json()
            current_views = current.get("views", {})
            current_validate = current.get("validate_doc_update")
            if (
                current_views == desired_views
                and current_validate == validate_doc_update
            ):
                return
            design_doc = current
            design_doc["views"] = desired_views
            if validate_doc_update is None:
                design_doc.pop("validate_doc_update", None)
            else:
                design_doc["validate_doc_update"] = validate_doc_update
            # Ensure we keep the latest revision to avoid conflicts
            design_doc["_rev"] = current.get("_rev", design_doc.get("_rev"))
        else:
            # Design doc does not exist (or other non-200) – create a new one
            design_doc = {"views": desired_views}
            if validate_doc_update is not None:
                design_doc["validate_doc_update"] = validate_doc_update
        response = _request("PUT", url, json=design_doc, timeout=10)
        if response.status_code in (200, 201):
            logger.info(f"Design doc '{design_doc_name}' on '{db_name}' updated.")
        else:
            logger.error(
                f"Failed to update design doc '{design_doc_name}': {response.text}"
            )
    except requests.exceptions.RequestException as e:
        logger.error(f"Error ensuring design doc on '{db_name}': {e}")


@retry(
    stop=stop_after_delay(60),
    wait=wait_fixed(2),
    retry=retry_if_exception_type(
        (requests.exceptions.RequestException, ConnectionError)
    ),
    reraise=True,
)
def init_db():
    # Skip network check as initContainer handles it
    logger.info("Assuming CouchDB is ready (handled by initContainer).")

    # Ensure all databases exist
    allowed_dbs = [
        "feeds",
        "articles",
        "config",
        "chat_history",
        "users",
        "feed_content",
        # Was made only by the MCP server's start-up; the members view below
        # and the event group worker (#378) need it wherever start-up runs.
        "issues",
        # The History (#532), written wherever an Issue is written.
        "history",
    ]
    for db in allowed_dbs:
        ensure_db(db)

    # Create indexes
    create_index("articles", ["published"], "published-index")
    create_index("articles", ["feed_url"], "feed-url-index")
    # The articles of an Issue, which names them by their links (#473), and
    # sharing an article, which finds it by the link the stream knows (#379).
    create_index("articles", ["link"], "link-index")
    # The newest article of a feed, for its health in the feed list (#416).
    create_index("articles", ["feed_url", "published"], "feed-url-published-index")
    create_index("articles", ["section", "published"], "section-published-index")
    # Article search reads this index instead of the documents (#387).
    create_index(
        "articles",
        ARTICLE_SEARCH_INDEX_FIELDS,
        ARTICLE_SEARCH_INDEX,
        ddoc=ARTICLE_SEARCH_INDEX,
    )
    # The articles the search index cannot hold, normally none (#387).
    create_index(
        "articles",
        ["published"],
        ARTICLE_SEARCH_GAPS_INDEX,
        ddoc=ARTICLE_SEARCH_GAPS_INDEX,
        partial_filter=ARTICLE_SEARCH_GAPS_SELECTOR,
    )
    backfill_search_text()
    create_index("users", ["email"], "users-email-index")
    # The grouping and the linking of Events read the Issues of their
    # window on every run (#378, #393); without these each read goes
    # through every Issue, archived Events of a year among them.
    create_index(
        "issues", ["origin", "event.last_published"], "origin-event-last-published"
    )
    create_index(
        "issues", ["origin", "trend.last_published"], "origin-trend-last-published"
    )

    ensure_design_doc(
        "articles",
        "validation",
        views={},
        validate_doc_update=ARTICLE_VALIDATE_DOC.strip(),
    )

    ensure_design_doc(
        "feeds",
        "validation",
        views={},
        validate_doc_update=FEED_VALIDATE_DOC.strip(),
    )

    # Create MapReduce views for statistics
    ensure_design_doc(
        "articles",
        "stats",
        ARTICLE_STATS_VIEWS,
    )

    # Separate design doc so (re)building it never invalidates the stats index.
    ensure_design_doc("articles", ANNOTATION_DESIGN_DOC, ANNOTATION_VIEWS)

    ensure_design_doc(
        "feeds",
        "health",
        FEED_HEALTH_VIEWS,
    )

    # The old field names of the Issues to the new (#408), before the view
    # that reads the new names is built.
    rename_issue_fields()

    # When each feed last brought an article (#416), for feeds that have
    # not recorded it yet.
    backfill_last_article_at()
    # Which Issues hold an article: what the stream asks for every page (#378).
    ensure_design_doc("issues", ISSUE_MEMBERS_DESIGN_DOC, ISSUE_MEMBERS_VIEWS)

    return


def _is_admin_user(user: dict | None) -> bool:
    return bool(user) and user.get("role") == "admin"


def _rename_doubled_admin(admin_username: str, admin_email: str) -> bool:
    """Give the admin of an ``ADMIN_USERNAME`` that is an address that address.

    Releases up to 1.0.0 added ``@localhost.local`` to it as to any other
    name, so the admin was made as ``<address>@localhost.local``. That
    document is renamed in place: the user id, and with it the conversations
    and agents of the user, stay. Returns whether there was such an admin; a
    rename that fails is logged and tried again at the next start.
    """
    if admin_email != admin_username:
        return False
    doubled = get_user_by_email(f"{admin_username}@{ADMIN_EMAIL_DOMAIN}")
    if not _is_admin_user(doubled):
        return False
    if update_couchdb_doc_safe("users", doubled["_id"], {"email": admin_email}):
        logger.info(
            "Default admin user '%s' renamed to '%s': sign in with that address.",
            doubled["email"],
            admin_email,
        )
    else:
        logger.error(
            "Could not rename the default admin user '%s' to '%s'.",
            doubled["email"],
            admin_email,
        )
    return True


def ensure_default_user():
    admin_username = os.environ.get("ADMIN_USERNAME")
    admin_password = os.environ.get("ADMIN_PASSWORD")

    if not admin_username or not admin_password:
        logger.info(
            "No ADMIN_USERNAME/ADMIN_PASSWORD found. Skipping default user creation."
        )
        return

    try:
        admin_email = admin_email_of(admin_username)
        if get_user_by_email(admin_email):
            logger.info(f"Default admin user '{admin_email}' already exists.")
            return
        if _rename_doubled_admin(admin_username, admin_email):
            return

        logger.info(f"Creating default admin user '{admin_email}'...")
        hashed = hash_password(admin_password)
        user_doc = {
            "email": admin_email,
            "password_hash": hashed,
            "role": "admin",
            "settings": {},
            "created_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        }

        success, result = create_user(user_doc)
        if success:
            logger.info(f"Default admin user '{admin_email}' created successfully.")
        else:
            logger.error(f"Failed to create default user: {result}")

    except Exception as e:
        logger.error(f"Error ensuring default user: {e}")


def run():
    """Create the databases, indexes and design documents, and the admin user.

    It starts nothing that keeps running: the worker starts the cleanup with
    ``start_cleanup()`` (#545).
    """
    logger.info("Initialising database...")
    init_db()
    ensure_default_user()


def start_cleanup() -> CleanupTask:
    """Start the daily cleanup in this process. Only the worker calls it, of
    which there is one: a scheduler run ends long before a cleanup does, and
    two cleanups at once could each write an Issue's deletion to the History
    (#545)."""
    logger.info("Starting cleanup task...")
    cleanup = CleanupTask()
    cleanup.start()
    return cleanup
