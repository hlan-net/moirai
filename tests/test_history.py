"""Unit tests for the History, the timeline that only grows (#532).

``history_entries`` (tests/conftest.py) holds what would have been written
to the ``history`` database.
"""

import os

os.environ.setdefault("ADMIN_PASSWORD", "test_password")
os.environ.setdefault(
    "JWT_SECRET_KEY", "super_secret_test_key_that_is_at_least_32_chars_long"
)

from datetime import datetime, timedelta, timezone  # noqa: E402
from unittest.mock import MagicMock, patch  # noqa: E402

import pytest  # noqa: E402
import requests  # noqa: E402

from api import history  # noqa: E402
from mcp_service.tools.issues import delete_issue, update_issue  # noqa: E402
from tasks import cleanup_task  # noqa: E402
from tasks.event_issues import CouchIssues  # noqa: E402

NOW = datetime(2026, 12, 25, 8, 38, 0, 123456, tzinfo=timezone.utc)


def _event(**changes) -> dict:
    """An automatic Event of two articles in two languages, as stored."""
    links = ["http://news/1", "http://news/2"]
    issue = {
        "_id": "event-1",
        "_rev": "1-a",
        "type": "issue",
        "origin": "event_group",
        "title": "Storm",
        "description": "",
        "kind": "event",
        "status": "active",
        "public": False,
        "created_at": NOW.isoformat(),
        "members": [{"type": "article", "id": link} for link in links],
        "history": [{"at": NOW.isoformat(), "what": "created"}],
        "event": {
            "title": "Storm",
            "articles": [
                {
                    "id": f"a{n}",
                    "link": link,
                    "title": f"Storm, part {n}",
                    "publisher": "yle.fi",
                    "published": NOW.isoformat(),
                }
                for n, link in enumerate(links, 1)
            ],
            # Reported in two languages: part of the History.
            "languages": ["en", "fi"],
            "last_published": NOW.isoformat(),
        },
    }
    issue.update(changes)
    return issue


def _whats(entries: list[dict]) -> list[str]:
    return [entry["what"] for entry in entries]


# --- an entry ---------------------------------------------------------------------


def test_an_entry_is_filed_under_its_time(history_entries) -> None:
    assert history.record("created", {"type": "issue", "id": "i1"}, NOW)

    (entry,) = history_entries
    assert entry["_id"].startswith("20261225T083800123456Z-")
    assert entry["at"] == NOW.isoformat()
    assert entry["type"] == "history"
    assert entry["subject"] == {"type": "issue", "id": "i1"}
    assert "refs" not in entry


def test_entries_sort_by_time_whatever_the_offset() -> None:
    east = NOW.astimezone(timezone(timedelta(hours=2)))

    assert history.time_key(east.isoformat()) == history.time_key(NOW)
    assert history.time_key(NOW) < history.time_key(NOW + timedelta(microseconds=1))


def test_two_entries_of_one_moment_are_both_kept(history_entries) -> None:
    history.record("created", {"id": "i1"}, NOW)
    history.record("created", {"id": "i2"}, NOW)

    assert len({entry["_id"] for entry in history_entries}) == 2


@pytest.mark.parametrize(
    "failure", [RuntimeError("aborted"), requests.exceptions.ConnectionError("down")]
)
def test_a_write_that_fails_does_not_reach_the_caller(failure) -> None:
    with patch.object(history, "create_couchdb_doc", side_effect=failure):
        assert history.record("created", {"id": "i1"}, NOW) is False


# --- what a write to an Issue did ---------------------------------------------------


def test_a_new_event_is_recorded_with_its_articles(history_entries) -> None:
    assert history.record_issue_write(None, _event()) == 1

    (entry,) = history_entries
    assert entry["what"] == "created"
    assert entry["subject"] == {
        "type": "issue",
        "id": "event-1",
        "kind": "event",
        "title": "Storm",
        "origin": "event_group",
    }
    # Enough to read the entry when the articles are gone.
    assert entry["refs"][0] == {
        "type": "article",
        "id": "http://news/1",
        "title": "Storm, part 1",
        "publisher": "yle.fi",
        "published": NOW.isoformat(),
    }
    assert len(entry["refs"]) == 2


def test_an_article_that_joins_is_recorded(history_entries) -> None:
    before = _event()
    after = _event()
    after["members"].append({"type": "article", "id": "http://news/3"})
    after["event"]["articles"].append(
        {"id": "a3", "link": "http://news/3", "title": "Storm, part 3"}
    )

    assert history.record_issue_write(before, after) == 1

    (entry,) = history_entries
    assert entry["what"] == "articles_added"
    assert entry["refs"] == [
        {"type": "article", "id": "http://news/3", "title": "Storm, part 3"}
    ]


def test_a_write_that_changes_nothing_of_note_records_nothing(history_entries) -> None:
    assert history.record_issue_write(_event(), _event(description="More")) == 0
    assert history_entries == []


def test_a_merge_points_at_the_issue_that_went(history_entries) -> None:
    merged = {"at": NOW.isoformat(), "what": "merged", "from": "event-2"}
    after = _event()
    after["history"].append(merged)

    history.record_issue_write(_event(), after)

    (entry,) = history_entries
    assert entry["what"] == "merged"
    assert entry["from"] == "event-2"
    assert entry["refs"] == [{"type": "issue", "id": "event-2"}]


def test_a_deleted_issue_leaves_what_it_held(history_entries) -> None:
    trend = _event(_id="t1", kind="trend", origin=None)
    trend["members"].append({"type": "issue", "id": "event-9"})

    assert history.record_issue_deleted(trend, "deleted")

    (entry,) = history_entries
    assert entry["what"] == "deleted"
    assert entry["reason"] == "deleted"
    assert entry["subject"] == {
        "type": "issue",
        "id": "t1",
        "kind": "trend",
        "title": "Storm",
    }
    assert [ref["id"] for ref in entry["refs"]] == [
        "http://news/1",
        "http://news/2",
        "event-9",
    ]


# --- where Issues are written -------------------------------------------------------


def test_the_grouping_records_an_event_it_makes_and_changes(history_entries) -> None:
    issue = _event()
    grown = _event()
    grown["members"].append({"type": "article", "id": "http://news/3"})
    change = {"members": grown["members"], "event": grown["event"]}
    with (
        patch("tasks.event_issues.store_to_couchdb"),
        patch("tasks.event_issues.fetch_from_couchdb", return_value=issue),
        patch("tasks.event_issues.update_couchdb_doc", return_value=True),
    ):
        assert CouchIssues().create(issue)
        assert CouchIssues().update("event-1", lambda latest: change)

    assert _whats(history_entries) == ["created", "articles_added"]


def test_a_write_the_database_refused_is_not_recorded(history_entries) -> None:
    with (
        patch("tasks.event_issues.fetch_from_couchdb", return_value=_event()),
        patch("tasks.event_issues.update_couchdb_doc", return_value=False),
    ):
        assert not CouchIssues().update("event-1", lambda latest: {"members": []})

    assert history_entries == []


@patch("tasks.cleanup_task.get_couchdb_uri", return_value="http://db/")
@patch("tasks.cleanup_task.requests.put", return_value=MagicMock(status_code=201))
@patch("tasks.cleanup_task.delete_doc", return_value=True)
def test_the_cleanup_records_an_archive_and_a_delete(
    mock_delete, mock_put, _uri, history_entries
) -> None:
    old = (NOW - timedelta(days=31)).isoformat()
    ancient = (NOW - timedelta(days=400)).isoformat()
    archived = _event()
    archived["event"]["last_published"] = old
    gone = _event(_id="event-2")
    gone["event"]["last_published"] = ancient

    cleanup_task._process_issues([archived, gone], set(), NOW, 30, 365)

    assert [(e["what"], e["subject"]["id"]) for e in history_entries] == [
        ("archived", "event-1"),
        ("deleted", "event-2"),
    ]
    assert history_entries[1]["reason"] == "expired"
    # The articles are named although their documents went long ago.
    assert history_entries[1]["refs"][0]["title"] == "Storm, part 1"


@patch("mcp_service.tools.issues.delete_doc", return_value=(True, None))
@patch("mcp_service.tools.issues.update_doc", return_value=(True, "ok"))
@patch("mcp_service.tools.issues.get_doc")
def test_the_issue_tools_record_what_they_do(
    mock_get, mock_update, mock_delete, history_entries
) -> None:
    mock_get.return_value = _event(_id="t1", kind="trend", origin=None)

    with patch("mcp_service.core.ADMIN_PASSWORD", "test_password"):
        update_issue(
            issue_id="t1",
            kind="epic",
            add_members=[
                {"type": "issue", "id": "event-9"},
                {"type": "article", "id": "http://news/3"},
            ],
        )
        delete_issue(issue_id="t1")

    assert _whats(history_entries) == [
        "kind",
        "issue_added",
        "articles_added",
        "deleted",
    ]
    assert history_entries[0]["to"] == "epic"
    assert history_entries[1]["refs"] == [{"type": "issue", "id": "event-9"}]


# --- reading ---------------------------------------------------------------------


@patch.object(history, "query_couchdb", return_value=[])
def test_a_read_asks_for_a_span_of_ids(mock_query) -> None:
    history.read(NOW - timedelta(days=1), NOW, limit=5000, newest_first=False)

    asked = mock_query.call_args
    assert asked.args == ("history",)
    span = asked.kwargs["selector"]["_id"]
    assert span["$gte"] == "20261224T083800123456Z"
    assert span["$lte"].startswith("20261225T083800123456Z")
    assert asked.kwargs["limit"] == history.READ_LIMIT
    assert asked.kwargs["sort"] == [{"_id": "asc"}]
    assert asked.kwargs["raise_on_error"] is True


@patch.object(history, "query_couchdb", return_value=[])
def test_a_read_without_times_asks_for_everything_newest_first(mock_query) -> None:
    history.read()

    assert mock_query.call_args.kwargs["selector"] == {
        "_id": {"$gt": None},
        "recurring": {"$exists": False},
    }
    assert mock_query.call_args.kwargs["sort"] == [{"_id": "desc"}]


def _view(route):
    while hasattr(route, "__wrapped__"):
        route = route.__wrapped__
    return route


def test_the_route_answers_with_the_entries() -> None:
    from api import routes
    from main import app

    stored = [{"_id": "x", "_rev": "1-a", "what": "created"}]
    with (
        app.test_request_context("/api/history?since=2026-12-01T00:00:00Z&limit=2"),
        patch.object(history, "query_couchdb", return_value=stored) as mock_query,
    ):
        answer = _view(routes.read_history)()

    assert answer.get_json() == {"entries": [{"_id": "x", "what": "created"}]}
    assert mock_query.call_args.kwargs["limit"] == 2
    assert mock_query.call_args.kwargs["selector"]["_id"] == {
        "$gte": "20261201T000000000000Z"
    }


@pytest.mark.parametrize("query", ["since=yesterday", "limit=many"])
def test_the_route_refuses_what_it_cannot_read(query) -> None:
    from werkzeug.exceptions import BadRequest

    from api import routes
    from main import app

    view = _view(routes.read_history)
    with app.test_request_context(f"/api/history?{query}"):
        with pytest.raises(BadRequest):
            view()


def test_the_route_needs_a_signed_in_user() -> None:
    from main import app

    assert app.test_client().get("/api/history").status_code == 401


# --- what cannot be added to an entry later ------------------------------------------


def test_an_entry_says_who_did_it(history_entries) -> None:
    history.record("created", {"id": "i1"}, NOW, by={"source": "api", "user": "u1"})
    history.record("created", {"id": "i2"}, NOW, by={"source": "mcp", "user": None})

    assert history_entries[0]["by"] == {"source": "api", "user": "u1"}
    assert history_entries[1]["by"] == {"source": "mcp"}


def test_an_issue_an_entry_refers_to_is_named(history_entries) -> None:
    # The Event that enters a Trend may be deleted later; the entry says
    # what it was.
    joined = {"at": NOW.isoformat(), "what": "issue_added", "issue": "event-9"}
    trend = _event(_id="t1", kind="trend", origin=None)
    after = {**trend, "history": trend["history"] + [joined]}
    drone = {"_id": "event-9", "kind": "event", "title": "Drone shot down"}

    with patch.object(history, "fetch_from_couchdb", return_value=drone):
        history.record_issue_write(trend, after)

    (entry,) = history_entries
    assert entry["refs"] == [
        {"type": "issue", "id": "event-9", "kind": "event", "title": "Drone shot down"}
    ]


def test_an_issue_that_cannot_be_read_is_named_by_its_id(history_entries) -> None:
    joined = {"at": NOW.isoformat(), "what": "issue_added", "issue": "event-9"}
    trend = _event(_id="t1", kind="trend", origin=None)
    after = {**trend, "history": trend["history"] + [joined]}

    with patch.object(history, "fetch_from_couchdb", side_effect=RuntimeError("no")):
        history.record_issue_write(trend, after)

    assert history_entries[0]["refs"] == [{"type": "issue", "id": "event-9"}]


def test_one_event_in_two_trends_leaves_an_entry_for_each(history_entries) -> None:
    # One collector, several points of view: the same Event belongs to the
    # war and to the story of autonomous weapons, and neither entry replaces
    # the other.
    joined = {"at": NOW.isoformat(), "what": "issue_added", "issue": "event-9"}
    for trend_id, title in (("t-war", "War in Ukraine"), ("t-drones", "Drones")):
        trend = _event(_id=trend_id, kind="trend", origin=None, title=title)
        history.record_issue_write(
            trend, {**trend, "history": trend["history"] + [joined]}
        )

    assert [(e["subject"]["title"], e["refs"][0]["id"]) for e in history_entries] == [
        ("War in Ukraine", "event-9"),
        ("Drones", "event-9"),
    ]


def test_a_deleted_event_keeps_what_relates_it_to_others(history_entries) -> None:
    gone = _event()
    gone["event"].update(
        centroid="AAAA", embedding_model="model-1", languages=["en", "fi"]
    )

    history.record_issue_deleted(gone, "expired", {"source": "cleanup"})

    (entry,) = history_entries
    assert entry["event"] == {
        "centroid": "AAAA",
        "embedding_model": "model-1",
        "last_published": NOW.isoformat(),
        "languages": ["en", "fi"],
    }
    assert entry["by"] == {"source": "cleanup"}


def test_the_grouping_and_the_tools_sign_their_entries(history_entries) -> None:
    with patch("tasks.event_issues.store_to_couchdb"):
        CouchIssues().create(_event())
    with (
        patch("mcp_service.tools.issues.get_doc", return_value=_event()),
        patch("mcp_service.tools.issues.delete_doc", return_value=(True, None)),
        patch("mcp_service.core.ADMIN_PASSWORD", "test_password"),
    ):
        delete_issue(issue_id="event-1")

    assert [entry["by"]["source"] for entry in history_entries] == [
        "event_grouping",
        "mcp",
    ]


# --- what belongs to the History ------------------------------------------------------


def _local(publishers=("yle.fi", "hs.fi"), **changes) -> dict:
    """An automatic Event in one language, by these publishers."""
    issue = _event(**changes)
    issue["event"]["languages"] = ["fi"]
    issue["event"]["articles"] = [
        {
            "id": f"a{n}",
            "link": f"http://news/{n}",
            "title": f"Storm, part {n}",
            "publisher": publisher,
            "published": (NOW + timedelta(hours=n)).isoformat(),
        }
        for n, publisher in enumerate(publishers, 1)
    ]
    issue["members"] = [
        {"type": "article", "id": a["link"]} for a in issue["event"]["articles"]
    ]
    return issue


def test_two_publishers_in_one_language_are_not_yet_history(history_entries) -> None:
    local = _local()

    assert not history.belongs(local)
    assert history.record_issue_write(None, local) == 0
    assert not history.record_issue_deleted(local, "expired")
    assert history_entries == []


def test_a_copy_of_another_publishers_text_is_no_publisher_for_the_history() -> None:
    issue = _local(("yle.fi", "hs.fi", "aamulehti.fi"))
    issue["event"]["articles"][2]["copy_of"] = "a2"

    assert not history.belongs(issue)
    assert history.belongs(_local(("yle.fi", "hs.fi", "aamulehti.fi")))


def test_an_event_in_two_languages_or_by_three_publishers_belongs() -> None:
    assert history.belongs(_event())  # two languages, one publisher
    assert history.belongs(_local(("yle.fi", "hs.fi", "is.fi")))


def test_what_somebody_made_or_took_over_always_belongs() -> None:
    by_hand = {"_id": "i1", "kind": "event", "title": "Mine", "members": []}

    assert history.belongs(by_hand)
    assert history.belongs(_local(kind="trend"))
    assert history.belongs(_local(title="My name for it"))
    assert history.belongs(_local(description="Why it matters"))
    assert history.belongs(_local(public=True))
    assert history.belongs(_local(status="closed"))


def test_an_event_that_crosses_the_line_is_told_from_its_beginning(
    history_entries,
) -> None:
    made = NOW - timedelta(days=2)
    before = _local(created_at=made.isoformat())
    before["history"] = [{"at": made.isoformat(), "what": "created"}]
    after = _local(("yle.fi", "hs.fi", "svt.se"), created_at=made.isoformat())
    after["history"] = list(before["history"])
    after["event"]["languages"] = ["fi", "sv"]

    assert history.record_issue_write(before, after) == 1

    (entry,) = history_entries
    # Filed where the event began, not where it was noticed.
    assert entry["what"] == "created"
    assert entry["at"] == made.isoformat()
    assert entry["_id"].startswith(history.time_key(made))
    assert entry["recorded_at"] > entry["at"]
    # Every article so far, each with its own time: the early ones too.
    assert [ref["id"] for ref in entry["refs"]] == [
        "http://news/1",
        "http://news/2",
        "http://news/3",
    ]
    assert entry["refs"][0]["published"] == (NOW + timedelta(hours=1)).isoformat()
    assert entry["languages"] == ["fi", "sv"]
    assert entry["publishers"] == ["hs.fi", "svt.se", "yle.fi"]


def test_an_event_already_in_the_history_is_not_told_again(history_entries) -> None:
    before = _event()
    after = _event()
    after["members"].append({"type": "article", "id": "http://news/3"})

    history.record_issue_write(before, after)

    assert _whats(history_entries) == ["articles_added"]
    assert "recorded_at" not in history_entries[0]


# --- the feasts of every year -----------------------------------------------------------


def _titled(*titles: str) -> dict:
    """An automatic Event in two languages whose articles have these titles."""
    issue = _event()
    issue["event"]["articles"] = [
        {"id": f"a{n}", "link": f"http://news/{n}", "title": title}
        for n, title in enumerate(titles, 1)
    ]
    issue["members"] = [
        {"type": "article", "id": a["link"]} for a in issue["event"]["articles"]
    ]
    return issue


@pytest.mark.parametrize(
    "titles",
    [
        ("Joulurauha julistettiin Turussa", "Christmas peace declared in Turku"),
        ("Juhannuksen sää: sadetta luvassa", "Juhannusliikenne ruuhkautuu"),
        ("Påskhelgen: så blir vädret", "Pääsiäisen menoliikenne alkoi"),
        ("Kungens jultal", "Kuninkaan joulupuhe", "The King's Christmas speech"),
    ],
)
def test_an_event_about_a_yearly_feast_is_recurring(titles) -> None:
    assert history.recurring_terms(_titled(*titles))


@pytest.mark.parametrize(
    "titles",
    [
        # News that falls on a feast day: one headline of three names the day.
        (
            "Drooni pudotettiin Suomessa",
            "Drone shot down over Finland",
            "Suomi pudotti droonin jouluaaton aattona",
        ),
        # December and July are months, "eastern" a direction, "julkaisi" a verb.
        ("Hallitus kaatui joulukuussa", "Regeringen föll i juli"),
        ("Fighting in eastern Ukraine", "Yle julkaisi selvityksen"),
        ("Talvimyrsky katkoi sähköt", "Winter storm cuts power"),
    ],
)
def test_other_news_is_not_recurring(titles) -> None:
    assert history.recurring_terms(_titled(*titles)) == []


def test_what_somebody_made_is_never_recurring() -> None:
    by_hand = _titled("Joulurauha", "Christmas peace")
    by_hand["origin"] = None

    assert history.recurring_terms(by_hand) == []


def test_the_entries_of_a_feast_are_marked_not_dropped(history_entries) -> None:
    feast = _titled("Joulurauha julistettiin", "Christmas peace declared")

    assert history.record_issue_write(None, feast) == 1
    history.record_issue_deleted(feast, "expired")

    assert [entry["recurring"] for entry in history_entries] == [
        ["christmas", "joulurauha"],
        ["christmas", "joulurauha"],
    ]


def test_other_entries_carry_no_mark(history_entries) -> None:
    history.record_issue_write(None, _event())

    assert "recurring" not in history_entries[0]


@patch.object(history, "query_couchdb", return_value=[])
def test_a_read_shows_the_feasts_only_when_asked(mock_query) -> None:
    history.read(include_recurring=True)

    assert mock_query.call_args.kwargs["selector"] == {"_id": {"$gt": None}}


def test_the_route_passes_the_wish_for_the_feasts_on() -> None:
    from api import routes
    from main import app

    with (
        app.test_request_context("/api/history?include_recurring=true"),
        patch.object(history, "query_couchdb", return_value=[]) as mock_query,
    ):
        _view(routes.read_history)()

    assert "recurring" not in mock_query.call_args.kwargs["selector"]


# --- notes of the review (#533) ---------------------------------------------------------


def test_an_article_that_leaves_is_recorded_though_it_takes_the_issue_under_the_measure(
    history_entries,
) -> None:
    before = _event()
    after = _event(members=before["members"][:1])
    after["event"] = {**before["event"], "languages": ["fi"]}
    after["event"]["articles"] = before["event"]["articles"][:1]
    assert history.belongs(before)
    assert not history.belongs(after)

    history.record_issue_write(before, after)

    assert _whats(history_entries) == ["articles_removed"]


def test_a_deletion_carries_what_the_caller_adds(history_entries) -> None:
    history.record_issue_deleted(_event(), "merged", into="event-2")

    assert history_entries[0]["reason"] == "merged"
    assert history_entries[0]["into"] == "event-2"


def test_the_route_reads_a_time_with_a_space_between_date_and_time() -> None:
    from api import routes
    from main import app

    with (
        app.test_request_context("/api/history?since=2026-12-01 00:00:00"),
        patch.object(history, "query_couchdb", return_value=[]) as mock_query,
    ):
        _view(routes.read_history)()

    assert mock_query.call_args.kwargs["selector"]["_id"] == {
        "$gte": "20261201T000000000000Z"
    }
