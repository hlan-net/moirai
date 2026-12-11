"""The articles of an Issue and of the Issues it holds."""

from unittest.mock import patch

from api.article_ops import _get_article_ids_from_issue


def _issue(*members: tuple) -> dict:
    return dict(members=[dict(type=kind, id=ref) for kind, ref in members])


def _fetch_from(issues: dict):
    def fetch(db_name, doc_id=None):
        assert db_name == "issues"
        assert doc_id, "an Issue is asked for by id, never the whole database"
        return issues.get(doc_id)

    return fetch


def test_the_articles_of_nested_issues_are_included() -> None:
    issues = dict(
        trend=_issue(("article", "http://a"), ("issue", "event")),
        event=_issue(("article", "http://b")),
    )
    with patch("api.article_ops.fetch_from_couchdb", side_effect=_fetch_from(issues)):
        assert sorted(_get_article_ids_from_issue("trend")) == ["http://a", "http://b"]


def test_issues_that_hold_each_other_are_each_read_once() -> None:
    issues = dict(
        a=_issue(("article", "http://a"), ("issue", "b"), ("issue", "a")),
        b=_issue(("article", "http://b"), ("issue", "a")),
    )
    with patch(
        "api.article_ops.fetch_from_couchdb", side_effect=_fetch_from(issues)
    ) as fetch:
        assert sorted(_get_article_ids_from_issue("a")) == ["http://a", "http://b"]
    assert fetch.call_count == 2


def test_a_member_without_an_id_is_skipped() -> None:
    issues = dict(a=_issue(("article", "http://a"), ("issue", None)))
    issues["a"]["members"].append("not a member")
    with patch("api.article_ops.fetch_from_couchdb", side_effect=_fetch_from(issues)):
        assert _get_article_ids_from_issue("a") == ["http://a"]


def test_an_issue_that_does_not_exist_is_none() -> None:
    with patch("api.article_ops.fetch_from_couchdb", return_value=None):
        assert _get_article_ids_from_issue("gone") is None


def test_enrichment_expands_issues_that_hold_each_other_once() -> None:
    from api import enrichment

    def fetch(db_name, doc_id=None):
        other = "b" if doc_id == "a" else "a"
        return dict(_id=doc_id, members=[dict(type="issue", id=other), "not a member"])

    top = fetch("issues", "a")
    with patch("api.enrichment.fetch_from_couchdb", side_effect=fetch) as fetched:
        enrichment.enrich_issues_with_constituents([top])

    # b is expanded, and the a it holds is shown but not expanded again.
    assert fetched.call_count == 2
    (b,) = top["enriched_members"]
    (a_again,) = b["enriched_members"]
    assert (b["_id"], a_again["_id"]) == ("b", "a")
    assert "enriched_members" not in a_again
