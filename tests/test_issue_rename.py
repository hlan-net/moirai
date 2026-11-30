"""The rename of the Issue fields (#408).

An Issue written by a previous release has ``logos``, ``premises`` (members
of type ``message``), ``born_at``, ``passed_at``, ``longevity`` and the status
``eternal``. Start-up rewrites it to the new names, once.
"""

import os
from unittest.mock import MagicMock, patch

os.environ.setdefault("ADMIN_PASSWORD", "test_password")
os.environ.setdefault(
    "JWT_SECRET_KEY", "super_secret_test_key_that_is_at_least_32_chars_long"
)

from api.issue_fields import OLD_NAMES_SELECTOR, kind_of, rename_issue  # noqa: E402
from tasks import cleanup_task, init  # noqa: E402

OLD = {
    "_id": "i1",
    "_rev": "1-a",
    "type": "issue",
    "userspace": "u",
    "logos": "Storm",
    "description": "D",
    "premises": [
        {"type": "message", "id": "https://a.example/1"},
        {"type": "link", "id": "https://a.example/2"},
        {"type": "issue", "id": "ev-1"},
    ],
    "longevity": "temporal",
    "status": "eternal",
    "born_at": "2026-11-01T00:00:00+00:00",
    "passed_at": "2026-11-20T00:00:00+00:00",
    "public": True,
}


def test_an_issue_with_the_old_names_is_renamed() -> None:
    renamed = rename_issue(OLD)

    assert renamed == {
        "_id": "i1",
        "_rev": "1-a",
        "type": "issue",
        "userspace": "u",
        "title": "Storm",
        "description": "D",
        "members": [
            {"type": "article", "id": "https://a.example/1"},
            {"type": "article", "id": "https://a.example/2"},
            {"type": "issue", "id": "ev-1"},
        ],
        "kind": "trend",
        "status": "closed",
        "created_at": "2026-11-01T00:00:00+00:00",
        "closed_at": "2026-11-20T00:00:00+00:00",
        "public": True,
    }
    assert OLD["logos"] == "Storm"  # the document read is left as it was


def test_an_issue_with_the_new_names_is_left_alone() -> None:
    assert rename_issue(rename_issue(OLD)) is None


def test_the_new_name_wins_where_both_are_there() -> None:
    renamed = rename_issue(
        {
            "title": "New",
            "logos": "Old",
            "kind": "event",
            "longevity": "temporal",
            "created_at": "2026-11-02",
            "born_at": "2026-11-01",
        }
    )

    assert renamed == {"title": "New", "kind": "event", "created_at": "2026-11-02"}


def test_members_written_under_the_old_name_meanwhile_are_joined() -> None:
    """A pod of the previous release adds premises to a renamed Issue."""
    renamed = rename_issue(
        {
            "members": [{"type": "article", "id": "a"}],
            "premises": [
                {"type": "message", "id": "a"},
                {"type": "message", "id": "b"},
                {"type": "issue", "id": "ev"},
            ],
        }
    )

    assert renamed == {
        "members": [
            {"type": "article", "id": "a"},
            {"type": "article", "id": "b"},
            {"type": "issue", "id": "ev"},
        ]
    }


def test_the_name_the_grouping_gave_is_renamed_too() -> None:
    renamed = rename_issue({"event": {"logos": "Storm", "articles": []}})

    assert renamed == {"event": {"title": "Storm", "articles": []}}


def test_odd_values_are_carried_over_as_they_are() -> None:
    renamed = rename_issue({"longevity": "weekly", "premises": "none"})

    assert renamed == {"kind": "weekly", "members": "none"}


def test_kind_of() -> None:
    assert [kind_of(v) for v in ("transient", "temporal", "epic")] == [
        "event",
        "trend",
        "epic",
    ]
    assert kind_of("event") == "event"
    assert kind_of("weekly") is None
    assert kind_of(None) is None


# --- the start-up run ------------------------------------------------------------


def _response(json_value) -> MagicMock:
    response = MagicMock()
    response.json.return_value = json_value
    return response


def test_start_up_renames_each_issue_once() -> None:
    finds = [_response({"docs": [dict(OLD)]}), _response({"docs": []})]
    calls = []

    def request(method, url, json=None, timeout=None):
        calls.append((method, url, json))
        if url.endswith("_find"):
            return finds.pop(0)
        return _response([{"id": "i1", "ok": True}])

    with (
        patch("tasks.init._request", side_effect=request),
        patch("tasks.init.create_index") as index,
        patch("tasks.init.get_couchdb_uri", return_value="http://db/"),
    ):
        assert init.rename_issue_fields() == 1

    index.assert_called_once()
    assert index.call_args.kwargs["partial_filter"] == OLD_NAMES_SELECTOR
    (written,) = [c for c in calls if c[1].endswith("_bulk_docs")]
    (doc,) = written[2]["docs"]
    assert doc["title"] == "Storm" and doc["_rev"] == "1-a"
    find = calls[0][2]
    assert find["use_index"] == init.ISSUE_RENAME_INDEX


def test_start_up_stops_when_nothing_is_saved() -> None:
    def request(method, url, json=None, timeout=None):
        if url.endswith("_find"):
            return _response({"docs": [dict(OLD)]})
        return _response([{"id": "i1", "error": "conflict"}])

    with (
        patch("tasks.init._request", side_effect=request) as req,
        patch("tasks.init.create_index"),
        patch("tasks.init.get_couchdb_uri", return_value="http://db/"),
    ):
        assert init.rename_issue_fields() == 0

    assert req.call_count == 2


def test_start_up_goes_on_when_the_rename_fails() -> None:
    with (
        patch("tasks.init._request", side_effect=RuntimeError("down")),
        patch("tasks.init.create_index"),
        patch("tasks.init.get_couchdb_uri", return_value="http://db/"),
    ):
        assert init.rename_issue_fields() == 0


# --- the cleanup ------------------------------------------------------------------


def test_the_cleanup_keeps_the_articles_of_an_issue_not_yet_renamed() -> None:
    """Written by a pod of the previous release since the last rename."""
    old = {**OLD, "status": "active"}

    with (
        patch.object(cleanup_task, "get_all_docs", return_value=[old]),
        patch.object(cleanup_task, "iter_doc_pages", return_value=iter([])),
        patch.object(cleanup_task, "_process_issues") as process,
        patch.object(cleanup_task, "get_article_expiration_days", return_value=30),
    ):
        process.return_value = (0, 1, set())
        cleanup_task.run_cleanup()

    issues = process.call_args.args[0]
    assert issues[0]["kind"] == "trend"
    assert cleanup_task._collect_article_links(issues[0]) == {
        "https://a.example/1",
        "https://a.example/2",
    }


# --- an Issue not yet renamed, changed meanwhile (#408) --------------------------

USERSPACE = "00000000-0000-0000-0000-000000000000"


def _tools_with(stored: dict):
    from mcp_service.tools import issues

    return (
        patch.object(issues, "get_doc", return_value=dict(stored)),
        patch.object(issues, "update_doc", return_value=("i1", None)),
    )


def test_an_update_keeps_the_members_of_an_issue_not_yet_renamed() -> None:
    from mcp_service.tools.issues import _update_issue_internal

    stored = {**OLD, "userspace": USERSPACE, "status": "active"}
    get, update = _tools_with(stored)
    with get, update as written:
        result = _update_issue_internal(
            "i1",
            USERSPACE,
            add_members=[{"type": "article", "id": "https://a.example/3"}],
        )

    assert result["status"] == "success"
    assert result["data"]["members_count"] == 4
    assert [m["id"] for m in written.call_args.args[2]["members"]] == [
        "https://a.example/1",
        "https://a.example/2",
        "ev-1",
        "https://a.example/3",
    ]


def test_an_issue_sealed_before_the_rename_is_not_closed_again() -> None:
    from mcp_service.tools.issues import _close_issue_internal

    stored = {**OLD, "userspace": USERSPACE}  # eternal, passed_at set
    get, update = _tools_with(stored)
    with get, update as written:
        result = _close_issue_internal("i1", USERSPACE)

    assert result["status"] == "success"
    assert result["data"]["closed_at"] == OLD["passed_at"]
    written.assert_not_called()


def test_the_api_removes_a_member_of_an_issue_not_yet_renamed() -> None:
    import os

    os.environ.setdefault(
        "JWT_SECRET_KEY", "super_secret_test_key_that_is_at_least_32_chars_long"
    )
    from flask import g

    from main import app

    def as_admin():
        g.user_id = "admin-1"
        g.user_role = "admin"
        return True, ""

    with (
        patch("api.auth.verify_request_auth", side_effect=as_admin),
        patch("api.routes.fetch_from_couchdb", return_value=dict(OLD)),
        patch("api.routes.update_couchdb_doc", return_value=True) as write,
    ):
        res = app.test_client().delete(
            "/api/issues/i1/premises", json={"id": "https://a.example/1"}
        )

    assert res.status_code == 200
    doc = write.call_args.args[2]
    assert "premises" not in doc and "logos" not in doc
    assert [m["id"] for m in doc["members"]] == ["https://a.example/2", "ev-1"]


# --- the readers that see an Issue not yet renamed (#408) ------------------------

OLD_EVENT = {
    "_id": "ev-1",
    "_rev": "3-a",
    "type": "issue",
    "userspace": USERSPACE,
    "origin": "event_group",
    "logos": "Storm",
    "description": "",
    "premises": [{"type": "message", "id": "https://a.example/1"}],
    "longevity": "transient",
    "status": "active",
    "public": False,
    "born_at": "2026-11-29T00:00:00+00:00",
    "event": {
        "logos": "Storm",
        "articles": [{"id": "a1", "link": "https://a.example/1"}],
        "last_published": "2026-11-29T08:00:00+00:00",
    },
}


def test_the_grouping_reads_an_event_not_yet_renamed_with_the_new_names() -> None:
    from tasks.event_issues import CouchIssues, is_untouched

    with patch("tasks.event_issues.query_couchdb", return_value=[dict(OLD_EVENT)]):
        (found,) = CouchIssues().find(USERSPACE, init.datetime.datetime(2026, 11, 1))

    assert found["title"] == found["event"]["title"] == "Storm"
    assert is_untouched(found)


def test_the_grouping_keeps_the_title_of_an_event_not_yet_renamed() -> None:
    """Its update writes the Event back whole, with the new names."""
    from tasks.event_issues import CouchIssues

    def add_one(latest: dict) -> dict:
        members = latest["members"] + [{"type": "article", "id": "https://b.x/2"}]
        return {"members": members, "event": {**latest["event"]}}

    with (
        patch("tasks.event_issues.fetch_from_couchdb", return_value=dict(OLD_EVENT)),
        patch("tasks.event_issues.update_couchdb_doc", return_value=True) as write,
    ):
        assert CouchIssues().update("ev-1", add_one)

    doc = write.call_args.args[2]
    assert doc["_rev"] == "3-a"
    assert doc["title"] == doc["event"]["title"] == "Storm"
    assert [m["id"] for m in doc["members"]] == ["https://a.example/1", "https://b.x/2"]
    assert not {"logos", "premises", "longevity", "born_at"} & set(doc)
    assert "logos" not in doc["event"]


def test_the_issue_list_answers_with_the_new_names() -> None:
    import os

    os.environ.setdefault(
        "JWT_SECRET_KEY", "super_secret_test_key_that_is_at_least_32_chars_long"
    )
    from main import app

    with (
        patch("api.routes.check_public_read_access", return_value=True),
        patch("api.routes.query_couchdb", return_value=[dict(OLD)]),
    ):
        listed = app.test_client().get("/api/issues").get_json()

    (issue,) = listed
    assert (issue["title"], issue["kind"], issue["status"]) == (
        "Storm",
        "trend",
        "closed",
    )
    assert "logos" not in issue


def test_each_round_of_the_scheduler_loop_renames() -> None:
    from tasks import scheduler

    class Stop(Exception):
        pass

    with (
        patch.object(scheduler, "get_dynamic_interval", return_value=600),
        patch.object(scheduler, "add_scheduler_log"),
        patch.object(scheduler, "_process_feeds", return_value={}),
        patch.object(scheduler, "rename_issue_fields") as rename,
        patch.object(scheduler.time, "sleep", side_effect=Stop),
    ):
        try:
            scheduler.scheduler_loop(600)
        except Stop:
            pass

    rename.assert_called_once_with()
