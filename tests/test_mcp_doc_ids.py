"""An id given to an MCP tool names a document of the tool's database only.

The id comes from an MCP client or from a model, and went into the CouchDB
URL as it was: ``../users/<id>`` read another database (a user with the
password hash, to any signed-in caller), ``_all_docs`` an endpoint, and
``_design/validation`` a design document, which ``delete_feed`` deleted.
"""

import os
from unittest.mock import MagicMock, patch

os.environ.setdefault("ADMIN_PASSWORD", "test-password")

import pytest  # noqa: E402

from mcp_service import db  # noqa: E402
from mcp_service.tools import annotations, feeds, issues  # noqa: E402

BAD_IDS = ["", ".", "..", "_all_docs", "_design/validation", "_local/x", None, 7]


def _found(doc: dict) -> MagicMock:
    return MagicMock(status_code=200, json=MagicMock(return_value=doc))


@pytest.mark.parametrize("doc_id", BAD_IDS)
def test_reserved_and_empty_ids_are_not_asked_for(doc_id) -> None:
    with patch.object(db, "_request") as request:
        assert db.get_doc("feeds", doc_id) is None
        assert db.update_doc("feeds", doc_id, {"a": 1}) == (
            None,
            "Document not found.",
        )
        assert db.delete_doc("feeds", doc_id) == (False, "Document not found.")
    request.assert_not_called()


def test_an_id_cannot_leave_its_database() -> None:
    with (
        patch.object(db, "get_couchdb_uri", return_value="http://couch/"),
        patch.object(db, "_request", return_value=MagicMock(status_code=404)) as req,
    ):
        assert db.get_doc("issues", "../users/u1?conflicts=true") is None
    assert req.call_args.args == (
        "GET",
        "http://couch/issues/..%2Fusers%2Fu1%3Fconflicts%3Dtrue",
    )


@pytest.mark.parametrize("doc_id", [".", ".."])
def test_a_dot_segment_is_not_a_path(doc_id) -> None:
    assert db.doc_path(doc_id) is None


def test_dots_within_an_id_stay_in_one_segment() -> None:
    assert db.doc_path("../x") == "/..%2Fx"
    assert db.doc_path("a.b") == "/a.b"


def test_an_ordinary_id_is_read_updated_and_deleted_as_before() -> None:
    doc = {"_id": "abc-123", "_rev": "1-x"}
    with (
        patch.object(db, "get_couchdb_uri", return_value="http://couch/"),
        patch.object(db, "_request", return_value=_found(doc)) as req,
    ):
        assert db.get_doc("feeds", "abc-123") == doc
        assert db.update_doc("feeds", "abc-123", {"a": 1}) == ("abc-123", None)
        assert db.delete_doc("feeds", "abc-123") == (True, None)
    assert {call.args[1] for call in req.call_args_list} == {
        "http://couch/feeds/abc-123"
    }


def test_the_tools_answer_not_found_for_a_design_document() -> None:
    with patch.object(db, "_request") as request:
        results = [
            feeds.delete_feed("_design/validation"),
            issues._read_issue_internal("_all_docs"),
            issues._delete_issue_internal("_design/members"),
            annotations.reannotate_article("_design/stats"),
            feeds.delete_feed(".."),
            issues._read_issue_internal("."),
        ]
    request.assert_not_called()
    assert [r["error_code"] for r in results] == [
        "FEED_NOT_FOUND",
        "ISSUE_NOT_FOUND",
        "ISSUE_NOT_FOUND",
        "ARTICLE_NOT_FOUND",
        "FEED_NOT_FOUND",
        "ISSUE_NOT_FOUND",
    ]
