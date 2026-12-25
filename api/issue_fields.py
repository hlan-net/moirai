"""The names of an Issue's fields, and the rename from the old ones (#408).

An Issue was written with names from rhetoric and mythology: ``logos`` for
its title, ``premises`` for what it holds, a member of type ``message`` for
an article. They are now plain words, and since 1.0 only the plain words are
read or accepted. ``rename_issue`` remains for start-up (``tasks/init.py``),
which rewrites any Issue still stored with the old names, so a deployment
that comes to 1.0 from a release before 0.13 is renamed before it is read.
"""

from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any, Optional

TITLE = "title"
MEMBERS = "members"
KIND = "kind"
CREATED_AT = "created_at"
CLOSED_AT = "closed_at"
# What happened to the Issue, oldest first; see ``history_entry`` (#532).
HISTORY = "history"

# The types of a member: an article by its link, another Issue by its id.
ARTICLE = "article"
ISSUE = "issue"

KIND_EVENT = "event"
KIND_TREND = "trend"
KIND_EPIC = "epic"
KINDS = (KIND_EVENT, KIND_TREND, KIND_EPIC)

STATUS_ACTIVE = "active"
STATUS_CLOSED = "closed"

# What a history entry says happened, in its ``what``.
HISTORY_CREATED = "created"
HISTORY_MERGED = "merged"  # another Issue went into this one: ``from``
HISTORY_MERGED_INTO = "merged_into"  # this one went into another: ``into``
HISTORY_ARCHIVED = "archived"  # its articles expired; the Issue was kept
HISTORY_ISSUE_ADDED = "issue_added"  # ``issue``: the id of the new member
HISTORY_ISSUE_REMOVED = "issue_removed"
# The fields whose change is recorded under the field's own name, with the
# value before (``from``) and after (``to``).
HISTORY_FIELDS = (TITLE, KIND, "status", "public")
# The oldest entries go first when an Issue has more than this.
HISTORY_LIMIT = 500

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


def history_entry(what: str, at: Optional[datetime] = None, **detail: Any) -> dict:
    """One thing that happened to an Issue, and when."""
    moment = at or datetime.now(timezone.utc)
    return {"at": moment.isoformat(), "what": what, **detail}


def with_history(issue: Mapping, *entries: dict) -> list:
    """The history of an Issue with ``entries`` after it.

    The history only grows: what is there is never rewritten. Past
    ``HISTORY_LIMIT`` the oldest entries are dropped, so that an Issue that
    is changed for years stays a document of a bounded size.
    """
    held = issue.get(HISTORY)
    held = [e for e in held if isinstance(e, dict)] if isinstance(held, list) else []
    return (held + list(entries))[-HISTORY_LIMIT:]


def _issue_member_ids(issue: Mapping) -> list:
    members = issue.get(MEMBERS)
    if not isinstance(members, list):
        return []
    return [
        m.get("id") for m in members if isinstance(m, dict) and m.get("type") == ISSUE
    ]


def _history_of_members(
    before: Mapping, updates: Mapping, at: Optional[datetime]
) -> list:
    """An entry for each Issue that joins the members, then each that leaves."""
    held, now_held = _issue_member_ids(before), _issue_member_ids(updates)
    added = [m for m in now_held if m not in held]
    removed = [m for m in held if m not in now_held]
    return [history_entry(HISTORY_ISSUE_ADDED, at, issue=m) for m in added] + [
        history_entry(HISTORY_ISSUE_REMOVED, at, issue=m) for m in removed
    ]


def history_of_change(
    before: Mapping, updates: Mapping, at: Optional[datetime] = None
) -> list:
    """The history entries for writing ``updates`` over the Issue ``before``.

    Recorded: a new title, kind, status or ``public``, and an Issue that
    joins or leaves the members (an Event that enters a Trend). Articles
    are not: an Issue can gain hundreds, and those of an automatic Event
    are listed with their times under ``event``.
    """
    entries = []
    for name in HISTORY_FIELDS:
        if name not in updates:
            continue
        old, new = before.get(name), updates[name]
        if name == "public":
            old, new = bool(old), bool(new)
        if old != new:
            entries.append(history_entry(name, at, **{"from": old, "to": new}))
    if MEMBERS in updates:
        entries += _history_of_members(before, updates, at)
    return entries


def recorded_change(
    before: Mapping, updates: dict, at: Optional[datetime] = None
) -> dict:
    """``updates`` with the history they add to the Issue ``before``."""
    entries = history_of_change(before, updates, at)
    if not entries:
        return updates
    return {**updates, HISTORY: with_history(before, *entries)}


def new_issue(title: Any, description: Any, members: list, kind: str) -> dict:
    """A new, open Issue; the caller adds anything else."""
    now = datetime.now(timezone.utc)
    return {
        "type": "issue",
        TITLE: title,
        "description": description,
        MEMBERS: members,
        KIND: kind,
        "status": STATUS_ACTIVE,
        CREATED_AT: now.isoformat(),
        CLOSED_AT: None,
        HISTORY: [history_entry(HISTORY_CREATED, now)],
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
