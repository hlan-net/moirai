"""The names of an Issue's fields, and the rename from the old ones (#408).

An Issue was written with names from rhetoric and mythology: ``logos`` for
its title, ``premises`` for what it holds, a member of type ``message`` for
an article. They are now plain words. ``rename_issue`` rewrites a document
written with the old names; start-up runs it over the ``issues`` database
(``tasks/init.py``), and so does every run of the scheduler, which catches an
Issue that a pod of the previous release wrote during an update. The
cleanup reads Issues through it too, since what an Issue holds decides which
articles are kept.
"""

from datetime import datetime, timezone
from typing import Any, Optional

TITLE = "title"
MEMBERS = "members"
KIND = "kind"
CREATED_AT = "created_at"
CLOSED_AT = "closed_at"

# The types of a member: an article by its link, another Issue by its id.
ARTICLE = "article"
ISSUE = "issue"

KIND_EVENT = "event"
KIND_TREND = "trend"
KIND_EPIC = "epic"
KINDS = (KIND_EVENT, KIND_TREND, KIND_EPIC)

STATUS_ACTIVE = "active"
STATUS_CLOSED = "closed"

# The old names, as the previous releases wrote them.
OLD_FIELDS = {
    "logos": TITLE,
    "premises": MEMBERS,
    "born_at": CREATED_AT,
    "passed_at": CLOSED_AT,
}
OLD_KINDS = {"transient": KIND_EVENT, "temporal": KIND_TREND, "epic": KIND_EPIC}
OLD_STATUSES = {"eternal": STATUS_CLOSED}
# A member that names an article: "message" was the stored name, "link" one
# that some code accepted.
OLD_ARTICLE_TYPES = ("message", "link")

# The Issues that still carry an old name; normally none.
OLD_NAMES_SELECTOR = {
    "$or": [
        *({field: {"$exists": True}} for field in (*OLD_FIELDS, "longevity")),
        {"status": {"$in": list(OLD_STATUSES)}},
        {MEMBERS: {"$elemMatch": {"type": {"$in": list(OLD_ARTICLE_TYPES)}}}},
        {"event.logos": {"$exists": True}},
    ]
}


def kind_of(value: Any) -> Optional[str]:
    """The kind for a kind or an old longevity value; None if neither."""
    if value in KINDS:
        return value
    return OLD_KINDS.get(value) if isinstance(value, str) else None


def _renamed_member(member: Any) -> Any:
    if isinstance(member, dict) and member.get("type") in OLD_ARTICLE_TYPES:
        return {**member, "type": ARTICLE}
    return member


def article_member(link: str) -> dict:
    return {"type": ARTICLE, "id": link}


def new_issue(title: Any, description: Any, members: list, kind: str) -> dict:
    """A new, open Issue; the caller adds its userspace and anything else."""
    return {
        "type": "issue",
        TITLE: title,
        "description": description,
        MEMBERS: members,
        KIND: kind,
        "status": STATUS_ACTIVE,
        CREATED_AT: datetime.now(timezone.utc).isoformat(),
        CLOSED_AT: None,
    }


def renamed_members(members: Any) -> Any:
    """Members with an article named as an article, whatever the old name."""
    if not isinstance(members, list):
        return members
    return [_renamed_member(m) for m in members]


def _joined(members: list, more: list) -> list:
    """``members``, then each of ``more`` that it does not name yet."""
    named = {(m.get("type"), m.get("id")) for m in members if isinstance(m, dict)}
    joined = list(members)
    for member in more:
        key = (
            (member.get("type"), member.get("id")) if isinstance(member, dict) else None
        )
        if key is None or key not in named:
            joined.append(member)
            if key is not None:
                named.add(key)
    return joined


def rename_issue(doc: dict) -> Optional[dict]:
    """The document with the new names, or None if it has no old ones.

    Where a document carries both an old and a new name, the new one is
    kept: it was written by the newer code. Members are the exception: a
    pod of the previous release that adds members to a renamed Issue writes
    them under the old name, so the two lists are joined.
    """
    renamed = dict(doc)
    if isinstance(renamed.get("premises"), list) and isinstance(
        renamed.get(MEMBERS), list
    ):
        renamed[MEMBERS] = _joined(
            renamed_members(renamed[MEMBERS]),
            renamed_members(renamed.pop("premises")),
        )
    for old, new in OLD_FIELDS.items():
        if old in renamed:
            value = renamed.pop(old)
            renamed.setdefault(new, value)
    if "longevity" in renamed:
        old_value = renamed.pop("longevity")
        kind = kind_of(old_value)
        renamed.setdefault(KIND, kind if kind else old_value)
    if renamed.get("status") in OLD_STATUSES:
        renamed["status"] = OLD_STATUSES[renamed["status"]]
    if isinstance(renamed.get(MEMBERS), list):
        renamed[MEMBERS] = renamed_members(renamed[MEMBERS])
    event = renamed.get("event")
    if isinstance(event, dict) and "logos" in event:
        event = dict(event)
        value = event.pop("logos")
        event.setdefault(TITLE, value)
        renamed["event"] = event
    return None if renamed == doc else renamed
