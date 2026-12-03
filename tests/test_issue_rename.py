"""The rename of the Issue fields (#408).

An Issue written by a previous release has ``logos``, ``premises`` (members
of type ``message``), ``born_at``, ``passed_at``, ``longevity`` and the status
``eternal``. Start-up rewrites it to the new names, once.
"""

import os
from unittest.mock import MagicMock, patch

import pytest

os.environ.setdefault("ADMIN_PASSWORD", "test_password")
os.environ.setdefault(
    "JWT_SECRET_KEY", "super_secret_test_key_that_is_at_least_32_chars_long"
)

from api.issue_fields import OLD_NAMES_SELECTOR, kind_of, rename_issue  # noqa: E402
from tasks import init  # noqa: E402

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


# --- 1.0: only the plain names are read or accepted -----------------------------


def test_an_issue_is_read_as_it_is_stored() -> None:
    """No rename on read (#408): start-up has renamed every Issue."""
    from api import db

    stored = {**OLD, "_id": "i1"}
    with patch.object(db, "_request") as request:
        request.return_value.status_code = 200
        request.return_value.json.return_value = stored
        assert db.fetch_from_couchdb("issues", "i1") == stored


def test_the_old_names_are_refused_when_an_issue_is_created() -> None:
    from api.validation import IssueCreateRequest
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        IssueCreateRequest(
            name="Storm", description="d", article_links=["https://a.example/1"]
        )
    # Not dropped silently next to a valid title either.
    with pytest.raises(ValidationError, match="use title"):
        IssueCreateRequest(
            title="Storm",
            name="Storm",
            description="d",
            article_links=["https://a.example/1"],
        )
    made = IssueCreateRequest(
        title="Storm",
        description="d",
        article_links=["https://a.example/1"],
        longevity="temporal",
    )
    assert made.kind == "event"  # longevity is not read any more


def test_the_old_path_for_removing_a_member_is_gone() -> None:
    from main import app

    paths = {rule.rule for rule in app.url_map.iter_rules()}
    assert "/api/issues/<issue_id>/members" in paths
    assert "/api/issues/<issue_id>/premises" not in paths


def test_each_round_of_the_scheduler_loop_renames() -> None:
    """A start whose rename failed, or a pod of a release before 0.13 that
    writes during the update, leaves an Issue with old names: the next round
    renames it."""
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
        # The mocked sleep ends the loop after its first round.
        with pytest.raises(Stop):
            scheduler.scheduler_loop(600)

    rename.assert_called_once_with()


def test_the_cleanup_deletes_nothing_while_an_issue_has_old_names() -> None:
    """Its articles are under ``premises``, which the cleanup does not read:
    they would look unheld and be deleted."""
    from tasks import cleanup_task

    with (
        patch.object(cleanup_task, "get_all_docs", return_value=[{**OLD}]),
        patch.object(cleanup_task, "iter_doc_pages") as pages,
        patch.object(cleanup_task, "delete_doc") as delete,
    ):
        cleanup_task.run_cleanup()

    pages.assert_not_called()
    delete.assert_not_called()


@pytest.mark.parametrize(
    "member",
    [
        {"type": "message", "id": "https://a.example/1"},
        {"type": "link", "id": "https://a.example/1"},
        {"type": "article"},
        "https://a.example/1",
    ],
    ids=["message", "link", "no-id", "not-a-dict"],
)
def test_the_mcp_issue_tools_refuse_a_member_of_another_type(member) -> None:
    from mcp_service.tools import issues

    with (
        patch.object(issues, "store_doc") as store,
        patch.object(issues, "get_doc") as get,
        patch.object(issues, "update_doc") as update,
    ):
        made = issues._create_issue_internal("Storm", "d", [member])
        updated = issues._update_issue_internal("i1", add_members=[member])

    assert made["error_code"] == updated["error_code"] == "VALIDATION_ERROR"
    store.assert_not_called()
    get.assert_not_called()
    update.assert_not_called()


def test_the_mcp_issue_tools_take_articles_and_issues() -> None:
    from mcp_service.tools import issues

    members = [
        {"type": "article", "id": "https://a.example/1"},
        {"type": "issue", "id": "ev-1"},
    ]
    with patch.object(issues, "store_doc", return_value="i1") as store:
        made = issues._create_issue_internal("Storm", "d", members)

    assert made["data"]["members_count"] == 2
    assert store.call_args.args[1]["members"] == members
